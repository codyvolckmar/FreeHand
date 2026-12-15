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
                    settings = config if config is not None else session.with_default_connection(session.read_settings())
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
            result = store.backend.read(revision, fields)
            return dict(scope=revision["scope"], revision=ref["head"], epoch=ref["epoch"], result=result)
        if endpoint == "/approve":
            return store.approve(payload["candidate"], receipt_file(payload["receipt"]))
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
