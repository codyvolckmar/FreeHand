"""Discover a running local model service from its own deployment state."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
from typing import Any

from freehand import connections, session
from freehand.runtime import providers


HYPERDRIVE = "qwen4-hyperdrive"


class ServiceUnavailable(ValueError):
    pass


def live_json(port: int, path: str) -> dict[str, Any]:
    # The deployment state supplies a loopback port, never an arbitrary host.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", path, headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ServiceUnavailable(f"Hyperdrive {path} returned HTTP {response.status}.")
        raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ServiceUnavailable("Hyperdrive returned an oversized discovery response.")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ServiceUnavailable("Hyperdrive returned invalid discovery data.")
        return data
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if isinstance(exc, ServiceUnavailable):
            raise
        raise ServiceUnavailable("Hyperdrive is not responding on its configured local port.") from exc
    finally:
        conn.close()


def hyperdrive() -> tuple[str, int, list[str]]:
    root = Path.home() / ".local" / "share" / HYPERDRIVE
    try:
        active = json.loads((root / "active.json").read_text())
        settings = json.loads((root / "settings.json").read_text())
        port, context = active["port"], active["context"]
        if (type(port) is not int or not 1024 <= port <= 65535 or port != settings["port"] or
                type(context) is not int or context <= 0):
            raise ValueError("invalid port or context")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ServiceUnavailable("Hyperdrive has not reported an active inference service yet.") from exc
    if live_json(port, "/health").get("status") != "ok":
        raise ServiceUnavailable("Hyperdrive is still loading its inference model.")
    rows = live_json(port, "/v1/models").get("data")
    if not isinstance(rows, list):
        raise ServiceUnavailable("Hyperdrive did not return an OpenAI-compatible model list.")
    models = connections.clean_models([row["id"] for row in rows
                                       if isinstance(row, dict) and isinstance(row.get("id"), str)])
    if not models:
        raise ServiceUnavailable("Hyperdrive is running but has not advertised a model yet.")
    return f"http://127.0.0.1:{port}/v1", context, models


def register_hyperdrive(*, make_default: bool = False) -> dict[str, Any]:
    """Refresh the saved local connection, retaining other connections and their credentials."""
    endpoint, context, models = hyperdrive()
    with session._settings_lock():
        original = session.read_settings()
        current = session.with_default_connection(original)
        # On an unconfigured CLI the implicit Ollama connection has no model.
        activate = (make_default or current.get("active_connection") == HYPERDRIVE or
                    (session.uses_ollama(current) and not current.get("model")))
        settings = connections.materialize(original)
        profile = settings["connections"].get(HYPERDRIVE, {})
        config = profile.get("config", {})
        model = config.get("model")
        if model not in models:
            model = "qwen4" if "qwen4" in models else models[0]
        output = min(8192, context // 4)
        config.update(provider=providers.CHAT, api_base=endpoint, model=model, auth="none",
                      context_window=context, max_output_tokens=output)
        config.pop("gateway", None)
        options = config.get("model_options")
        if not isinstance(options, dict):
            options = {}
        for name in models:
            previous = options.get(name)
            options[name] = {**(previous if isinstance(previous, dict) else {}),
                             "context_window": context, "max_output_tokens": output}
        config["model_options"] = options
        settings["connections"][HYPERDRIVE] = {
            **profile, "name": "Qwen4 Hyperdrive", "config": config, "models": models,
        }
        if activate:
            connections.activate(settings, HYPERDRIVE)
        if settings != original:
            session.write_settings(settings)
    return {"api_base": endpoint, "model": model, "context_window": context, "models": models,
            "active": activate}


def refresh_local_services() -> None:
    # Model discovery is opportunistic; a stopped service must not disrupt unrelated sessions.
    try:
        register_hyperdrive()
    except (ServiceUnavailable, session.SettingsError, connections.WorkbenchError, OSError):
        pass
