"""Discover Hyperdrive's actual port, model and context without a real model API."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from freehand import cli, local_services, session


@pytest.fixture
def hyperdrive(tmp_path, monkeypatch):
    data = {"model": "qwen4", "context": 32768, "ready": True, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data["requests"].append(self.path)
            if self.path == "/health":
                body = {"status": "ok" if data["ready"] else "loading"}
            elif self.path == "/v1/models":
                body = {"data": [{"id": data["model"]}]}
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = tmp_path / "machine"
    monkeypatch.setenv("HOME", str(home))
    state = home / ".local/share/qwen4-hyperdrive"
    state.mkdir(parents=True)
    port = server.server_port
    (state / "settings.json").write_text(json.dumps({"port": port, "context": data["context"]}))
    active = state / "active.json"
    active.write_text(json.dumps({"port": port, "context": data["context"]}))
    data.update(port=port, active=active, endpoint=f"http://127.0.0.1:{port}/v1")
    try:
        yield data
    finally:
        server.shutdown()
        server.server_close()


def test_default_freehand_models_discovers_hyperdrive(hyperdrive, capsys):
    assert cli.main(["models"]) == 0
    assert "qwen4" in capsys.readouterr().out
    cfg = session.read_settings()
    assert cfg["active_connection"] == local_services.HYPERDRIVE
    assert cfg["provider"] == "openai-chat"
    assert cfg["api_base"] == hyperdrive["endpoint"]
    assert cfg["model"] == "qwen4"
    assert cfg["auth"] == "none"
    assert cfg["context_window"] == 32768
    assert cfg["connections"][local_services.HYPERDRIVE]["models"] == ["qwen4"]
    hyperdrive["active"].write_text(json.dumps({"port": hyperdrive["port"], "context": 8192}))
    local_services.refresh_local_services()
    assert session.read_settings()["context_window"] == 8192
    assert session.read_settings()["max_output_tokens"] == 2048
    assert "/v1/models" in hyperdrive["requests"]


def test_explicit_login_preserves_other_connection_and_selects_actual_model(hyperdrive, capsys):
    session.write_settings({"provider": "openai-chat", "api_base": "http://localhost:11434/v1",
                            "model": "other-local", "auth": "none", "theme": "light"})
    hyperdrive["model"] = "another-model"
    local_services.refresh_local_services()
    assert session.read_settings()["model"] == "other-local"
    assert cli.main(["login", "hyperdrive"]) == 0
    settings = session.read_settings()
    assert settings["model"] == "another-model"
    assert settings["theme"] == "light"
    assert settings["connections"]["current"]["config"]["model"] == "other-local"
    assert "another-model" in capsys.readouterr().out


def test_loading_service_does_not_register_a_stale_endpoint(hyperdrive):
    hyperdrive["ready"] = False
    session.write_settings({"theme": "light"})
    local_services.refresh_local_services()
    assert session.read_settings() == {"theme": "light"}
    assert cli.main(["login", "hyperdrive"]) == 1
