"""Private, per-session Telegram bot pairing and asynchronous conversation mirroring."""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import http.client
import json
from pathlib import Path
import queue
import re
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote
from typing import Any, Callable

from freehand.runtime import auth
from freehand.telegram_render import Waterfall

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]


BOT_FATHER = "https://t.me/BotFather"
PAIR_TTL = 600
POLL_SECONDS = 10
TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]{20,200}\Z")
USERNAME = re.compile(r"[A-Za-z0-9_]{3,64}\Z")


class TelegramError(ValueError):
    def __init__(self, message: str, code: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class RemoteInteraction(TelegramError):
    """This command needs a local terminal picker or credential prompt."""


@dataclass(frozen=True)
class Incoming:
    text: str
    images: tuple[tuple[str, bytes], ...] = ()


class BotAPI:
    """Small Bot API client. The credential stays in a private file and is never part of an error or URL shown."""

    def __init__(self, token: str) -> None:
        if not TOKEN.fullmatch(token):
            raise TelegramError("That does not look like a BotFather token. Paste the whole numeric-ID:secret token.")
        self.token = token
        self.lock = threading.Lock()
        self.connections: set[http.client.HTTPSConnection] = set()
        self.closed = False

    def call(self, method: str, **fields: Any) -> Any:
        timeout = POLL_SECONDS + 8 if method == "getUpdates" else 12
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=timeout)
        with self.lock:
            if self.closed:
                raise TelegramError("Telegram connection closed.")
            self.connections.add(conn)
        try:
            body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
            conn.request("POST", f"/bot{self.token}/{method}", body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise TelegramError("Telegram returned an oversized response.")
            answer = json.loads(raw)
            if not isinstance(answer, dict):
                raise TelegramError("Telegram returned invalid response data.")
            if not answer.get("ok") or response.status != 200:
                description = str(answer.get("description") or "Telegram request failed")
                description = description.replace(self.token, "[hidden]")
                delay = (answer.get("parameters") or {}).get("retry_after")
                raise TelegramError(description[:300], int(answer.get("error_code") or response.status),
                                    float(delay) if isinstance(delay, (int, float)) and delay >= 0 else None)
            return answer.get("result")
        except TelegramError:
            raise
        except (OSError, http.client.HTTPException, ValueError, TypeError):
            # Never put an exception containing the credential-bearing HTTPS request path in the conversation.
            raise TelegramError(f"Telegram {method} did not return a readable response.") from None
        finally:
            conn.close()
            with self.lock:
                self.connections.discard(conn)

    def photo(self, file_id: str, max_bytes: int = 4_000_000) -> bytes:
        file = self.call("getFile", file_id=file_id)
        path = file.get("file_path") if isinstance(file, dict) else None
        if (not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/")
                or (isinstance(file.get("file_size"), int) and file["file_size"] > max_bytes)):
            raise TelegramError("That photo cannot be loaded or is too large.")
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=12)
        with self.lock:
            if self.closed:
                raise TelegramError("Telegram connection closed.")
            self.connections.add(conn)
        try:
            conn.request("GET", f"/file/bot{self.token}/" + quote(path, safe="/"))
            response = conn.getresponse()
            data = response.read(max_bytes + 1)
            if response.status != 200 or len(data) > max_bytes:
                raise TelegramError("That photo could not be downloaded or is too large.")
            return data
        except (OSError, http.client.HTTPException):
            raise TelegramError("Telegram photo download failed.") from None
        finally:
            conn.close()
            with self.lock:
                self.connections.discard(conn)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for conn in list(self.connections):
                if conn.sock is not None:
                    with contextlib.suppress(OSError):
                        import socket
                        conn.sock.shutdown(socket.SHUT_RDWR)
                conn.close()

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

    def claim(self, sid: str, generation: str, update: dict) -> tuple[str, Any, dict] | None:
        """Claim an update once before executing user input, and atomically consume a valid pairing code."""
        update_id = update.get("update_id")
        if type(update_id) is not int:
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
                        action = "unsupported"
            stopped = update.get("stopped_message_generation") or {}
            stopped = stopped if isinstance(stopped, dict) else {}
            target = stopped.get("chat") or {}
            target = target if isinstance(target, dict) else {}
            if (target.get("type") == "private" and record.get("admin_id") is not None
                    and target.get("id") == record.get("chat_id")):
                action, value = "stop", stopped.get("draft_id")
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
                 notice: Callable[["Bridge", str], None], api: BotAPI | None = None) -> None:
        self.store, self.sid, self.record = store, sid, dict(record)
        self.received, self.notice = received, notice
        self.api = api or BotAPI(record["token"])
        self.generation = record["generation"]
        self.stopped = threading.Event()
        self.events: queue.Queue[tuple[str, dict]] = queue.Queue()
        self.active_draft: int | None = None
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
            self.events.put((kind, data))

    def reply(self, text: str) -> None:
        self.enqueue("notice", message=text)

    def poll(self) -> None:
        error = ""
        try:
            while not self.stopped.is_set():
                try:
                    record = self.live_record()
                    if not record:
                        return
                    updates = self.api.call("getUpdates", offset=record.get("offset", 0), timeout=POLL_SECONDS,
                                            allowed_updates=["message", "stopped_message_generation"])
                    if self.stopped.is_set():
                        return
                    if not isinstance(updates, list):
                        raise TelegramError("Telegram returned unexpected updates.")
                    error = ""
                    for update in updates:
                        if self.stopped.is_set():
                            return
                        if not isinstance(update, dict):
                            continue
                        claimed = self.store.claim(self.sid, self.generation, update)
                        if not claimed:
                            continue
                        action, value, self.record = claimed
                        if action == "paired":
                            self.notice(self, f"Telegram paired with @{record['username']} for this session.")
                            self.reply(f"**✅ Freehand paired**\n\nSession `{self.sid}`\n\n"
                                       f"Working folder: `{self.record['cwd']}`\n\n"
                                       "Send a prompt, or /help for commands. "
                                       "Only this private chat can control the session. /stop interrupts.")
                            try:
                                menu = {
                                    "help": "List session commands", "stop": "Interrupt the model",
                                    "status": "Session status", "model": "Select model", "effort": "Reasoning effort",
                                    "thinking": "Thinking display", "diff": "Workspace changes", "usage": "Token usage",
                                    "goal": "Set or manage a goal", "telegram": "Telegram pairing status or release",
                                }
                                commands = [{"command": cmd, "description": desc} for cmd, desc in menu.items()]
                                self.api.call("setMyCommands", commands=commands,
                                              scope={"type": "chat", "chat_id": self.record["chat_id"]})
                            except TelegramError:
                                pass
                        elif action == "message":
                            self.received(self, Incoming(value))
                        elif action == "stop" and value == self.active_draft and value is not None:
                            self.received(self, Incoming("/stop"))
                        elif action == "photo":
                            try:
                                photo = self.api.photo(value[0])
                            except TelegramError as exc:
                                self.reply(str(exc))
                            else:
                                self.received(self, Incoming(value[1] or "Look at this image.",
                                                             (("Telegram photo", photo),)))
                        elif action == "unsupported":
                            self.reply("Send a text prompt or a photo with a caption.")
                except (TelegramError, OSError, ValueError) as exc:
                    if self.stopped.is_set():
                        return
                    text = self.safe_error(exc)
                    if text != error:
                        self.notice(self, f"Telegram connection: {text}")
                        error = text
                    self.stopped.wait(max(2, min(60, getattr(exc, "retry_after", None) or 5)))
        finally:
            self.stopped.set()
            self.api.close()
            self.lock.close()

    def safe_error(self, exc: BaseException) -> str:
        return str(exc).replace(str(self.record.get("token") or "secret-not-present"), "[hidden]")[:300]

    def api_send(self, method: str, **fields: Any) -> Any:
        # Validate the binding before every message so reset/release cannot keep sending to the previous admin.
        for _ in range(4):
            record = self.live_record()
            if record is None or record.get("chat_id") != fields.get("chat_id") or not record.get("admin_id"):
                raise TelegramError("Telegram pairing was released.")
            try:
                return self.api.call(method, **fields)
            except TelegramError as exc:
                if exc.code != 429 or self.stopped.wait(min(60, exc.retry_after or 1)):
                    raise
        raise TelegramError("Telegram rate limit persisted.")

    def send(self) -> None:
        waterfall: Waterfall | None = None
        error = ""
        while not self.stopped.is_set():
            try:
                try:
                    kind, data = self.events.get(timeout=0.2)
                except queue.Empty:
                    if waterfall is not None:
                        waterfall.tick()
                    continue
                if self.stopped.is_set() or not self.paired:
                    continue
                if waterfall is None:
                    waterfall = Waterfall(self.api_send, self.record["chat_id"], TelegramError,
                                          lambda value: setattr(self, "active_draft", value), self.mask_text)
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
