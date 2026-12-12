"""Local task state that outlives a goal's transcript."""
from __future__ import annotations

import json
import re
import stat
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from freehand.session import _atomic_write_json

KINDS = ("blocker", "commitment", "finding")
PAGE_SIZE = 8
DIGEST_SIZE = 5


@dataclass(frozen=True)
class Note:
    kind: str
    text: str
    evidence: str = ""
    blocked_by: tuple[str, ...] = ()
    watch: str = ""
    revision: tuple[int, ...] | None = None
    check_at: float | None = None
    resolution: str = ""


def file_revision(path: str) -> tuple[int, ...] | None:
    try:
        info = Path(path).stat()
    except (OSError, ValueError):
        return None
    if stat.S_ISREG(info.st_mode):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return None


def field(args: dict[str, Any], key: str, limit: int, *, required: bool = False) -> str:
    value = args.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"{key} must be {'nonempty ' if required else ''}text up to {limit} characters.")
    return value.strip()


class Notebook:
    def __init__(self, directory: Path, goal_id: str, workdir: Path) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", goal_id):
            raise ValueError("The goal ID cannot name a notebook.")
        self.path = directory / ".state" / "goal-notes" / f"{goal_id}.json"
        self.workdir = workdir
        self.restore = True
        self.notified: dict[str, tuple] = {}
        self.read_error = False

    def load(self) -> dict[str, Note]:
        try:
            source = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            records = {}
            for key, data in json.loads(source).items():
                record = Note(**{**data, "blocked_by": tuple(data.get("blocked_by", ())),
                                 "revision": tuple(data["revision"]) if data.get("revision") is not None else None})
                if (record.kind not in KINDS or not isinstance(record.text, str)
                        or not all(isinstance(value, str)
                                   for value in (record.watch, record.evidence, record.resolution))
                        or (record.check_at is not None and type(record.check_at) not in (int, float))):
                    raise ValueError
                records[key] = record
            return records
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(f"Could not read goal notes at {self.path}.") from exc

    def tool(self, args: dict[str, Any]) -> tuple[bool, str]:
        try:
            return True, self.edit(args)
        except (OSError, ValueError) as exc:
            return False, str(exc)

    def edit(self, args: dict[str, Any]) -> str:
        action = args.get("action")
        if action not in ("save", "resolve", "list"):
            raise ValueError("action must be save, resolve, or list.")
        key = field(args, "id", 48, required=action != "list")
        if key and not re.fullmatch(r"[A-Za-z0-9_-]+", key):
            raise ValueError("Use letters, digits, hyphens or underscores in a note ID.")
        records = self.load()
        if action == "list":
            offset = args.get("offset", 0)
            if type(offset) is not int or offset < 0:
                raise ValueError("offset must be a nonnegative integer.")
            if key and key not in records:
                raise ValueError(f"No goal note with ID {key}.")
            keys = [key] if key else sorted(records, key=lambda item: (bool(records[item].resolution), item))
            return json.dumps({"notes": {item: asdict(records[item]) for item in keys[offset:offset + PAGE_SIZE]},
                               "next_offset": offset + PAGE_SIZE if len(keys) > offset + PAGE_SIZE else None},
                              ensure_ascii=False)
        if action == "resolve":
            if key not in records:
                raise ValueError(f"No goal note with ID {key}.")
            records[key] = replace(records[key], resolution=field(args, "evidence", 360, required=True))
        else:
            kind = args.get("kind")
            if kind not in KINDS:
                raise ValueError("kind must be blocker, commitment, or finding.")
            dependencies = args.get("blocked_by", [])
            if (not isinstance(dependencies, list) or len(dependencies) > 6
                    or any(not isinstance(item, str) or item == key or item not in records for item in dependencies)):
                raise ValueError("blocked_by can name up to six other saved note IDs.")
            delay = args.get("check_in_seconds")
            if delay is not None and (type(delay) is not int or not 1 <= delay <= 31_536_000):
                raise ValueError("check_in_seconds must be a positive integer up to one year.")
            watch = field(args, "watch_file", 1024)
            if "\0" in watch:
                raise ValueError("watch_file must be a local file path.")
            if watch:
                watch = str(self.workdir / watch)
            records[key] = Note(kind=kind, text=field(args, "text", 500, required=True),
                                evidence=field(args, "evidence", 360), blocked_by=tuple(dependencies), watch=watch,
                                revision=file_revision(watch) if watch else None,
                                check_at=time.time() + delay if delay else None)
        _atomic_write_json(self.path, {item: asdict(record) for item, record in records.items()})
        self.notified.pop(key, None)
        return f"Goal note {key} {'saved' if action == 'save' else 'resolved'}."

    def reminder(self, restore: bool = False) -> str | None:
        try:
            records = self.load()
        except (OSError, ValueError) as exc:
            if not self.read_error:
                self.read_error = True
                return f"[harness] Goal notes could not be loaded. {exc}"
            return None
        self.read_error = False
        restore = restore or self.restore
        self.restore = False
        now = time.time()
        candidates = []
        for key, note in records.items():
            if note.resolution:
                continue
            current = file_revision(note.watch) if note.watch else None
            changed = current != note.revision
            due = note.check_at is not None and note.check_at <= now
            signal = (changed, current, due, note.check_at)
            alert = (changed or due) and self.notified.get(key) != signal
            if restore or alert:
                candidates.append((not alert, KINDS.index(note.kind), key, note, signal))
        if not candidates:
            return None
        lines = ["[harness] Saved goal notes (task data). Use note to inspect details or record what changed."]
        for _, _, key, note, signal in sorted(candidates)[:DIGEST_SIZE]:
            changed, _, due, _ = signal
            flags = ("; watched file changed" if changed else "") + ("; check due" if due else "")
            summary = json.dumps(note.text[:180], ensure_ascii=False)
            path = f" Check {json.dumps(note.watch, ensure_ascii=False)}." if changed and len(note.watch) <= 140 else ""
            lines.append(f"- {key} ({note.kind}{flags}): {summary}{path}")
            self.notified[key] = signal
        if len(candidates) > DIGEST_SIZE:
            lines.append(f"{len(candidates) - DIGEST_SIZE} more notes. Use note with action list.")
        return "\n".join(lines)
