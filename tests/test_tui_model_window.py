"""Choosing a model in the terminal fills its context window from the provider's model list."""
from __future__ import annotations

import json
from pathlib import Path

from fake_providers import FakeChat
from freehand import connections, session
from freehand.runtime import providers
from repl_driver import Driver, wait_until


def choose(remote: FakeChat, model: str) -> None:
    session.set_default_provider(providers.CHAT, {
        "api_base": remote.url + "/v1", "auth": "none", "api_key_env": None, "model": model,
    })


def session_config(directory: Path) -> dict:
    return json.loads((directory / "config.json").read_text(encoding="utf-8"))


def test_the_model_picker_caches_provider_context_windows(tmp_path):
    remote = FakeChat([{"content": "ok"}])
    remote.models = [{"id": "router/model-a", "name": "A", "context_length": 131072},
                     {"id": "router/model-b", "name": "B", "context_length": 262144}]
    choose(remote, "router/model-a")
    directory = session.create(tmp_path, interactive=True)
    assert session_config(directory)["context_window"] is None
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/model\r")
        wait_until(lambda: driver.app.asking == "Model", what="the model picker")
        driver.send("\x1b[B\r")
        wait_until(lambda: driver.app.agent.cfg.get("model") == "router/model-b", what="chosen model")
        driver.wait_idle()
        assert driver.app.agent.cfg["context_window"] == 262144
        stored = session_config(directory)
        assert stored["model"] == "router/model-b" and stored["context_window"] == 262144
        assert driver.app.context_window() == 262144
        assert session.context_window("router/model-a") == 131072
        assert session.context_window("router/model-b") == 262144
    finally:
        driver.quit()
        remote.close()


def test_a_model_chosen_from_a_saved_list_learns_its_context_window(tmp_path):
    remote = FakeChat([{"content": "ok"}])
    remote.models = [{"id": "saved-a", "context_length": 111111},
                     {"id": "saved-b", "context_length": 222222}]
    cid = connections.mutate({"operation": "save", "name": "Saved", "default": True, "config": {
        "provider": providers.CHAT, "api_base": remote.url + "/v1", "auth": "none", "model": "saved-a",
    }})["id"]
    connections.mutate({"operation": "models", "id": cid, "models": ["saved-a", "saved-b"]})
    directory = session.create(tmp_path, interactive=True)
    assert session_config(directory)["context_window"] is None
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/model saved-b\r")
        wait_until(lambda: driver.app.agent.cfg.get("model") == "saved-b", what="chosen model")
        driver.wait_idle()
        assert driver.app.agent.cfg["context_window"] == 222222
        assert session_config(directory)["context_window"] == 222222
        assert session.context_window("saved-b") == 222222
    finally:
        driver.quit()
        remote.close()


def test_the_current_model_chosen_again_fills_a_missing_window(tmp_path):
    remote = FakeChat([{"content": "ok"}])
    remote.models = [{"id": "router/model-a", "context_length": 131072}]
    choose(remote, "router/model-a")
    directory = session.create(tmp_path, interactive=True)
    assert session_config(directory)["context_window"] is None
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/model router/model-a\r")
        wait_until(lambda: "Model: router/model-a" in driver.out, what="the model command")
        driver.wait_idle()
        assert driver.app.agent.cfg["context_window"] == 131072
        assert session_config(directory)["context_window"] == 131072
    finally:
        driver.quit()
        remote.close()
