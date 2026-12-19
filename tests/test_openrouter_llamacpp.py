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


class Terminal:
    """A person at a terminal typing *lines*, one per question; keys go to getpass like a real one."""
    def __init__(self, monkeypatch, lines, secret=""):
        self.lines = list(lines)
        monkeypatch.setattr("sys.stdin", self)
        monkeypatch.setattr("getpass.getpass", lambda prompt="": secret)

    def isatty(self):
        return True

    def readline(self):
        return self.lines.pop(0) + "\n" if self.lines else ""


def test_cli_login_llamacpp_saves_address_key_and_served_model(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli, "llamacpp_models", lambda base, key: seen.append((base, key)) or (["qwen3-coder"], ""))
    Terminal(monkeypatch, ["https://gpu.lan:8443/v1", ""], secret="llama-secret")
    assert cli.main(["login", "llamacpp"]) == 0
    assert seen == [("https://gpu.lan:8443/v1", "llama-secret")] and "llama-secret" not in capsys.readouterr().out
    assert auth.Store().api_keys()["LLAMACPP_API_KEY"] == "llama-secret"
    s = session.load_settings()
    assert (s["provider"], s["api_base"], s["model"], s["api_key_env"]) == (
        providers.CHAT, "https://gpu.lan:8443/v1", "qwen3-coder", "LLAMACPP_API_KEY")


def test_cli_login_llamacpp_without_a_key_needs_none(monkeypatch, capsys):
    monkeypatch.setattr(cli, "llamacpp_models", lambda base, key: ([], "down"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))               # no key piped in
    assert cli.main(["login", "llamacpp", "--api-base", "http://localhost:8080/v1", "--model", "m"]) == 0
    s = session.load_settings()
    assert (s["api_base"], s["model"], s["auth"]) == ("http://localhost:8080/v1", "m", "none")
    assert "LLAMACPP_API_KEY" not in auth.Store().api_keys()


def test_cli_login_llamacpp_refuses_plain_http_to_another_machine(capsys):
    assert cli.main(["login", "llamacpp", "--api-base", "http://192.168.1.5:8080/v1"]) == 1
    assert "HTTPS" in capsys.readouterr().err and "provider" not in session.load_settings()


def test_bare_login_at_a_terminal_asks_which_way(monkeypatch, capsys):
    monkeypatch.setattr(auth, "login", lambda *a, **kw: pytest.fail("ChatGPT was not picked"))
    monkeypatch.setattr(openrouter, "sign_in", lambda **kw: KEY)
    Terminal(monkeypatch, ["2"])
    assert cli.main(["login"]) == 0
    out = capsys.readouterr().out
    assert "llama.cpp server" in out and "Signed in with OpenRouter" in out
    Terminal(monkeypatch, [""])
    assert cli.main(["login"]) == 1                               # nothing picked: nothing changes


def test_bare_login_from_a_script_still_signs_in_with_chatgpt(monkeypatch):
    called = []
    monkeypatch.setattr(auth, "login", lambda *a, **kw: called.append(1) or (_ for _ in ()).throw(
        auth.AuthError("stop")))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["login"]) == 1 and called == [1]


@pytest.mark.parametrize("pick, way", [(1, "openrouter"), (2, "llamacpp")])
def test_tui_first_start_offers_openrouter_and_llamacpp(pick, way):
    from types import SimpleNamespace as NS
    from freehand import ui
    went = []
    fake = NS(agent=NS(cfg={"provider": providers.CHAT, "api_base": "http://x"}), adopt_credentials=lambda: True,
              say=lambda *a: None, select=lambda title, rows, **kw: pick,
              login_openrouter=lambda: went.append("openrouter"), login_llamacpp=lambda: went.append("llamacpp"))
    assert ui.Interactive.login(fake) and went == [way]


def test_llamacpp_models_says_when_the_key_is_refused(monkeypatch):
    def refuse(url, token=None, timeout=60):
        raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
    monkeypatch.setattr(auth, "get_json", refuse)
    models, problem = cli.llamacpp_models("http://localhost:8080/v1", "wrong")
    assert models == [] and "refused that key" in problem
    monkeypatch.setattr(auth, "get_json", lambda url, token=None, timeout=60: {"data": [{"id": "m"}]})
    assert cli.llamacpp_models("http://localhost:8080/v1", "") == (["m"], "")
