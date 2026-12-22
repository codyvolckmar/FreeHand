"""A folder-local registry for reusable shell tools, including the session's built-in capabilities."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from freehand.runtime import auth
from freehand import session, telegram, telegram_ops

NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z")


class Registry:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd.resolve()
        key = hashlib.sha256(os.fsencode(self.cwd)).hexdigest()
        self.root = auth.home() / "tools" / key

    def path(self, name: str) -> Path:
        if not NAME.fullmatch(name) or name == "telegram":
            raise ValueError("Choose a tool name using letters, numbers, dots, underscores or hyphens.")
        return self.root / f"{name}.json"

    def register(self, name: str, description: str, argv: list[str]) -> dict:
        if not description.strip() or not argv:
            raise ValueError("Provide a description and an executable command after --.")
        spec = {"name": name, "description": description.strip(), "argv": argv}
        auth.Store(self.root)._write_private(self.path(name), json.dumps(spec, indent=2) + "\n")
        return spec

    def get(self, name: str) -> dict:
        return json.loads(self.path(name).read_text(encoding="utf-8"))

    def list(self) -> list[dict]:
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(self.root.glob("*.json"))]


def telegram_tool(directory: Path | None) -> dict | None:
    if directory is None:
        return None
    try:
        telegram_ops.binding(directory, telegram.Pairings())
    except (OSError, ValueError):
        return None
    return {"name": "telegram", "description": "Paired Bot API, incoming events, files and media",
            "usage": "freehand telegram --help", "skill": str(session.TELEGRAM_TOOL_SKILL),
            "documentation": telegram.BOT_API_DOCS}


def configure(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list", help="discover stored tools and active session capabilities")
    sub.add_parser("directory", help="create and print the persistent directory for tool scripts")
    sub.add_parser("show", help="read a tool's description and command").add_argument("name")
    register = sub.add_parser("register", help="register or update a reusable command")
    register.add_argument("--description", required=True)
    register.add_argument("name")
    register.add_argument("argv", nargs=argparse.REMAINDER, help="-- EXECUTABLE [ARGS...]")
    run = sub.add_parser("run", help="run a registered command with additional arguments")
    run.add_argument("name")
    run.add_argument("argv", nargs=argparse.REMAINDER)
    sub.add_parser("remove", help="remove the registration; keep the script").add_argument("name")
    parser.set_defaults(func=command)


def command(args: argparse.Namespace) -> int:
    try:
        directory = telegram_ops.active_directory() if os.environ.get("FREEHAND_SESSION") else None
        cwd = Path(session.info(directory)["cwd"]) if directory else Path.cwd()
        registry = Registry(cwd)
        paired = telegram_tool(directory)
        action = args.action
        result: Any
        if action == "directory":
            scripts = registry.root / "scripts"
            scripts.mkdir(mode=0o700, parents=True, exist_ok=True)
            print(scripts)
            return 0
        if action == "list":
            result = registry.list() + ([paired] if paired else [])
        elif action in ("show", "run") and args.name == "telegram":
            if not paired:
                raise ValueError("Pair this session with /telegram first.")
            if action == "run":
                return telegram_ops.main(args.argv[1:] if args.argv[:1] == ["--"] else args.argv)
            result = paired
        elif action == "register":
            argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            result = registry.register(args.name, args.description, argv)
        elif action == "remove":
            registry.path(args.name).unlink()
            result = {"removed": args.name}
        elif action == "show":
            result = registry.get(args.name)
        else:
            spec = registry.get(args.name)
            extra = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            return subprocess.call([*spec["argv"], *extra], cwd=registry.cwd)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Freehand tools: {exc}", file=sys.stderr)
        return 1
