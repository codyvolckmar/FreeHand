"""Folder-local tools, scoped raw Bot API calls, and the media/event handoff."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from freehand import cli, session, telegram, tui, ui
from fakes import FakeResponses, say
from repl_driver import Driver, wait_until
from test_telegram import BOT, FAKE_KEY, FakeBot, message


def pair(directory, folder):
    store = telegram.Pairings()
    record, proof = store.pair(directory.name, str(folder.resolve()), FAKE_KEY, BOT)
    assert store.claim(directory.name, record['generation'], message(1, proof))[0] == 'paired'
    return store, store.get(directory.name)


def document(update_id, *, user=91):
    update = message(update_id, '', user=user)
    update['message'].update(message_id=10, caption='Read the attachment',
                             document={'file_id': 'file-ref', 'file_name': 'notes.txt', 'file_size': 5})
    return update


def test_generic_tool_registry_stores_script_and_invokes_it_in_its_folder(tmp_path, monkeypatch, capfd):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('FREEHAND_SESSION', raising=False)
    assert cli.main(['tools', 'directory']) == 0
    scripts = Path(capfd.readouterr().out.strip())
    source = scripts / 'echo.py'
    source.write_text('import sys; print(sys.argv[1])\n')
    assert cli.main(['tools', 'register', '--description', 'echo input', 'echo', '--',
                     sys.executable, str(source)]) == 0
    capfd.readouterr()
    assert cli.main(['tools', 'run', 'echo', 'works']) == 0
    assert 'works' in capfd.readouterr().out
    assert cli.main(['tools', 'list']) == 0
    assert 'echo input' in capfd.readouterr().out
    other = tmp_path / 'other'
    other.mkdir()
    monkeypatch.chdir(other)
    assert cli.main(['tools', 'list']) == 0
    assert json.loads(capfd.readouterr().out) == []


def test_scoped_bot_api_reads_events_sends_and_downloads_files(tmp_path, monkeypatch, capsys):
    d = session.create(tmp_path, interactive=True)
    store, record = pair(d, tmp_path)
    generation = record['generation']
    assert store.claim(d.name, generation, document(2))[0] == 'event'
    assert store.claim(d.name, generation, document(3, user=99))[0] == 'ignore'
    assert store.claim(d.name, generation, message(4, 'private answer'), capture=False)[0] == 'message'
    assert not (store.event_dir(d.name, record) / '4.json').exists()
    callback = {'update_id': 5, 'callback_query': {'id': 'callback', 'from': {'id': 91},
                'message': {'chat': {'id': 91, 'type': 'private'}}, 'data': 'click'}}
    assert store.claim(d.name, generation, callback)[0] == 'event'
    monkeypatch.setenv('FREEHAND_SESSION', str(d))
    calls = []

    class API:
        def __init__(self, token):
            self.token = token
        def request(self, method, fields, uploads):
            calls.append((method, fields, uploads))
            return {'message_id': 123}
        def download(self, file_id, target):
            assert file_id == 'file-ref'
            return target.write(b'hello')
        def close(self):
            pass

    monkeypatch.setattr(telegram, 'BotAPI', API)
    assert cli.main(['tools', 'list']) == 0
    assert 'telegram' in capsys.readouterr().out
    assert cli.main(['telegram', 'events']) == 0
    assert [e['update_id'] for e in json.loads(capsys.readouterr().out)] == [2, 5]
    assert cli.main(['telegram', 'event', '2']) == 0
    assert json.loads(capsys.readouterr().out)['message']['document']['file_id'] == 'file-ref'
    file = tmp_path / 'received.txt'
    assert cli.main(['telegram', 'download', 'file-ref', str(file)]) == 0
    assert file.read_bytes() == b'hello'
    capsys.readouterr()
    assert cli.main(['tools', 'run', 'telegram', 'call', 'sendDocument', '{"caption":"file"}',
                     '--chat', '--file', f'document={file}']) == 0
    assert calls == [('sendDocument', {'chat_id': 91, 'caption': 'file'}, {'document': file})]
    assert FAKE_KEY not in capsys.readouterr().out
    assert cli.main(['telegram', 'call', 'sendMessage', '{"chat_id":92,"text":"no"}']) == 1
    assert cli.main(['telegram', 'call', 'getUpdates']) == 1
    assert len(calls) == 1 and FAKE_KEY not in capsys.readouterr().err


def test_generic_multipart_upload_streams_files_with_exact_content_length(tmp_path):
    photo = tmp_path / 'photo.png'
    photo.write_bytes(b'photo bytes')
    document_path = tmp_path / 'notes.txt'
    document_path.write_bytes(b'document bytes')

    class Connection:
        def __init__(self):
            self.headers = {}
            self.body = bytearray()
        def putrequest(self, method, path):
            assert (method, path) == ('POST', '/upload')
        def putheader(self, name, value):
            self.headers[name] = value
        def endheaders(self):
            pass
        def send(self, data):
            self.body.extend(data)

    conn = Connection()
    telegram.BotAPI.multipart(conn, '/upload', {'chat_id': 91, 'media': [{'media': 'attach://a'}]},
                              {'a': photo, 'b': document_path})
    assert len(conn.body) == int(conn.headers['Content-Length'])
    assert b'attach://a' in conn.body and b'photo bytes' in conn.body and b'document bytes' in conn.body
    assert b'filename="photo.png"' in conn.body


def test_remote_attachment_is_delivered_to_model_with_on_demand_event_reference(tmp_path, monkeypatch):
    bot = FakeBot(FAKE_KEY)
    monkeypatch.setattr(telegram, 'BotAPI', lambda _: bot)
    model = FakeResponses([[say('Received')]])
    drv = None
    try:
        session.save_setting('api_base', model.url)
        d = session.create(tmp_path, interactive=True)
        pair(d, tmp_path)
        drv = Driver(d, tmp_path)
        bot.updates.put(document(2))
        wait_until(lambda: model.requests, what='file attachment prompt')
        drv.wait_idle()
        sent = json.dumps(model.requests)
        assert 'telegram event 2' in sent and 'Read the attachment' in sent
        assert str(session.TELEGRAM_TOOL_SKILL) in sent and str(session.TOOL_SKILL) in sent
        assert telegram.BOT_API_DOCS not in sent
        assert 'file-ref' not in sent and FAKE_KEY not in sent
        assert 'Telegram' in drv.out and 'notes.txt' in drv.out
    finally:
        if drv is not None:
            drv.quit()
        model.close()


def test_remote_picker_and_update_restart_use_the_real_command_handler(tmp_path, monkeypatch):
    bot = FakeBot(FAKE_KEY)
    monkeypatch.setattr(telegram, 'BotAPI', lambda _: bot)
    model = FakeResponses([])
    launches = []
    monkeypatch.setattr(ui.selfupdate, 'from_npm', lambda: True)
    def update():
        assert drv.app.telegram_bridge.paused.is_set()
        return tmp_path / 'freehand', 'Updated successfully.'
    monkeypatch.setattr(ui.selfupdate, 'update_for_restart', update)
    monkeypatch.setattr(ui.selfupdate, 'relaunch', lambda launcher, cwd, args: launches.append((launcher, cwd, args)))
    drv = None
    try:
        session.save_setting('api_base', model.url)
        d = session.create(tmp_path, interactive=True)
        store, record = pair(d, tmp_path)
        drv = Driver(d, tmp_path)
        bot.updates.put(message(2, '/thinking'))
        wait_until(lambda: bot.sent('Reasoning summaries') and drv.app.telegram_question is not None,
                   what='remote picker')
        bot.updates.put(message(3, 'full'))
        wait_until(lambda: drv.app.renderer.thinking == 'full' and drv.app.telegram_question is None,
                   what='picker choice')
        drv.wait_idle()
        bot.updates.put(message(4, '/update'))
        wait_until(lambda: launches, what='remote update relaunch')
        assert bot.sent('Updated successfully.')
        assert any(method == 'setMyCommands' and any(c['command'] == 'update' for c in fields['commands'])
                   for method, fields in bot.calls)
        assert launches[0][2] == ['--resume', d.name]
        assert store.get(d.name)['generation'] == record['generation']
        assert not model.requests
    finally:
        if drv is not None:
            drv.quit()
        model.close()


def test_remote_new_session_keeps_binding_in_folder_and_secret_answers_are_private(tmp_path, monkeypatch):
    bot = FakeBot(FAKE_KEY)
    monkeypatch.setattr(telegram, 'BotAPI', lambda _: bot)
    model = FakeResponses([])
    answers = []
    original = ui.Interactive.command

    def command(app, text):
        if text == '/login':
            answers.append(app.secret('Test hidden input'))
            app.say('Secret received.')
            return None
        return original(app, text)

    monkeypatch.setattr(ui.Interactive, 'command', command)
    drv = None
    try:
        session.save_setting('api_base', model.url)
        old = session.create(tmp_path, interactive=True)
        store, record = pair(old, tmp_path)
        drv = Driver(old, tmp_path)
        bot.updates.put(message(2, '/login'))
        wait_until(lambda: bot.sent('Test hidden input') and drv.app.telegram_question is not None,
                   what='hidden remote question')
        secret = 'synthetic-private-answer'
        response = message(3, secret)
        response['message']['message_id'] = 3
        bot.updates.put(response)
        wait_until(lambda: answers == [secret] and bot.sent('Secret received.'), what='hidden answer')
        assert secret not in drv.out and not (store.event_dir(old.name, record) / '3.json').exists()
        assert any(method == 'deleteMessage' and args['message_id'] == 3 for method, args in bot.calls)
        drv.wait_idle()
        bot.updates.put(message(4, '/new'))
        wait_until(lambda: drv.app.dir != old and bot.sent('New session'), what='switch in the same folder')
        assert store.get(old.name) is None and store.get(drv.app.dir.name)['admin_id'] == 91
        assert store.event_dir(drv.app.dir.name, store.get(drv.app.dir.name)) == store.event_dir(old.name, record)
    finally:
        if drv is not None:
            drv.quit()
        model.close()


def test_clipboard_unavailable_wayland_does_not_write_into_terminal(tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace

    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('SSH_CONNECTION', raising=False)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(shutil, 'which', lambda cmd: f'/bin/{cmd}' if cmd in ('wl-copy', 'xclip') else None)
    calls, output = [], []
    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        raise subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(subprocess, 'run', run)
    terminal = SimpleNamespace(write_raw=output.append, flush=lambda: None)
    tui.copy_to_clipboard('hello', terminal)
    assert not calls and output == ['\x1b]52;c;aGVsbG8=\x07']
    monkeypatch.setenv('WAYLAND_DISPLAY', 'wayland-0')
    tui.copy_to_clipboard('hello', terminal)
    assert not calls
    monkeypatch.setenv('DISPLAY', ':0')
    tui.copy_to_clipboard('hello', terminal)
    assert calls[0][0][0] == 'xclip' and calls[0][1]['stderr'] == subprocess.DEVNULL
    assert output[-1] == '\x1b]52;c;aGVsbG8=\x07'


def test_tools_and_telegram_subskill_are_discoverable_in_the_paired_session(tmp_path, monkeypatch, capsys):
    from freehand import usercommands

    paired = session.create(tmp_path, interactive=True)
    other = session.create(tmp_path, interactive=True)
    pair(paired, tmp_path)
    parent = session.read_skill(session.TOOL_SKILL)
    child = session.read_skill(session.TELEGRAM_TOOL_SKILL)
    assert parent["name"] == "tools" and child["name"] == "telegram-tools"
    assert session.skills(tmp_path, project=False, session_dir=paired) == [parent, child]
    assert session.skills(tmp_path, project=False, session_dir=other) == [parent]
    assert session.skills(tmp_path / "elsewhere", project=False, session_dir=paired) == [parent]
    assert str(session.TOOL_SKILL) in usercommands.expand(tmp_path, "/tools recall", session_dir=other)
    assert usercommands.expand(tmp_path, "/telegram-tools send", session_dir=other) is None
    assert str(session.TELEGRAM_TOOL_SKILL) in usercommands.expand(tmp_path, "/telegram-tools send", session_dir=paired)
    monkeypatch.setenv("FREEHAND_SESSION", str(paired))
    child_dir = tmp_path / "subdir"
    child_dir.mkdir()
    monkeypatch.chdir(child_dir)
    assert cli.main(["skills"]) == 0
    assert str(session.TELEGRAM_TOOL_SKILL) in capsys.readouterr().out
    assert cli.main(["tools", "show", "telegram"]) == 0
    assert json.loads(capsys.readouterr().out)["skill"] == str(session.TELEGRAM_TOOL_SKILL)
