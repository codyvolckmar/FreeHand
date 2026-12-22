"""Private, per-session Telegram bot pairing and asynchronous conversation mirroring."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import io
import json
import mimetypes
import os
from pathlib import Path
import queue
import re
import secrets
import ssl
import stat
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote
from typing import Any, BinaryIO, Callable

from freehand.runtime import auth
from freehand.telegram_render import Waterfall

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]


BOT_FATHER = "https://t.me/BotFather"
BOT_API_DOCS = "https://core.telegram.org/bots/api"
PAIR_TTL = 600
POLL_SECONDS = 10
DRAFT_MAX_LAG = 3.0
TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{20,200}\Z")
USERNAME = re.compile(r"[A-Za-z0-9_]{3,64}\Z")
METHOD = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")
FIELD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")


class TelegramError(ValueError):
    def __init__(self, message: str, code: int | None = None, retry_after: float | None = None,
                 *, transient: bool = False):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        self.transient = transient or code in (408, 429) or (code is not None and 500 <= code < 600)


class RemoteInteraction(TelegramError):
    """The remote command's interaction cannot continue."""


@dataclass(frozen=True)
class Incoming:
    text: str
    images: tuple[tuple[str, bytes], ...] = ()
    sensitive: bool = False


class BotAPI:
    """Small Bot API client. The credential stays in a private file and is never part of an error or URL shown."""

    def __init__(self, token: str) -> None:
        if not TOKEN.fullmatch(token):
            raise TelegramError("That does not look like a BotFather token. Paste the whole numeric-ID:secret token.")
        self.token = token
        self.lock = threading.Lock()
        self.connections: set[http.client.HTTPSConnection] = set()
        self.thread_connections = threading.local()
        self.closed = False

    def call(self, method: str, **fields: Any) -> Any:
        return self.request(method, fields)

    def request(self, method: str, fields: dict[str, Any], uploads: dict[str, Path] | None = None) -> Any:
        if not METHOD.fullmatch(method):
            raise TelegramError("Invalid Bot API method name.")
        timeout = 120 if uploads else POLL_SECONDS + 8 if method == "getUpdates" else 12
        # Reuse HTTPS connections on each worker. Token streaming need not create a new TLS session per draft.
        cached = getattr(self.thread_connections, "by_timeout", None)
        if cached is None:
            self.thread_connections.by_timeout = cached = {}
        with self.lock:
            if self.closed:
                raise TelegramError("Telegram connection closed.")
            conn = cached.get(timeout)
            if conn is None:
                conn = cached[timeout] = http.client.HTTPSConnection("api.telegram.org", timeout=timeout)
                self.connections.add(conn)
        reusable = False
        try:
            path = f"/bot{self.token}/{method}"
            if uploads:
                self.multipart(conn, path, fields, uploads)
            else:
                body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
                conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise TelegramError("Telegram returned an oversized response.")
            answer = json.loads(raw)
            if not isinstance(answer, dict):
                raise TelegramError("Telegram returned invalid response data.")
            reusable = True
            if not answer.get("ok") or response.status != 200:
                description = str(answer.get("description") or "Telegram request failed")
                description = description.replace(self.token, "[hidden]")
                delay = (answer.get("parameters") or {}).get("retry_after")
                raise TelegramError(description[:300], int(answer.get("error_code") or response.status),
                                    float(delay) if isinstance(delay, (int, float)) and delay >= 0 else None)
            return answer.get("result")
        except TelegramError:
            raise
        except (OSError, http.client.HTTPException, ValueError, TypeError) as exc:
            # Never put an exception containing the credential-bearing HTTPS request path in the conversation.
            transient = (isinstance(exc, (OSError, http.client.HTTPException, json.JSONDecodeError))
                         and not isinstance(exc, ssl.SSLCertVerificationError))
            raise TelegramError(f"Telegram {method} failed ({type(exc).__name__}).", transient=transient) from None
        finally:
            if not reusable:
                conn.close()
                cached.pop(timeout, None)
                with self.lock:
                    self.connections.discard(conn)

    @staticmethod
    def multipart(conn: http.client.HTTPSConnection, path: str, fields: dict[str, Any],
                  uploads: dict[str, Path]) -> None:
        boundary = secrets.token_hex(24)
        if any(not FIELD.fullmatch(key) for key in (*fields, *uploads)) or fields.keys() & uploads.keys():
            raise TelegramError("Invalid or repeated multipart field name.")
        parts = []
        with contextlib.ExitStack() as stack:
            for name, value in fields.items():
                header = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                body = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                parts.append((header.encode() + body.encode() + b"\r\n", None, 0))
            for name, file in uploads.items():
                if not file.is_file():
                    raise TelegramError("Upload a regular file.")
                stream = stack.enter_context(file.open("rb"))
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise TelegramError("Upload a regular file.")
                filename = file.name.replace('"', "_").replace("\\", "_").replace("\r", "_").replace("\n", "_")
                mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
                header = (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                          f"Content-Type: {mime}\r\n\r\n").encode()
                parts.append((header, stream, info.st_size))
            end = f"--{boundary}--\r\n".encode()
            size = len(end) + sum(len(header) + count + (2 if stream else 0) for header, stream, count in parts)
            conn.putrequest("POST", path)
            conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            conn.putheader("Content-Length", str(size))
            conn.endheaders()
            for header, stream, count in parts:
                conn.send(header)
                if stream is not None:
                    while count:
                        data = stream.read(min(count, 65536))
                        if not data:
                            raise TelegramError("The upload file changed while it was being read.")
                        conn.send(data)
                        count -= len(data)
                    conn.send(b"\r\n")
            conn.send(end)

    def download(self, file_id: str, target: BinaryIO, max_bytes: int = 20 * 1024 * 1024) -> int:
        file = self.call("getFile", file_id=file_id)
        path = file.get("file_path") if isinstance(file, dict) else None
        if (not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/")
                or (isinstance(file.get("file_size"), int) and file["file_size"] > max_bytes)):
            raise TelegramError("That file cannot be downloaded or exceeds the Bot API file limit.")
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=120)
        with self.lock:
            if self.closed:
                raise TelegramError("Telegram connection closed.")
            self.connections.add(conn)
        try:
            conn.request("GET", f"/file/bot{self.token}/" + quote(path, safe="/"))
            response = conn.getresponse()
            if response.status != 200:
                raise TelegramError("Telegram file download failed.")
            total = 0
            while data := response.read(65536):
                total += len(data)
                if total > max_bytes:
                    raise TelegramError("That file exceeds the Bot API file limit.")
                target.write(data)
            return total
        except (OSError, http.client.HTTPException):
            raise TelegramError("Telegram file download failed.") from None
        finally:
            conn.close()
            with self.lock:
                self.connections.discard(conn)

    def photo(self, file_id: str, max_bytes: int = 4_000_000) -> bytes:
        target = io.BytesIO()
        self.download(file_id, target, max_bytes)
        return target.getvalue()

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for conn in list(self.connections):
                if conn.sock is not None:
                    with contextlib.suppress(OSError):
                        import socket
                        conn.sock.shutdown(socket.SHUT_RDWR)
                conn.close()
            self.connections.clear()

    def identify(self) -> dict:
        bot = self.call("getMe")
        if (not isinstance(bot, dict) or not bot.get("is_bot") or type(bot.get("id")) is not int
                or not USERNAME.fullmatch(str(bot.get("username") or ""))):
            raise TelegramError("Telegram did not identify a valid bot.")
        webhook = self.call("getWebhookInfo")
        if isinstance(webhook, dict) and webhook.get("url"):
            raise TelegramError("This bot has an active webhook. Remove it from its current integration first, "
                                "or create a dedicated bot with BotFather.")
        return {"bot_id": bot["id"], "username": bot["username"]}


def code_hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def event_type(update: dict) -> tuple[str, dict]:
    return next(((key, value) for key, value in update.items() if key != "update_id" and isinstance(value, dict)),
                ("update", {}))


def authorized_event(record: dict, kind: str, payload: dict) -> bool:
    """Accept future event shapes with an identifiable paired private chat or authenticated user."""
    if record.get("admin_id") is None:
        return False
    if kind == "poll":
        return payload.get("id") in record.get("poll_ids", [])
    message = payload.get("message")
    chat = payload.get("chat") or (message.get("chat") if isinstance(message, dict) else None)
    user = payload.get("from") or payload.get("user")
    if user is not None and (not isinstance(user, dict) or user.get("id") != record["admin_id"] or user.get("is_bot")):
        return False
    if chat is not None:
        return isinstance(chat, dict) and chat.get("type") == "private" and chat.get("id") == record["chat_id"]
    return isinstance(user, dict) and payload.get("chat_type") in (None, "private", "sender")


def event_prompt(update: dict) -> str:
    from freehand import session
    kind, payload = event_type(update)
    media = next((key for key in ("document", "audio", "video", "voice", "video_note", "animation", "sticker", "photo")
                  if key in payload), None)
    description = f"{kind} ({media})" if media else kind
    if media and isinstance(payload[media], dict) and payload[media].get("file_name"):
        description += " " + str(payload[media]["file_name"])[:160]
    command = f"{session.own_command()} telegram event {update['update_id']}"
    caption = str(payload.get("caption") or payload.get("text") or "")
    return f"[Telegram {description} received. Inspect with `{command}`.]" + (f"\n\n{caption}" if caption else "")


class Pairings:
    """Serialize binding changes and update claims across all Freehand processes.

    The file is outside the session directory. Only one session may claim a bot ID, even while disconnected.
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or auth.home() / "telegram"
        self.path = self.root / "bindings.json"

    @contextlib.contextmanager
    def locked(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.root / "bindings.lock").open("a+") as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    data = {}
                if not isinstance(data, dict) or not all(isinstance(record, dict) for record in data.values()):
                    raise TelegramError("The Telegram binding file is invalid.")
                yield data
            finally:
                if fcntl:
                    fcntl.flock(lock, fcntl.LOCK_UN)

    def save(self, data: dict) -> None:
        auth.Store(self.root)._write_private(self.path, json.dumps(data, indent=2) + "\n")

    def get(self, sid: str) -> dict | None:
        with self.locked() as data:
            return dict(data[sid]) if sid in data else None

    def event_dir(self, sid: str, record: dict) -> Path:
        return self.root / "events" / record.get("event_scope", sid) / record["generation"]

    def save_event(self, sid: str, record: dict, update: dict) -> None:
        directory = self.event_dir(sid, record)
        message = update.get("message") or {}
        if isinstance(message, dict) and isinstance(message.get("text"), str):
            from freehand import mcp
            text = message["text"].strip()
            if text.startswith("/login ") or mcp.registration_prompt(text) is not None or (
                    text.startswith("/telegram ") and any(TOKEN.fullmatch(word) for word in text.split())):
                update = {**update, "message": {**message, "text": "[Credential registration hidden]"}}
        text = json.dumps(update, ensure_ascii=False, indent=2).replace(record["token"], "[Telegram token hidden]")
        auth.Store(directory)._write_private(directory / f"{update['update_id']}.json", text + "\n")

    def configure_updates(self, sid: str, generation: str, updates: list[str]) -> None:
        with self.locked() as data:
            record = data.get(sid)
            if not record or record.get("generation") != generation:
                raise TelegramError("Telegram pairing was released.")
            default = ["message", "stopped_message_generation"]
            record["allowed_updates"] = list(dict.fromkeys([*default, *updates])) if updates else []
            self.save(data)

    def move(self, sid: str, destination: str, generation: str, cwd: str) -> dict:
        with self.locked() as data:
            record = data.get(sid)
            if not record or record.get("generation") != generation or record.get("cwd") != cwd:
                raise TelegramError("The bot can only switch sessions within its paired working directory.")
            if destination != sid and destination in data:
                raise TelegramError("The destination session already has its own Telegram pairing.")
            record.setdefault("event_scope", sid)
            data[destination] = data.pop(sid)
            self.save(data)
            return dict(record)

    def remember_poll(self, sid: str, generation: str, result: Any) -> None:
        if not isinstance(result, dict) or not isinstance(result.get("poll"), dict):
            return
        with self.locked() as data:
            record = data.get(sid)
            poll_id = result["poll"].get("id")
            chat = result.get("chat") or {}
            if (record and record.get("generation") == generation and isinstance(poll_id, str)
                    and isinstance(chat, dict) and chat.get("id") == record.get("chat_id")):
                record["poll_ids"] = list(dict.fromkeys([*record.get("poll_ids", []), poll_id]))
                self.save(data)

    def pair(self, sid: str, cwd: str, token: str, bot: dict) -> tuple[dict, str]:
        with self.locked() as data:
            for other, record in data.items():
                if other != sid and record.get("bot_id") == bot["bot_id"]:
                    raise TelegramError(f"@{bot['username']} is already linked to session {other}. "
                                        "Release it there, or create a separate bot for this folder.")
            previous = data.get(sid)
            if previous and previous.get("bot_id") != bot["bot_id"]:
                raise TelegramError("Release the existing Telegram bot before linking another.")
            code = secrets.token_urlsafe(12)
            record = {**bot, "token": token, "cwd": cwd, "generation": secrets.token_hex(12),
                      "code_hash": code_hash(code), "expires": time.time() + PAIR_TTL, "admin_id": None,
                      "chat_id": None, "offset": int((previous or {}).get("offset") or 0)}
            data[sid] = record
            self.save(data)
            return dict(record), code

    def release(self, sid: str, generation: str | None = None) -> bool:
        with self.locked() as data:
            record = data.get(sid)
            if not record or generation is not None and record.get("generation") != generation:
                return False
            del data[sid]
            self.save(data)
            return True

    def claim(self, sid: str, generation: str, update: dict, *, capture: bool = True) -> tuple[str, Any, dict] | None:
        """Claim an update once before executing user input, and atomically consume a valid pairing code."""
        update_id = update.get("update_id")
        if type(update_id) is not int or update_id < 0:
            return None
        with self.locked() as data:
            record = data.get(sid)
            if not record or record.get("generation") != generation or update_id < record.get("offset", 0):
                return None
            record["offset"] = update_id + 1
            action, value = "ignore", None
            message = update.get("message") or {}
            message = message if isinstance(message, dict) else {}
            user = message.get("from") or {}
            chat = message.get("chat") or {}
            user = user if isinstance(user, dict) else {}
            chat = chat if isinstance(chat, dict) else {}
            uid, chat_id = user.get("id"), chat.get("id")
            private = chat.get("type") == "private" and type(uid) is int and uid > 0 and chat_id == uid
            if private and not user.get("is_bot"):
                text = message.get("text")
                if record.get("admin_id") is None and isinstance(text, str):
                    candidate = text.strip()
                    if candidate.startswith("/start "):
                        candidate = candidate.partition(" ")[2].strip()
                    if (time.time() <= record.get("expires", 0) and record.get("code_hash")
                            and hmac.compare_digest(code_hash(candidate), record["code_hash"])):
                        record.update(admin_id=uid, chat_id=chat_id)
                        record.pop("code_hash", None)
                        record.pop("expires", None)
                        action = "paired"
                elif record.get("admin_id") == uid and record.get("chat_id") == chat_id:
                    if isinstance(text, str) and text.strip():
                        action, value = "message", text
                    elif message.get("photo"):
                        photos = message["photo"]
                        largest = photos[-1] if isinstance(photos, list) and photos else {}
                        if isinstance(largest, dict) and isinstance(largest.get("file_id"), str):
                            action, value = "photo", (largest["file_id"], str(message.get("caption") or ""))
                        else:
                            action, value = "event", update
                    else:
                        action, value = "event", update
            kind, payload = event_type(update)
            if action == "ignore" and kind != "message" and authorized_event(record, kind, payload):
                action, value = "event", update
            stopped = update.get("stopped_message_generation") or {}
            stopped = stopped if isinstance(stopped, dict) else {}
            target = stopped.get("chat") or {}
            target = target if isinstance(target, dict) else {}
            if (target.get("type") == "private" and record.get("admin_id") is not None
                    and target.get("id") == record.get("chat_id")):
                action, value = "stop", stopped.get("draft_id")
            if capture and action in ("message", "photo", "event", "stop"):
                self.save_event(sid, record, update)
            self.save(data)
            return action, value, dict(record)

    def polling_lock(self, bot_id: int):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = (self.root / f"bot-{int(bot_id)}.lock").open("a+")
        try:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            lock.close()
            raise TelegramError("That bot is already connected in another Freehand terminal.") from None
        return lock


class Bridge:
    """A bot's poller and outbound waterfall, bound to one live terminal session."""

    def __init__(self, store: Pairings, sid: str, record: dict, received: Callable[["Bridge", Incoming], None],
                 notice: Callable[["Bridge", str], None], api: BotAPI | None = None,
                 commands: dict[str, str] | None = None) -> None:
        self.store, self.sid, self.record = store, sid, dict(record)
        self.received, self.notice = received, notice
        self.api = api or BotAPI(record["token"])
        self.generation = record["generation"]
        self.stopped = threading.Event()
        self.paused = threading.Event()
        self.events: queue.Queue[tuple[float, str, dict]] = queue.Queue()
        self.active_draft: int | None = None
        self.secret_pending = threading.Event()
        self.commands = {"/stop": "Interrupt the model", **(commands or {})}
        self.lock = store.polling_lock(record["bot_id"])
        self.poller = threading.Thread(target=self.poll, name=f"freehand-telegram-in-{sid}", daemon=True)
        self.sender = threading.Thread(target=self.send, name=f"freehand-telegram-out-{sid}", daemon=True)

    @property
    def paired(self) -> bool:
        return self.record.get("admin_id") is not None

    def start(self) -> None:
        self.sender.start()
        self.poller.start()

    def close(self) -> None:
        self.stopped.set()
        self.api.close()
        if self.poller.is_alive() and threading.current_thread() is not self.poller:
            self.poller.join(1.5)
        if not self.poller.is_alive() and not self.lock.closed:
            self.lock.close()

    def live_record(self) -> dict | None:
        if self.stopped.is_set():
            return None
        record = self.store.get(self.sid)
        return record if record and record.get("generation") == self.generation else None

    def enqueue(self, kind: str, **data: Any) -> None:
        if self.paired and not self.stopped.is_set():
            self.events.put((time.monotonic(), kind, data))

    def reply(self, text: str) -> None:
        self.enqueue("notice", message=text)

    def reply_now(self, text: str) -> None:
        """Send the final command result before a restart closes the outbound worker."""
        try:
            def deliver(method: str, **fields: Any) -> Any:
                return self.api_send(method, max_attempts=3, **fields)
            Waterfall(deliver, self.record["chat_id"], TelegramError, redact=self.mask_text).send(text)
        except (OSError, ValueError) as exc:
            if not self.stopped.is_set():
                self.notice(self, f"Telegram output: {self.safe_error(exc)}")

    def poll(self) -> None:
        error = ""
        failures = 0
        menu_set = False
        try:
            while not self.stopped.is_set():
                if self.paused.is_set():
                    self.stopped.wait(0.2)
                    continue
                try:
                    record = self.live_record()
                    if not record:
                        return
                    if record.get("admin_id") is not None and not menu_set:
                        self.set_menu(record)
                        menu_set = True
                    updates = self.api.call("getUpdates", offset=record.get("offset", 0), timeout=POLL_SECONDS,
                                            allowed_updates=record.get("allowed_updates", []))
                    if self.stopped.is_set():
                        return
                    if self.paused.is_set():
                        continue
                    if not isinstance(updates, list):
                        raise TelegramError("Telegram returned unexpected updates.")
                    if error:
                        self.notice(self, "Telegram connection restored.")
                        error = ""
                    failures = 0
                    for update in updates:
                        if self.stopped.is_set():
                            return
                        if self.paused.is_set():
                            break
                        if not isinstance(update, dict):
                            continue
                        secret = self.secret_pending.is_set()
                        claimed = self.store.claim(self.sid, self.generation, update, capture=not secret)
                        if not claimed:
                            continue
                        action, value, self.record = claimed
                        if action == "paired":
                            self.notice(self, f"Telegram paired with @{record['username']} for this session.")
                            self.reply(f"**✅ Freehand paired**\n\nSession `{self.sid}`\n\n"
                                       f"Working folder: `{self.record['cwd']}`\n\n"
                                       "Send a prompt, or /help for commands. "
                                       "Only this private chat can control the session. /stop interrupts.")
                            self.set_menu(record)
                            menu_set = True
                        elif action == "message":
                            if secret:
                                try:
                                    self.api.call("deleteMessage", chat_id=record["chat_id"],
                                                  message_id=update["message"]["message_id"])
                                except (KeyError, TelegramError):
                                    pass
                            self.received(self, Incoming(value, sensitive=secret))
                        elif action == "stop" and value == self.active_draft and value is not None:
                            self.received(self, Incoming("/stop"))
                        elif action == "photo":
                            try:
                                photo = self.api.photo(value[0])
                            except TelegramError:
                                self.received(self, Incoming(event_prompt(update)))
                            else:
                                self.received(self, Incoming(event_prompt(update),
                                                             (("Telegram photo", photo),)))
                        elif action == "event":
                            self.received(self, Incoming(event_prompt(update)))
                except (TelegramError, OSError, ValueError) as exc:
                    if self.stopped.is_set():
                        return
                    if self.paused.is_set():
                        continue
                    text = self.safe_error(exc)
                    failures += 1
                    transient = isinstance(exc, TelegramError) and exc.transient
                    if (not transient or failures >= 3) and text != error:
                        self.notice(self, f"Telegram connection: {text} Reconnecting automatically.")
                        error = text
                    delay = min(15, 0.5 * 2 ** min(failures - 1, 5)) if transient else 5
                    self.stopped.wait(max(delay, getattr(exc, "retry_after", None) or 0))
        finally:
            self.stopped.set()
            self.api.close()
            self.lock.close()

    def set_menu(self, record: dict) -> None:
        commands = [{"command": cmd.lstrip("/"), "description": desc[:256]} for cmd, desc in self.commands.items()
                    if re.fullmatch(r"/[a-z0-9_]{1,32}", cmd) and desc][:100]
        try:
            self.api.call("setMyCommands", commands=commands, scope={"type": "chat", "chat_id": record["chat_id"]})
        except TelegramError:
            pass

    def safe_error(self, exc: BaseException) -> str:
        return str(exc).replace(str(self.record.get("token") or "secret-not-present"), "[hidden]")[:300]

    def api_send(self, method: str, *, preview: bool = False, max_attempts: int | None = None, **fields: Any) -> Any:
        # Validate the binding before every message so reset/release cannot keep sending to the previous admin.
        # Drafts are replaceable. A committed message must survive an outage, with the sender isolated from the model.
        rich = method in ("sendRichMessage", "sendRichMessageDraft")
        limit = max_attempts if max_attempts is not None else 3 if rich or preview else None
        failures = 0
        reported = False
        while True:
            record = self.live_record()
            if record is None or record.get("chat_id") != fields.get("chat_id") or not record.get("admin_id"):
                raise TelegramError("Telegram pairing was released.")
            try:
                result = self.api.call(method, **fields)
                if reported:
                    self.notice(self, "Telegram message delivery restored.")
                return result
            except TelegramError as exc:
                if not exc.transient or (preview and exc.code == 429):
                    raise
                failures += 1
                bounded = limit is not None and (preview or max_attempts is not None or exc.code != 429)
                if bounded and failures >= limit:
                    raise
                if not reported and not bounded and failures >= 3:
                    self.notice(self, "Telegram message delivery temporarily interrupted. Retrying automatically.")
                    reported = True
                delay = min(30, 0.25 * 2 ** min(failures - 1, 7))
                if exc.retry_after is not None:
                    if max_attempts is not None and exc.retry_after > 5:
                        raise
                    delay = max(delay, exc.retry_after)
                if self.stopped.wait(delay):
                    raise

    def send(self) -> None:
        waterfall: Waterfall | None = None
        error = ""
        while not self.stopped.is_set():
            try:
                try:
                    queued_at, kind, data = self.events.get(timeout=0.2)
                except queue.Empty:
                    if waterfall is not None:
                        waterfall.tick()
                    continue
                if self.stopped.is_set() or not self.paired:
                    continue
                if waterfall is None:
                    def preview(method: str, **fields: Any) -> Any:
                        return self.api_send(method, preview=True, **fields)
                    waterfall = Waterfall(self.api_send, self.record["chat_id"], TelegramError,
                                          lambda value: setattr(self, "active_draft", value), self.mask_text,
                                          preview_call=preview)
                # Do not transmit a bot credential even if an accidental command or tool result prints it.
                def redact(value: Any) -> Any:
                    if isinstance(value, str):
                        return self.mask_text(value)
                    if isinstance(value, dict):
                        return {k: redact(v) for k, v in value.items()}
                    if isinstance(value, list):
                        return [redact(v) for v in value]
                    return value

                waterfall.event(kind, redact(data))
                # Completed blocks are committed by event() while catching up. Drafts are only useful live.
                if time.monotonic() - queued_at < DRAFT_MAX_LAG:
                    waterfall.tick()
                error = ""
            except (TelegramError, OSError, ValueError) as exc:
                if self.stopped.is_set():
                    return
                text = self.safe_error(exc)
                if text != error:
                    self.notice(self, f"Telegram output: {text}")
                    error = text
                self.stopped.wait(1)

    def mask_text(self, text: str) -> str:
        return text.replace(self.record["token"], "[Telegram token hidden]")
