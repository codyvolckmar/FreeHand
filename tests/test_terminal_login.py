"""Sign in, switch connections in a live conversation, and keep the same session over Telegram."""
from __future__ import annotations

import json

from fake_providers import FakeChat
from fakes import FakeResponses, say
from freehand import session, telegram
from freehand.runtime import agent as runtime, auth, providers
from repl_driver import Driver, wait_until
from test_telegram import BOT, FAKE_KEY, FakeBot, message


def test_login_openrouter_switches_in_place_and_reuses_saved_credentials(tmp_path, monkeypatch):
    local = FakeChat([{'content': 'First reply.', 'reasoning': 'old vendor reasoning'}, {'content': 'Back locally.'}])
    remote = FakeChat([{'content': 'Remote reply.'}])
    local.models = ['local-model']
    remote.models = ['router/model-a', 'router/model-b']
    monkeypatch.setitem(session.SERVICES['ollama'], 'api_base', local.url + '/v1')
    monkeypatch.setitem(session.SERVICES['openrouter'], 'api_base', remote.url + '/v1')
    monkeypatch.setattr('freehand.contextwindow.ollama_window', lambda *_: 65536)
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    drv = None
    try:
        session.set_default_provider(providers.CHAT, {**session.service_settings('ollama'), 'model': 'local-model',
                                                      'request_extra': {'temperature': 0.7}, 'max_output_tokens': 1024})
        session.save_setting('model', 'local-model')
        session.save_setting('request_extra', {'temperature': 0.7})
        session.save_setting('max_output_tokens', 1024)
        d = session.create(tmp_path, interactive=True)
        drv = Driver(d, tmp_path)
        drv.turn('First prompt')
        observer = runtime.Agent(d)
        observer.start()
        drv.send('/login openrouter\r')
        wait_until(lambda: drv.app.asking == 'OpenRouter API key', what='hidden provider key')
        drv.send('fixture-openrouter-key\r')
        wait_until(lambda: drv.app.asking == 'OpenRouter model', what='provider model list')
        drv.send('router/model-b\r')
        wait_until(lambda: drv.app.agent.cfg.get('model') == 'router/model-b', what='active provider model')
        drv.wait_idle()
        assert drv.app.dir == d
        cfg = drv.app.agent.cfg
        assert cfg['api_base'] == remote.url + '/v1' and cfg['api_key_env'] == 'OPENROUTER_API_KEY'
        assert cfg['auth'] == 'api_key' and cfg['request_extra'] is None and cfg['max_output_tokens'] is None
        assert auth.Store().api_keys()['OPENROUTER_API_KEY'] == 'fixture-openrouter-key'
        assert 'fixture-openrouter-key' not in drv.out
        assert 'old vendor reasoning' not in json.dumps(drv.app.agent.items)
        assert observer.sync() and observer.cfg['api_base'] == remote.url + '/v1'
        assert observer.cfg['model'] == 'router/model-b'
        drv.turn('Continue on OpenRouter')
        assert remote.headers[0]['authorization'] == 'Bearer fixture-openrouter-key'
        assert remote.requests[0]['model'] == 'router/model-b'
        assert 'First reply.' in json.dumps(remote.requests[0]['messages'])
        assert 'temperature' not in remote.requests[0]
        drv.send('/login ollama\r')
        wait_until(lambda: drv.app.asking == 'Ollama (local) model', what='local model list')
        drv.send('\r')
        wait_until(lambda: drv.app.agent.cfg.get('model') == 'local-model', what='local model restored')
        drv.wait_idle()
        assert drv.app.agent.cfg['auth'] == 'none' and drv.app.dir == d
        drv.turn('Continue locally')
        assert 'authorization' not in local.headers[-1]
        drv.send('/login openrouter\r')
        wait_until(lambda: drv.app.asking == 'OpenRouter model', what='saved key skips credential prompt')
        drv.send('\r')
        wait_until(lambda: drv.app.agent.cfg.get('model') == 'router/model-b', what='saved model restored')
        drv.wait_idle()
        drv.send('/login openrouter --replace\r')
        wait_until(lambda: drv.app.asking == 'OpenRouter API key', what='replacement key prompt')
        drv.send('\x1b')
        drv.wait_idle()
        assert auth.Store().api_keys()['OPENROUTER_API_KEY'] == 'fixture-openrouter-key'
        assert drv.app.dir == d
    finally:
        if drv is not None:
            drv.quit()
        local.close()
        remote.close()


def test_remote_login_converts_live_responses_session_to_openrouter(tmp_path, monkeypatch):
    local = FakeResponses([[say('Earlier response.')]])
    remote = FakeChat([{'content': 'Later response.'}])
    remote.models = ['router/model']
    monkeypatch.setitem(session.SERVICES['openrouter'], 'api_base', remote.url + '/v1')
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    bot = FakeBot(FAKE_KEY)
    monkeypatch.setattr(telegram, 'BotAPI', lambda _: bot)
    drv = None
    try:
        session.save_setting('api_base', local.url)
        d = session.create(tmp_path, interactive=True)
        store = telegram.Pairings()
        record, proof = store.pair(d.name, str(tmp_path.resolve()), FAKE_KEY, BOT)
        assert store.claim(d.name, record['generation'], message(1, proof))[0] == 'paired'
        drv = Driver(d, tmp_path)
        bot.updates.put(message(2, 'Earlier question'))
        wait_until(lambda: local.requests, what='first model call')
        drv.wait_idle()
        bot.updates.put(message(3, '/login openrouter'))
        wait_until(lambda: bot.sent('OpenRouter API key') and drv.app.telegram_question is not None,
                   what='remote key question')
        answer = message(4, 'fixture-remote-key')
        answer['message']['message_id'] = 4
        bot.updates.put(answer)
        wait_until(lambda: bot.sent('OpenRouter model') and drv.app.telegram_question is not None,
                   what='remote model picker')
        bot.updates.put(message(5, 'router/model'))
        wait_until(lambda: drv.app.agent.cfg.get('model') == 'router/model', what='remote connection switch')
        drv.wait_idle()
        assert drv.app.dir == d and drv.app.telegram_bridge.paired
        assert drv.app.agent.provider.name == providers.CHAT
        assert not (store.event_dir(d.name, record) / '4.json').exists()
        assert 'fixture-remote-key' not in drv.out
        assert 'fixture-remote-key' not in (d / 'log' / 'journal.jsonl').read_text()
        bot.updates.put(message(6, 'Later question'))
        wait_until(lambda: remote.requests, what='new provider model call')
        drv.wait_idle()
        assert remote.headers[0]['authorization'] == 'Bearer fixture-remote-key'
        assert 'Earlier response.' in json.dumps(remote.requests[0]['messages'])
        assert 'Later question' in json.dumps(remote.requests[0]['messages'])
        assert bot.sent('This session now uses router/model')
    finally:
        if drv is not None:
            drv.quit()
        local.close()
        remote.close()
