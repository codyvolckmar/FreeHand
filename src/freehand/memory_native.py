"""Local Neural Commits operations using the adapter bundled by freehand-local."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from urllib.parse import urlsplit

from freehand import session
from freehand.memory import MAX_INPUT, MemoryError, PROTOCOL
from freehand.runtime import auth


def adapter():
    try:
        from neural_commits_bridge import protocol
        from neural_commits_bridge.store import Store
    except ImportError as error:
        raise MemoryError("Install the freehand-local npm package to use built-in memory.") from error
    return Store, protocol


def state_root() -> Path:
    home = auth.home()
    native = home / "neural-commits"
    if not os.environ.get("FREEHAND_HOME") and not native.exists() and not native.is_symlink():
        legacy = Path.home() / ".local/state/neural-commits-bridge"
        if (legacy / "config.json").is_file():
            return legacy
    return native


def require_private(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        raise MemoryError("Memory state must be a private directory.")
    mode = path.stat()
    if mode.st_uid != os.getuid() or mode.st_mode & 0o077:
        raise MemoryError("Memory state must be accessible only to its owner.")


def local_model(config, protocol):
    url = urlsplit(config.get("api_base") or "")
    if (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
            and url.path.rstrip("/") in ("", "/v1") and url.port and url.username is None
            and url.password is None and not url.query and not url.fragment):
        host = "[::1]" if url.hostname == "::1" else "127.0.0.1"
        return f"http://{host}:{url.port}", config.get("model")
    return "http://127.0.0.1:11434", None


def active_config(config):
    if config is not None:
        return config
    directory = session.active_session_dir()
    if directory is not None:
        return json.loads((directory / "config.json").read_text(encoding="utf-8"))
    return session.with_default_connection(session.read_settings())


def claim_reader(store, protocol, config):
    """Route scoped readback to the resident, digest-bound model during an accelerated turn."""
    raw = os.environ.get("FREEHAND_ACCELERATED_ENDPOINT")
    if not raw:
        return store.backend.read
    from freehand import local_inference
    from freehand.contextwindow import tagged

    endpoint = json.loads(raw)
    backend = store.backend
    config = active_config(config)
    source, model = local_model(config, protocol)
    if not model or tagged(model) != backend.model or source != backend.origin:
        return backend.read
    if tagged(endpoint["model"]) != backend.model or endpoint["source"] != config.get("api_base"):
        raise MemoryError("The active accelerated model differs from the memory catalog's binding.")
    origin = protocol.loopback_origin(endpoint["api_base"].removesuffix("/v1"))

    def inspect_binding():
        digest = backend.model_digest()
        files, _ = local_inference.model_files(backend.model)
        properties = protocol.request_json(origin, "/props", timeout=8)
        protocol.require(properties.get("model_alias") == endpoint["alias"]
                         and Path(properties.get("model_path", "")).resolve() == files[0].resolve()
                         and str(files[0].resolve()) == endpoint["weights"],
                         "the accelerated model no longer matches the memory binding", 409)
        return digest

    def read(record, fields):
        protocol.fields_of(fields)
        observed = inspect_binding()
        expected = {field: record[field] for field in fields}
        schema = {"type": "object", "properties": {
            field: {"type": "string", "enum": [value]} for field, value in expected.items()
        }, "required": list(fields), "additionalProperties": False}
        budget = max(64, len(json.dumps(expected, ensure_ascii=False).encode("utf-8")) + 32)
        response = protocol.request_json(origin, "/completion", {
            "prompt": "Return a JSON object containing only the requested claim fields.",
            "json_schema": schema, "temperature": 0, "n_predict": budget, "stream": False,
            "response_fields": ["content", "stop_type", "truncated"],
        })
        protocol.require(response.get("stop_type") == "eos" and not response.get("truncated"),
                         "llama.cpp did not finish the pinned request", 502)
        try:
            output = json.loads(response["content"])
        except (KeyError, TypeError, ValueError) as error:
            raise protocol.BridgeError(502, "llama.cpp returned invalid structured output") from error
        protocol.require(output == expected, "llama.cpp output failed the scoped claim check", 502)
        protocol.require(inspect_binding() == observed, "the model digest changed during inference", 409)
        return output

    return read

def select_model(origin, preferred, protocol):
    if preferred:
        return preferred
    for path in ("/api/ps", "/api/tags"):
        inventory = protocol.request_json(origin, path, timeout=8)
        models = inventory.get("models", []) if isinstance(inventory, dict) else []
        if len(models) == 1:
            return models[0]["model"] if "model" in models[0] else models[0]["name"]
    raise MemoryError("Choose a local Ollama model in Freehand before staging memory.")


@contextmanager
def initialization_lock(home: Path):
    import fcntl

    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    require_private(home)
    fd = os.open(home / ".memory-init", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def access(endpoint, payload=None, *, config=None):
    Store, protocol = adapter()
    payload = payload or {}
    path = state_root()
    try:
        if not path.exists() and not path.is_symlink():
            if endpoint == "/health":
                return dict(protocol=PROTOCOL, adapter="ollama-schema-v1", transport="in-process", initialized=False)
            if endpoint not in ("/init", "/v1/claims/propose"):
                raise MemoryError("There are no published memory revisions.")
            with initialization_lock(path.parent):
                if not path.exists():
                    settings = active_config(config)
                    origin, preferred = local_model(settings, protocol)
                    requested = (payload.get("model") or preferred) if endpoint == "/init" else preferred
                    model = select_model(origin, requested, protocol)
                    with tempfile.TemporaryDirectory(prefix=".memory-", dir=path.parent) as staging:
                        draft = Path(staging) / "catalog"
                        Store.init(draft, ollama=origin, model=model, port=8765)
                        draft.rename(path)
        require_private(path)
        store = Store(path)
        if endpoint in ("/health", "/init"):
            if endpoint == "/init" and payload.get("model"):
                requested = payload["model"]
                if ":" not in requested.rsplit("/", 1)[-1]:
                    requested += ":latest"
                if requested != store.backend.model:
                    raise MemoryError("This memory catalog is already bound to a different model.")
            return dict(protocol=PROTOCOL, adapter=store.backend.kind, transport="in-process",
                        initialized=True, model=store.backend.model, digest=store.binding["digest"])
        if endpoint == "/v1/claims/propose":
            protocol.require("projector" not in payload, "projector import requires a qualified artifact")
            return store.stage(payload)
        if endpoint == "/v1/claims/read":
            fields = protocol.fields_of(payload["fields"])
            ref, revision = store.resolve(payload["scope"])
            result = claim_reader(store, protocol, config)(revision, fields)
            return dict(scope=revision["scope"], revision=ref["head"], epoch=ref["epoch"], result=result)
        if endpoint == "/approve":
            return store.approve(payload["candidate"], receipt_file(payload["receipt"]),
                                 admit=claim_reader(store, protocol, config))
        if endpoint == "/rollback":
            return store.rollback(payload["scope"], payload["target"], epoch=payload["epoch"])
        raise MemoryError("Unknown native memory operation.")
    except protocol.BridgeError as error:
        raise MemoryError(str(error)) from error
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        raise MemoryError("Could not complete the local memory operation.") from error


def receipt_file(path):
    with Path(path).expanduser().open("rb") as receipt:
        raw = receipt.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise MemoryError("The receipt is too large.")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise MemoryError("The receipt must be a JSON object.")
    return result
