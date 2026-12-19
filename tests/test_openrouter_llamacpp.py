"""Sign in with OpenRouter (OAuth PKCE issues a key) and the llama.cpp server connection preset."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from freehand import cli, openrouter, session
from freehand.runtime import auth, providers
import test_web_e2e as e2e
import test_workbench as wb

client = wb.client
chrome_page = e2e.chrome_page
KEY = "sk-or-v1-issued-never-shown"


@pytest.fixture(autouse=True)
def no_env_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_openrouter(monkeypatch):
    """OpenRouter's key endpoint: it issues KEY only for the verifier whose challenge the sign-in sent."""
    seen: dict = {}

    class Opener:
        def open(self, req, timeout=None):
            body = json.loads(req.data)
            seen.update(url=req.full_url, body=body)
            digest = hashlib.sha256(body["code_verifier"].encode()).digest()
            ok = base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == seen["challenge"]
            return FakeResponse(json.dumps({"key": KEY if ok and body["code"] == "the-code" else ""}).encode())
    monkeypatch.setattr(auth, "api_opener", lambda *h: Opener())
    return seen


def browser(seen):
    """The person's browser: authorizes on OpenRouter, which redirects to the callback with the code."""
    def open_url(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert url.startswith("https://openrouter.ai/auth?") and q["code_challenge_method"] == "S256"
        assert q["callback_url"].startswith("http://localhost:")
        seen["challenge"] = q["code_challenge"]
        back = q["callback_url"].replace("localhost", "127.0.0.1") + "?" + urllib.parse.urlencode(
            {"code": "the-code", "state": q["state"]})
        threading.Thread(target=lambda: urllib.request.urlopen(back, timeout=5).read(), daemon=True).start()
    return open_url


def test_sign_in_exchanges_code_with_its_verifier(monkeypatch):
    seen = fake_openrouter(monkeypatch)
    assert openrouter.sign_in(open_browser=browser(seen), notify=lambda t: None, timeout=10) == KEY
    assert seen["url"] == openrouter.KEYS_URL and seen["body"]["code"] == "the-code"


def test_sign_in_refuses_a_callback_for_another_sign_in(monkeypatch):
    fake_openrouter(monkeypatch)

    def forged(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        back = q["callback_url"].replace("localhost", "127.0.0.1") + "?code=x&state=other"
        try:
            urllib.request.urlopen(back, timeout=5)
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    with pytest.raises(auth.AuthError, match="timed out"):
        openrouter.sign_in(open_browser=forged, notify=lambda t: None, timeout=0.5)


def test_cli_login_openrouter_browser_saves_key_and_makes_it_default(monkeypatch, capsys):
    monkeypatch.setattr(openrouter, "sign_in", lambda **kw: KEY)
    assert cli.main(["login", "openrouter", "--browser"]) == 0
    out = capsys.readouterr().out
    assert "Signed in with OpenRouter" in out and KEY not in out
    assert auth.Store().api_keys()["OPENROUTER_API_KEY"] == KEY
    settings = session.load_settings()
    assert settings["provider"] == providers.CHAT and settings["api_base"] == "https://openrouter.ai/api/v1"


def test_cli_login_openrouter_browser_refuses_on_a_remote_machine(monkeypatch, capsys):
    monkeypatch.setenv("SSH_CONNECTION", "1 2 3 4")
    monkeypatch.setattr(openrouter, "sign_in", lambda **kw: pytest.fail("no sign-in over SSH"))
    assert cli.main(["login", "openrouter", "--browser"]) == 1
    assert "freehand login openrouter" in capsys.readouterr().err


def wait_signin(client):
    for _ in range(100):
        status, data = client.request("/api/settings")
        if data["signin"].get("done") or data["signin"].get("error"):
            return data["signin"]
        time.sleep(0.05)
    raise AssertionError("sign-in never finished")


def test_web_sign_in_saves_key_under_the_connections_variable(client, monkeypatch):
    monkeypatch.setattr(openrouter, "sign_in", lambda open_browser, **kw: open_browser("https://openrouter.ai/auth")
                        or KEY)
    status, data = wb.post(client, "connection", name="OR", config={
        "provider": providers.CHAT, "api_base": "https://openrouter.ai/api/v1", "model": "x/y", "auth": "api_key"})
    assert status == 200, data
    cid = data["id"]
    status, data = client.request("/api/login", {"service": "openrouter", "browser": True, "id": cid})
    assert status == 200 and data["signin"]["url"] == "https://openrouter.ai/auth"
    assert wait_signin(client)["done"] is True
    env = session.read_settings()["connections"][cid]["config"]["api_key_env"]
    assert auth.Store().api_keys()[env] == KEY
    status, data = wb.get(client, "connections")
    assert next(p for p in data["items"] if p["id"] == cid)["credential"]["ready"] is True


def test_web_sign_in_without_a_connection_saves_openrouters_key(client, monkeypatch):
    monkeypatch.setattr(openrouter, "sign_in", lambda open_browser, **kw: open_browser("u") or KEY)
    assert client.request("/api/login", {"service": "openrouter", "browser": True})[0] == 200
    assert wait_signin(client)["done"] is True
    assert auth.Store().api_keys()["OPENROUTER_API_KEY"] == KEY


def test_web_sign_in_reports_failure_without_saving(client, monkeypatch):
    def fail(open_browser, **kw):
        raise auth.AuthError("OpenRouter did not issue a key (HTTP 400); sign in again")
    monkeypatch.setattr(openrouter, "sign_in", fail)
    assert client.request("/api/login", {"service": "openrouter", "browser": True})[0] == 200
    assert "HTTP 400" in wait_signin(client)["error"]
    assert "OPENROUTER_API_KEY" not in auth.Store().api_keys()


def test_llamacpp_preset_is_offered_with_a_key(client):
    status, data = wb.get(client, "connections")
    preset = next(p for p in data["presets"] if p["id"] == "llamacpp")
    assert preset["config"] == {"provider": providers.CHAT, "api_base": "http://localhost:8080/v1",
                                "auth": "api_key"}


def test_llamacpp_connection_on_another_machine_keeps_its_own_key(client):
    config = {"provider": providers.CHAT, "api_base": "https://llama.example.net:8443/v1", "auth": "api_key",
              "model": "qwen"}
    status, data = wb.post(client, "connection", name="llama.cpp server", config=config, key="llama-secret",
                           default=True)
    assert status == 200, data
    cfg = session.new_config(client.hub.cwd, interactive=True)
    assert cfg["api_base"] == "https://llama.example.net:8443/v1" and cfg["model"] == "qwen"
    assert cfg["api_key_env"].startswith("FREEHAND_CONNECTION_")
    assert providers.api_key(cfg["api_key_env"]) == "llama-secret"
    assert session.credentials_problem(cfg) is None


@pytest.fixture
def web(tmp_path, chrome_page, monkeypatch):
    from freehand import server, ui
    monkeypatch.setattr(ui, "_fetch_models", lambda cfg: [])
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    chrome_page.navigate(server.address(httpd, hub))
    chrome_page.wait_for("Boolean(view.overview && view.overview.version)")
    chrome_page.eval("document.getElementById('settings').click()")
    yield chrome_page
    httpd.shutdown()
    httpd.server_close()


def pick(page, service):
    tile = f"#dialog .service-tile[data-service={service}]"
    page.wait_for(f"Boolean(document.querySelector('{tile}'))")
    page.eval(f"document.querySelector('{tile}').click()")


def test_web_adds_a_llamacpp_server_with_its_key(web):
    from browser_ui import review_screenshots
    pick(web, "llamacpp")
    address = "#dialog input[aria-label=Address]"
    web.wait_for(f"document.querySelector('{address}')?.value === 'http://localhost:8080/v1'")
    review_screenshots(web, "add-llamacpp")
    add = "[...document.querySelectorAll('#dialog button.ink')].find(b => b.textContent === 'Add connection').click()"
    web.eval(f"""(() => {{
        document.querySelector('{address}').value = 'http://gpu-box.lan:8080/v1';
        document.querySelector('#dialog input[type=password]').value = 'llama-secret';
        {add};
    }})()""")
    # a key never crosses the network in the clear: another machine is reached over HTTPS
    web.wait_for("document.getElementById('notice').textContent.includes('Remote endpoints must use HTTPS')")
    assert not session.read_settings().get("connections")
    web.eval(f"document.querySelector('{address}').value = 'https://gpu-box.lan:8443/v1'; {add}")
    web.wait_for("[...document.querySelectorAll('#dialog .model-conn')]"
                 ".some(c => c.textContent.includes('llama.cpp server'))")
    profile = next(p for p in session.read_settings()["connections"].values() if p["name"] == "llama.cpp server")
    assert profile["config"]["api_base"] == "https://gpu-box.lan:8443/v1" and profile["config"]["auth"] == "api_key"
    assert auth.Store().api_keys()[profile["config"]["api_key_env"]] == "llama-secret"
    assert not web.exceptions, web.exceptions


def test_web_adds_openrouter_by_signing_in(web, monkeypatch):
    from browser_ui import review_screenshots
    monkeypatch.setattr(openrouter, "sign_in", lambda open_browser, **kw: open_browser("about:blank") or KEY)
    pick(web, "openrouter")
    web.wait_for("[...document.querySelectorAll('#dialog button')].some(b => b.textContent === "
                 "'Sign in with OpenRouter')")
    review_screenshots(web, "add-openrouter")
    web.eval("[...document.querySelectorAll('#dialog button')].find(b => b.textContent === "
             "'Sign in with OpenRouter').click()")
    web.wait_for("[...document.querySelectorAll('#dialog .model-conn')]"
                 ".some(c => c.textContent.includes('OpenRouter') && c.textContent.includes('Ready'))", timeout=15)
    assert auth.Store().api_keys()["OPENROUTER_API_KEY"] == KEY
    assert session.load_settings()["api_base"] == "https://openrouter.ai/api/v1"
