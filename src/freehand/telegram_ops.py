"""The paired session's Bot API capability, callable by any shell tool without revealing credentials."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from freehand import session, telegram

# Freehand owns update delivery and the lifetime of the paired bot.
BRIDGE_METHODS = {"getupdates", "setwebhook", "deletewebhook", "logout", "close",
                  "getmanagedbottoken", "replacemanagedbottoken"}


def active_directory(explicit: str | None = None) -> Path:
    active = os.environ.get("FREEHAND_SESSION")
    directory = session.find(explicit) if explicit else Path(active) if active else None
    if directory is None:
        raise telegram.TelegramError("Run from a Freehand session or select one with --session ID.")
    directory = directory.resolve()
    if active and directory != Path(active).resolve():
        raise telegram.TelegramError("The active Freehand session can only use its own Telegram binding.")
    if directory.parent != session.sessions_dir().resolve() or not (directory / "session.json").is_file():
        raise telegram.TelegramError("No matching Freehand session.")
    return directory


def binding(directory: Path, store: telegram.Pairings) -> dict:
    record = store.get(directory.name)
    cwd = session.info(directory).get("cwd")
    if not record or record.get("admin_id") is None or not cwd or record.get("cwd") != str(Path(cwd).resolve()):
        raise telegram.TelegramError("Pair this session with /telegram first.")
    return record


def scoped_fields(value: Any, record: dict) -> Any:
    """Keep chat-addressed calls in the confirmed private chat, including nested reply and command scopes."""
    if isinstance(value, list):
        return [scoped_fields(item, record) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key in ("chat_ids", "user_ids"):
                expected = record["admin_id"] if key == "user_ids" else record["chat_id"]
                if not isinstance(item, list) or any(str(v) != str(expected) and v != "$chat" for v in item):
                    raise telegram.TelegramError("The ID list must belong to the paired private chat or admin.")
                result[key] = [expected for _ in item]
            elif key == "chat_id" or key.endswith("_chat_id") or key == "user_id":
                expected = record["admin_id"] if key == "user_id" else record["chat_id"]
                if item == "$chat" or str(item) == str(expected):
                    result[key] = expected
                    continue
                raise telegram.TelegramError("This Bot API call must use the paired private chat or admin.")
            else:
                result[key] = scoped_fields(item, record)
        return result
    return value


def load_json(raw: str) -> Any:
    return json.loads(sys.stdin.read() if raw == "-" else raw)


def download(api: telegram.BotAPI, file_id: str, destination: Path) -> dict:
    destination = destination.expanduser().resolve()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".telegram-", delete=False) as stream:
            temporary = Path(stream.name)
            size = api.download(file_id, stream)
        os.replace(temporary, destination)
        temporary = None
        return {"path": str(destination), "bytes": size}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--session", metavar="ID", help="use a specific paired session; defaults to FREEHAND_SESSION")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("info", help="paired chat, bot and Bot API documentation (no credentials)")
    call = sub.add_parser("call", help="call a documented Bot API method")
    call.add_argument("method")
    call.add_argument("parameters", nargs="?", default="{}", help="JSON object, or - for stdin")
    call.add_argument("--chat", action="store_true", help="supply the paired chat_id")
    call.add_argument("--file", action="append", default=[], metavar="FIELD=PATH", help="multipart file attachment")
    events = sub.add_parser("events", help="list references to authenticated incoming updates")
    events.add_argument("--after", type=int, default=-1)
    events.add_argument("--limit", type=int, default=20)
    sub.add_parser("event", help="read one incoming update as JSON").add_argument("update_id", type=int)
    file = sub.add_parser("download", help="download a file_id from an update or Bot API response")
    file.add_argument("file_id")
    file.add_argument("destination", type=Path)
    subscribe = sub.add_parser("subscribe", help="set optional Bot API update types; [] restores default")
    subscribe.add_argument("updates", help="JSON list of update types, or - for stdin")
    parser.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    api = None
    try:
        directory = active_directory(args.session)
        store = telegram.Pairings()
        record = binding(directory, store)
        action = args.action
        if action == "info":
            result = {"session": directory.name, "bot": record["username"], "chat_id": record["chat_id"],
                      "admin_id": record["admin_id"], "documentation": telegram.BOT_API_DOCS}
        elif action in ("events", "event"):
            root = store.event_dir(directory.name, record)
            if action == "event":
                result = json.loads((root / f"{args.update_id}.json").read_text(encoding="utf-8"))
            else:
                if not 1 <= args.limit <= 100:
                    raise telegram.TelegramError("Use an event limit between 1 and 100.")
                paths = sorted((file for file in root.glob("*.json") if file.stem.isdecimal()
                                and int(file.stem) > args.after), key=lambda file: int(file.stem))
                result = []
                for path in paths[-args.limit:] if args.after == -1 else paths[:args.limit]:
                    update = json.loads(path.read_text(encoding="utf-8"))
                    kind, payload = telegram.event_type(update)
                    result.append({"update_id": update["update_id"], "type": kind,
                                   "message_id": payload.get("message_id")})
        elif action == "subscribe":
            updates = load_json(args.updates)
            if not isinstance(updates, list) or any(not isinstance(name, str) or not telegram.FIELD.fullmatch(name)
                                                    for name in updates):
                raise telegram.TelegramError("Provide a JSON list of Bot API update type names.")
            store.configure_updates(directory.name, record["generation"], updates)
            result = {"subscribed": updates, "message_delivery": "managed by Freehand"}
        else:
            api = telegram.BotAPI(record["token"])
            current = binding(directory, store)
            if current["generation"] != record["generation"]:
                raise telegram.TelegramError("Telegram pairing changed. Retry against the current session.")
            if action == "download":
                result = download(api, args.file_id, args.destination)
            else:
                if args.method.lower() in BRIDGE_METHODS:
                    raise telegram.TelegramError("Freehand owns polling, bot credentials and the connection lifecycle.")
                parameters = load_json(args.parameters)
                if not isinstance(parameters, dict):
                    raise telegram.TelegramError("Bot API parameters must be a JSON object.")
                if args.chat:
                    parameters.setdefault("chat_id", record["chat_id"])
                parameters = scoped_fields(parameters, record)
                uploads = {}
                for attachment in args.file:
                    name, sep, path = attachment.partition("=")
                    if not sep or not telegram.FIELD.fullmatch(name) or not path or name in uploads:
                        raise telegram.TelegramError("Use --file FIELD=PATH for each distinct upload field.")
                    uploads[name] = Path(path).expanduser()
                # Recheck the generation before issuing the request. Reset/release invalidates the capability.
                current = binding(directory, store)
                if current["generation"] != record["generation"]:
                    raise telegram.TelegramError("Telegram pairing changed. Retry against the current session.")
                result = api.request(args.method, parameters, uploads)
                store.remember_poll(directory.name, record["generation"], result)
        print(json.dumps(result, ensure_ascii=False, indent=2).replace(record["token"], "[Telegram token hidden]"))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        text = str(exc)
        if api is not None:
            text = text.replace(api.token, "[Telegram token hidden]")
        if isinstance(exc, telegram.TelegramError):
            print(json.dumps({"error": text, "code": exc.code, "retry_after": exc.retry_after,
                              "transient": exc.transient}), file=sys.stderr)
        else:
            print(f"Freehand Telegram: {text}", file=sys.stderr)
        return 1
    finally:
        if api is not None:
            api.close()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="freehand telegram", description=f"Paired Bot API: {telegram.BOT_API_DOCS}")
    configure(parser)
    return run(parser.parse_args(argv))
