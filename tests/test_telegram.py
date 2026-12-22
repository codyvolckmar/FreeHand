"""Offline pairing, authorization, terminal routing and Telegram streaming contracts."""
from __future__ import annotations

import json
import queue
import stat
import threading
import time

import pytest

from freehand import session, telegram
from freehand.telegram_render import Waterfall, chunk_markdown, render_markdown, text_units
from fakes import FakeResponses, call, say
from repl_driver import Driver, wait_until


# A synthetic credential recognized only by the fake Bot API in these tests.
FAKE_KEY = "123456:" + "test_" * 8
BOT = {"bot_id": 123456, "username": "freehand_test_bot"}


def message(update_id, text, *, user=91, kind="private", chat=None):
    return {"update_id": update_id, "message": {"text": text, "from": {"id": user, "is_bot": False},
                                               "chat": {"type": kind, "id": user if chat is None else chat}}}


def test_pairing_claims_private_admin_and_scopes_bots_to_sessions(tmp_path):
    store = telegram.Pairings(tmp_path / "bindings")
    record, code = store.pair("session-a", "/a", FAKE_KEY, BOT)
    generation = record["generation"]
    assert code not in store.path.read_text()
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.claim("session-a", generation, message(1, code, kind="group", chat=-1))[0] == "ignore"
    assert store.claim("session-a", generation, message(2, "wrong"))[0] == "ignore"
    assert store.claim("session-a", generation, message(3, "/start " + code))[0] == "paired"
    assert store.get("session-a")["admin_id"] == 91
    assert store.claim("session-a", generation, message(3, "duplicate")) is None
    assert store.claim("session-a", generation, message(4, "attacker", user=92))[0] == "ignore"
    assert store.claim("session-a", generation, message(5, "admin", kind="group", chat=-1))[0] == "ignore"
    assert store.claim("session-a", generation, message(6, "do work"))[:2] == ("message", "do work")
    with pytest.raises(telegram.TelegramError, match="already linked"):
        store.pair("session-b", "/b", FAKE_KEY, BOT)
    other, _ = store.pair("session-b", "/b", "222:" + "fake_" * 8, {"bot_id": 222, "username": "other_bot"})
    assert other["cwd"] == "/b" and store.get("session-a")["cwd"] == "/a"
    reset, code2 = store.pair("session-a", "/a", FAKE_KEY, BOT)
    assert code != code2 and reset["admin_id"] is None
    assert store.claim("session-a", generation, message(7, "old session")) is None
    assert store.claim("session-a", reset["generation"], message(7, code))[0] == "ignore"
    assert store.claim("session-a", reset["generation"], message(8, code2, user=92))[0] == "paired"
    assert store.release("session-a", reset["generation"])
    assert store.get("session-a") is None and store.get("session-b") is not None


def test_expired_pair_code_does_not_authorize(tmp_path, monkeypatch):
    store = telegram.Pairings(tmp_path)
    record, code = store.pair("s", "/example", FAKE_KEY, BOT)
    monkeypatch.setattr(telegram.time, "time", lambda: record["expires"] + 1)
    assert store.claim("s", record["generation"], message(1, code))[0] == "ignore"
    assert store.get("s")["admin_id"] is None


def test_bot_lock_prevents_duplicate_pollers(tmp_path):
    store = telegram.Pairings(tmp_path)
    with store.polling_lock(BOT["bot_id"]):
        with pytest.raises(telegram.TelegramError, match="already connected"):
            store.polling_lock(BOT["bot_id"])
    with store.polling_lock(BOT["bot_id"]):
        pass


def test_rich_markdown_and_legacy_entities_preserve_structure():
    source = "# Heading\n\n**bold** and _italic_ & <script>\n\n[docs](https://example.com)\n\n" \
             "| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint('<tag>')\n```"
    rich = render_markdown(source)
    assert "<h1>Heading</h1>" in rich and "<table>" in rich and "<td>1</td>" in rich
    assert '<a href="https://example.com">docs</a>' in rich and 'class="language-python"' in rich
    assert "&lt;script&gt;" in rich and "<script>" not in rich
    legacy = render_markdown(source, rich=False)
    assert "<b>Heading</b>" in legacy and "<i>italic</i>" in legacy
    assert "<pre>A | B\n1 | 2" in legacy and "&lt;tag&gt;" in legacy
    assert all(text_units(part) < 4096 for part in chunk_markdown("```python\n" + "print('😀')\n" * 900 + "```"))
    assert all(part.count("```") >= 2 for part in chunk_markdown("```python\n" + "print('😀')\n" * 900 + "```"))


def test_waterfall_streams_drafts_before_committing_thinking_and_answer():
    calls = []
    def send(method, **fields):
        calls.append((method, fields))
        return {"message_id": len(calls)}

    water = Waterfall(send, 91, telegram.TelegramError)
    water.event("model_call", {})
    water.event("stream", {"event": "response.reasoning_summary_text.delta", "data": {"delta": "First live token"}})
    water.tick(force=True)
    assert any(method == "sendRichMessageDraft" and "First live token" in args["rich_message"]["html"]
               for method, args in calls)
    assert not any(method == "sendRichMessage" and "First live token" in args["rich_message"]["html"]
                   for method, args in calls)
    water.event("stream", {"event": "response.reasoning_summary_text.delta", "data": {"delta": " then more"}})
    water.event("stream", {"event": "response.reasoning_summary_part.done", "data": {}})
    water.event("tool_start", {"name": "bash", "args": {"command": "ls"}})
    water.event("tool_end", {"name": "bash", "result": "README.md"})
    water.event("model_call", {})
    water.event("stream", {"event": "response.output_text.delta", "data": {"delta": "**Done**"}})
    water.tick(force=True)
    water.event("stream", {"event": "response.completed", "data": {}})
    water.event("turn_end", {"status": "replied", "summary": "**Done**"})
    messages = [args["rich_message"]["html"] for method, args in calls if method == "sendRichMessage"]
    assert sum("First live token then more" in text for text in messages) == 1
    assert any("README.md" in text for text in messages)
    assert sum("<strong>Done</strong>" in text for text in messages) == 1


def test_legacy_telegram_uses_one_edited_message_when_drafts_unavailable():
    calls = []
    def send(method, **fields):
        calls.append((method, fields))
        if method in ("sendRichMessageDraft", "sendMessageDraft"):
            raise telegram.TelegramError("Method not found", 404)
        return {"message_id": 42}

    water = Waterfall(send, 91, telegram.TelegramError)
    water.append("answer", "One")
    water.tick(force=True)
    water.append("answer", " two")
    water.tick(force=True)
    water.flush()
    assert sum(method == "sendMessage" for method, _ in calls) == 1
    assert calls[-1][0] == "editMessageText" and calls[-1][1]["message_id"] == 42
    assert "One two" in calls[-1][1]["text"]


def test_rich_transport_resets_fall_back_without_losing_the_answer():
    calls = []

    def send(method, **fields):
        calls.append((method, fields))
        if method in ("sendRichMessageDraft", "sendRichMessage"):
            raise telegram.TelegramError("ConnectionResetError", transient=True)
        return {"message_id": 42}

    water = Waterfall(send, 91, telegram.TelegramError)
    water.append("answer", "**First**")
    water.tick(force=True)
    water.append("answer", " second")
    water.tick(force=True)
    water.flush()
    assert any(method == "sendMessageDraft" and "First" in args["text"] for method, args in calls)
    assert [args["text"] for method, args in calls if method == "sendMessage"] == ["<b>First</b> second"]
    assert not water.rich and not water.rich_drafts


def test_reset_https_connection_is_retryable_and_credential_safe(monkeypatch):
    class Connection:
        def request(self, *args, **kwargs):
            raise ConnectionResetError("fixture transport reset " + FAKE_KEY)

        def close(self):
            pass

    monkeypatch.setattr(telegram.http.client, "HTTPSConnection", lambda *_args, **_kwargs: Connection())
    with pytest.raises(telegram.TelegramError) as caught:
        telegram.BotAPI(FAKE_KEY).call("sendRichMessageDraft", chat_id=91)
    assert caught.value.transient and FAKE_KEY not in str(caught.value)


def test_bot_api_reuses_healthy_connections_and_replaces_a_reset_socket(monkeypatch):
    connections = []

    class Response:
        status = 200

        def read(self, _size):
            return b'{"ok":true,"result":true}'

    class Connection:
        sock = None

        def __init__(self, *_args, **_kwargs):
            self.failed = self.closed = False
            connections.append(self)

        def request(self, *_args, **_kwargs):
            if self.failed:
                raise ConnectionResetError()

        def getresponse(self):
            return Response()

        def close(self):
            self.closed = True

    monkeypatch.setattr(telegram.http.client, "HTTPSConnection", Connection)
    api = telegram.BotAPI(FAKE_KEY)
    try:
        assert api.call("getMe") and api.call("getMe")
        assert len(connections) == 1
        connections[0].failed = True
        with pytest.raises(telegram.TelegramError):
            api.call("getMe")
        assert connections[0].closed and api.call("getMe")
        assert len(connections) == 2
    finally:
        api.close()
    assert connections[1].closed


def test_bridge_retries_transient_output_and_falls_back_to_plain_messages(tmp_path):
    store = telegram.Pairings(tmp_path)
    record, code = store.pair("s", str(tmp_path), FAKE_KEY, BOT)
    assert store.claim("s", record["generation"], message(1, code))[0] == "paired"
    record = store.get("s")
    notices, attempts = [], []

    class ResetBot(FakeBot):
        def call(self, method, **fields):
            attempts.append(method)
            if method in ("sendRichMessageDraft", "sendRichMessage"):
                raise telegram.TelegramError("ConnectionResetError", transient=True)
            if method == "sendMessage" and attempts.count(method) == 1:
                raise telegram.TelegramError("ConnectionResetError", transient=True)
            return super().call(method, **fields)

    bot = ResetBot(FAKE_KEY)
    bridge = telegram.Bridge(store, "s", record, lambda *_: None, lambda _, text: notices.append(text), api=bot)
    try:
        bridge.start()
        bridge.enqueue("model_call")
        bridge.enqueue("stream", event="response.reasoning_summary_text.delta", data={"delta": "Thinking live"})
        bridge.enqueue("stream", event="response.reasoning_summary_part.done", data={})
        bridge.enqueue("stream", event="response.output_text.delta", data={"delta": "Final answer"})
        bridge.enqueue("stream", event="response.completed", data={})
        bridge.enqueue("turn_end", status="replied", summary="Final answer")
        wait_until(lambda: bot.sent("Turn complete"), what="successful compatible delivery")
        assert bot.sent("Thinking live") and bot.sent("Final answer")
        assert attempts.count("sendRichMessageDraft") == 3 and attempts.count("sendRichMessage") == 3
        assert not any("Telegram output:" in notice for notice in notices)
        messages = [fields["text"] for method, fields in bot.calls if method == "sendMessage"]
        assert sum("Final answer" in text for text in messages) == 1
    finally:
        bridge.close()


def test_tool_output_streams_with_private_values_hidden(tmp_path):
    calls = []
    def send(method, **fields):
        calls.append((method, fields))
        return {"message_id": len(calls)}

    output = tmp_path / "tool.log"
    output.write_text("live first line\n" + FAKE_KEY)
    water = Waterfall(send, 91, telegram.TelegramError, redact=lambda text: text.replace(FAKE_KEY, "[hidden]"))
    water.event("tool_start", {"name": "bash", "args": {"command": "run"}, "output": str(output)})
    water.tick(force=True)
    assert any(method == "sendRichMessageDraft" and "live first line" in args["rich_message"]["html"]
               for method, args in calls)
    water.event("tool_end", {"name": "bash", "result": "live first line\n" + FAKE_KEY + "\nfinished"})
    assert FAKE_KEY not in json.dumps(calls)
    assert sum("live first line" in args["rich_message"]["html"] for method, args in calls
               if method == "sendRichMessage") == 1
    assert any("finished" in args["rich_message"]["html"] for method, args in calls if method == "sendRichMessage")


class FakeBot:
    def __init__(self, token):
        self.token = token
        self.updates = queue.Queue()
        self.calls = []
        self.closed = False
        self.lock = threading.Lock()

    def identify(self):
        return BOT

    def call(self, method, **fields):
        if method == "getUpdates":
            try:
                item = self.updates.get(timeout=0.05)
            except queue.Empty:
                return []
            return [item]
        with self.lock:
            self.calls.append((method, fields))
            return {"message_id": len(self.calls)}

    def close(self):
        self.closed = True

    def sent(self, text):
        with self.lock:
            return any(text in json.dumps(fields, ensure_ascii=False) for method, fields in self.calls
                       if method.startswith(("send", "edit")))


def test_terminal_pairs_and_routes_remote_prompts_commands_and_busy_interjections(tmp_path, monkeypatch):
    bot = FakeBot(FAKE_KEY)
    monkeypatch.setattr(telegram, "BotAPI", lambda token: bot)
    monkeypatch.setattr(telegram.secrets, "token_urlsafe", lambda n: "pair-proof-abc")
    model = FakeResponses([[call("bash", 1, command="sleep 1; echo tool-result")], [say("Finished from model.")],
                           [say("Reply to the second prompt.")]])
    drv = None
    try:
        session.save_setting("api_base", model.url)
        directory = session.create(tmp_path, interactive=True)
        drv = Driver(directory, tmp_path)
        drv.send("/telegram\r")
        wait_until(lambda: drv.app.asking == "Telegram bot token", what="secret Telegram prompt")
        drv.send(FAKE_KEY + "\r")
        wait_until(lambda: "pair-proof-abc" in drv.out and drv.app.telegram_bridge is not None,
                   what="pairing instructions")
        assert FAKE_KEY not in drv.out
        bot.updates.put(message(1, "/start pair-proof-abc", user=72))
        wait_until(lambda: drv.app.telegram_bridge.paired and bot.sent("Freehand paired"), what="pairing confirmation")
        bot.updates.put(message(2, "unauthorized", user=91))
        bot.updates.put(message(3, "first prompt from Telegram", user=72))
        wait_until(lambda: drv.app.busy and model.requests, what="remote turn")
        bot.updates.put(message(4, "queued remote thought", user=72))
        wait_until(lambda: drv.app.queued == ["queued remote thought"], what="remote interjection queued")
        drv.wait_idle()
        wait_until(lambda: bot.sent("Finished from model.") and bot.sent("tool-result"), what="waterfall")
        wait_until(lambda: bot.sent("tok/s (incl. prefill)"), what="turn throughput")
        assert "tok/s (incl. prefill)" in drv.out
        assert "Telegram" in drv.out and "first prompt from Telegram" in drv.out
        assert "queued remote thought" in drv.out and len(model.requests) == 2
        assert "unauthorized" not in json.dumps(model.requests)
        assert "queued remote thought" in json.dumps(model.requests[-1])
        journal = (directory / "log" / "journal.jsonl").read_text()
        assert '"source": "telegram"' in journal and FAKE_KEY not in journal
        bot.updates.put(message(5, "/status", user=72))
        wait_until(lambda: bot.sent("This session") and bot.sent("model calls 2"), what="slash command output")
        drv.send("draft typed locally")
        wait_until(lambda: drv.app.prompt.buffer.text == "draft typed locally", what="local draft")
        bot.updates.put(message(6, "second remote prompt", user=72))
        wait_until(lambda: len(model.requests) == 3, what="second remote turn")
        drv.wait_idle()
        assert drv.app.prompt.buffer.text == "draft typed locally"
        bot.updates.put(message(7, "/telegram release", user=72))
        wait_until(lambda: drv.app.telegram_bridge is None and bot.sent("Telegram released")
                   and drv.app.telegram_store.get(directory.name) is None, what="release")
        wait_until(lambda: drv.app.prompt.app.is_running, what="prompt after release")
        assert FAKE_KEY not in (directory / "config.json").read_text()
        drv.send("\x03")  # clear the local draft
        wait_until(lambda: not drv.app.prompt.buffer.text, what="draft cleared")
    finally:
        if drv is not None:
            if drv.app.prompt.buffer.text:
                drv.send("\x03")
            drv.quit()
        model.close()


def test_paired_bots_reconnect_to_their_own_folders(tmp_path, monkeypatch):
    other_key = "222:" + "fake_" * 8
    bots = {key: FakeBot(key) for key in (FAKE_KEY, other_key)}
    monkeypatch.setattr(telegram, "BotAPI", lambda token: bots[token])
    store = telegram.Pairings()
    model = FakeResponses([[say("first folder reply")], [say("second folder reply")]])
    session.save_setting("api_base", model.url)
    drivers = []
    try:
        for index, (key, bot) in enumerate(bots.items()):
            folder = tmp_path / str(index)
            folder.mkdir()
            directory = session.create(folder, interactive=True)
            identity = BOT if index == 0 else {"bot_id": 222, "username": "second_bot"}
            record, code = store.pair(directory.name, str(folder.resolve()), key, identity)
            assert store.claim(directory.name, record["generation"], message(1, code))[0] == "paired"
            drv = Driver(directory, folder)
            drivers.append((drv, bot, directory))
            assert drv.app.telegram_bridge.paired
            assert drv.app.telegram_bridge.record["cwd"] == str(folder.resolve())
            assert "Telegram reconnected" in drv.out
        for index, (drv, bot, directory) in enumerate(drivers):
            bot.updates.put(message(2, f"prompt for folder {index}"))
            wait_until(lambda: len(model.requests) == index + 1, what=f"folder {index} request")
            drv.wait_idle()
            wait_until(lambda: bot.sent(f"{'first' if index == 0 else 'second'} folder reply"), what="folder reply")
            journal = (directory / "log" / "journal.jsonl").read_text()
            assert f"prompt for folder {index}" in journal and f"prompt for folder {1-index}" not in journal
        assert not bots[FAKE_KEY].sent("second folder reply")
        assert not bots[other_key].sent("first folder reply")
    finally:
        for drv, _, _ in reversed(drivers):
            drv.quit()
        model.close()


def test_bridge_skips_stale_drafts_and_resumes_live_streaming(tmp_path):
    store = telegram.Pairings(tmp_path)
    record, code = store.pair("s", str(tmp_path), FAKE_KEY, BOT)
    assert store.claim("s", record["generation"], message(1, code))[0] == "paired"
    bot = FakeBot(FAKE_KEY)
    bridge = telegram.Bridge(store, "s", store.get("s"), lambda *_: None, lambda *_: None, api=bot)
    stale = time.monotonic() - telegram.DRAFT_MAX_LAG - 1
    bridge.events.put((stale, "model_call", {}))
    for text in ("Old ", "thought"):
        bridge.events.put((stale, "stream", {"event": "response.reasoning_summary_text.delta", "data": {"delta": text}}))
    bridge.events.put((stale, "stream", {"event": "response.reasoning_summary_part.done"}))
    bridge.events.put((stale, "stream", {"event": "response.output_text.delta", "data": {"delta": "Old answer"}}))
    bridge.events.put((stale, "stream", {"event": "response.completed"}))
    bridge.events.put((stale, "turn_end", {"status": "replied", "summary": "Old answer"}))
    try:
        bridge.start()
        wait_until(lambda: bot.sent("Turn complete"), what="catching up with completed blocks")
        assert bot.sent("Old thought") and bot.sent("Old answer")
        assert not any("Draft" in method for method, _ in bot.calls)
        bridge.enqueue("model_call")
        bridge.enqueue("stream", event="response.reasoning_summary_text.delta", data={"delta": "Live thought"})
        wait_until(lambda: any("Draft" in method and "Live thought" in str(fields) for method, fields in bot.calls),
                   what="resumed live draft")
    finally:
        bridge.close()
