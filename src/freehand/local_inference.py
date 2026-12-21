"""Scoped, model-independent llama.cpp acceleration of local Ollama chat sessions."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Iterator

from freehand import session


class Unavailable(ValueError):
    """The fast backend could not be started before inference began."""


def server_binary() -> str | None:
    configured = os.environ.get("FREEHAND_LLAMA_SERVER")
    if configured:
        return shutil.which(os.path.expanduser(configured))
    cached = Path.home() / ".cache/llama.cpp-a100/build/bin/llama-server"
    return shutil.which("llama-server") or shutil.which(str(cached))


def local_json(port: int, path: str, body: dict | None = None, *, expected: type = dict) -> Any:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("POST" if body is not None else "GET", path,
                           body=json.dumps(body) if body is not None else None,
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise Unavailable(f"{path} returned HTTP {response.status}")
        data = json.loads(response.read(8 * 1024 * 1024))
        if not isinstance(data, expected):
            raise Unavailable(f"{path} returned invalid data")
        return data
    finally:
        connection.close()


def model_files(model: str) -> tuple[list[Path], dict]:
    shown = local_json(11434, "/api/show", {"model": model})
    details = shown.get("details") or {}
    if details.get("format") != "gguf" or (shown.get("capabilities") and
                                           "completion" not in shown["capabilities"]):
        raise Unavailable("the selected model is not a GGUF chat model")
    files = []
    for line in str(shown.get("modelfile") or "").splitlines():
        if line.startswith("ADAPTER "):
            raise Unavailable("the model uses an Ollama adapter")
        if line.startswith("FROM "):
            path = Path(line[5:].strip().strip('"'))
            if not path.is_absolute() or not path.is_file():
                raise Unavailable("the model's local GGUF is inaccessible")
            with path.open("rb") as source:
                if source.read(4) != b"GGUF":
                    raise Unavailable("the model's weights are not GGUF")
            files.append(path)
    if len(files) != 1 and not (len(files) == 2 and shown.get("projector_info")):
        raise Unavailable("the model's GGUF components could not be resolved")
    return files, shown.get("model_info") or {}


def discovery() -> dict:
    result = subprocess.run(["docker", "gpu", "discover"], capture_output=True, text=True, timeout=10, check=True)
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or not data.get("available"):
        raise Unavailable("the GPU broker is unavailable")
    return data


def gpu_scope(data: dict, files: list[Path], info: dict, context: int) -> list[str]:
    if (data.get("inference_hold") or {}).get("active") or (data.get("gpu_health") or {}).get("admission_blocked"):
        raise Unavailable("the GPU broker is withholding CUDA admission")
    busy = set(data.get("unregistered_gpu_quarantine") or [])
    for lease in data.get("active_leases") or []:
        busy.update(lease.get("gpu_uuids") or [])
    capacities = {gpu["uuid"]: gpu["total_mib"] for gpu in data.get("gpus") or []
                  if gpu.get("uuid") in (data.get("selected_gpu_ids") or []) and gpu["uuid"] not in busy}
    requested = os.environ.get("FREEHAND_LLAMA_GPU_UUIDS")
    if requested:
        scope = list(dict.fromkeys(value.strip() for value in requested.split(",") if value.strip()))
        if not scope or any(gpu not in capacities for gpu in scope):
            raise Unavailable("the requested GPU scope is unavailable for an exclusive lease")
        return scope
    # Pick the smallest available scope likely to fit weights and the desired context. The actual memory fit
    # runs inside the exclusive reservation; no decision uses instantaneous free VRAM as a lease.
    weights = sum(path.stat().st_size for path in files) / 1048576
    arch = info.get("general.architecture", "")
    layers = info.get(f"{arch}.block_count", 0)
    heads = info.get(f"{arch}.attention.head_count_kv", 0)
    dim_k = info.get(f"{arch}.attention.key_length", 0)
    dim_v = info.get(f"{arch}.attention.value_length", 0)
    dimensions = (layers, heads, dim_k, dim_v)
    kv = (layers * heads * (dim_k + dim_v) * context * 1.0625 / 1048576
          if all(type(value) is int and value > 0 for value in dimensions) else 0)
    scope, capacity = [], 0
    for gpu in sorted(capacities, key=capacities.get, reverse=True):
        scope.append(gpu)
        capacity += max(0, capacities[gpu] - 4096)
        if capacity >= weights + kv:
            break
    if not scope or capacity < weights:
        raise Unavailable("there is no available GPU scope for the model weights")
    return scope


def server_help(binary: str) -> str:
    # A capabilities probe must not initialize any unreserved CUDA device.
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": "", "HIP_VISIBLE_DEVICES": "-1", "ROCR_VISIBLE_DEVICES": "-1"}
    result = subprocess.run([binary, "--help"], env=env, capture_output=True, text=True, timeout=10, check=True)
    help_text = result.stdout + result.stderr
    required = ("ngram-mod", "--spec-ngram-mod-n-max", "--fit", "--jinja", "--device", "--slots")
    if not all(flag in help_text for flag in required):
        raise Unavailable("llama-server does not support the accelerated decoding profile")
    return help_text


def launch_args(binary: str, help_text: str, files: list[Path], model: str, context: int, port: int,
                scope: list[str]) -> list[str]:
    # The broker exposes the reserved UUIDs as local CUDA device ordinals.
    devices = ",".join(f"CUDA{i}" for i in range(len(scope)))
    args = [binary, "-m", str(files[0]), "--alias", model, "--device", devices,
            "-ngl", "all", "--split-mode", "layer",
            "--fit", "on", "-fa", "on", "-c", str(context), "-np", "1", "-b", "4096", "-ub", "1024",
            "-ctk", "q8_0", "-ctv", "q8_0", "--spec-type", "ngram-mod", "--spec-ngram-mod-n-max", "64",
            "--jinja", "--metrics", "--slots", "--no-context-shift", "--host", "127.0.0.1", "--port", str(port)]
    if "--lazy-mode" in help_text:
        args.extend(["--lazy-mode", "off"])
    if len(files) == 2:
        args.extend(["--mmproj", str(files[1])])
    return args


def close(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    # The supervisor observes EOF even when Freehand exits without running its finally blocks.
    if process.stdin is not None:
        process.stdin.close()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGINT)
            process.wait(timeout=20)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def supervise(command: list[str]) -> int:
    """A foreground broker invocation whose lifetime is tied to its parent's pipe."""
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    # The broker handles SIGINT itself and releases the lease after stopping its child. The supervisor waits
    # for that cleanup, even if Freehand was killed or another thread was interrupted during server startup.
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    def watch_parent() -> None:
        sys.stdin.buffer.read(1)
        if child.poll() is None:
            os.killpg(os.getpgrp(), signal.SIGINT)
            try:
                child.wait(timeout=25)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgrp(), signal.SIGKILL)

    threading.Thread(target=watch_parent, daemon=True).start()
    return child.wait()


@contextlib.contextmanager
def accelerated(agent: Any) -> Iterator[None]:
    """Use a temporary endpoint for a whole agent turn, including its tool and compaction calls."""
    cfg = agent.cfg
    if (not session.uses_ollama(cfg) or not cfg.get("model") or cfg.get("auth") != "none" or os.name != "posix"
            or os.environ.get("FREEHAND_LOCAL_INFERENCE", cfg.get("local_inference", "auto")) != "auto"
            or (cfg.get("request_extra") or {}).get("model")):
        yield
        return
    workflow_scope = getattr(agent, "workflow_scope", None)
    if workflow_scope is not None and workflow_scope(cfg["api_base"]):
        yield
        return
    binary = server_binary()
    if not binary:
        yield
        return
    process = None
    effective = None
    try:
        try:
            model = str(cfg["model"])
            help_text = server_help(binary)
            files, info = model_files(model)
            trained = info.get(f"{info.get('general.architecture', '')}.context_length")
            trained = trained if type(trained) is int and trained > 0 else 0
            requested = cfg.get("context_window")
            requested = requested if type(requested) is int and requested > 0 else 0
            if requested and trained:
                requested = min(requested, trained)
            scope = gpu_scope(discovery(), files, info, requested or trained or 8192)
            # A request for the full native window can use llama.cpp's automatic memory fit.
            context = 0 if requested == trained else requested
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            owner = f"freehand-local-{os.getpid()}-{port}"
            url = f"http://127.0.0.1:{port}"
            ready = shlex.join([sys.executable, "-c", "import urllib.request; "
                                f"urllib.request.urlopen('{url}/health', timeout=2).close()"])
            command = ["docker", "gpu", "run", "--owner", owner, "--exclusive", "--justification",
                       f"Freehand local inference ({model})", "--expected-duration", "1800",
                       "--ready-timeout", "180", "--ready-command", ready]
            for gpu in scope:
                command.extend(["--gpu", gpu])
            command.extend(["--", *launch_args(binary, help_text, files, model, context, port, scope)])
            agent.log(f"Starting accelerated local inference for {model}.")
            with (agent.log_dir / "local-inference.log").open("ab") as log:
                process = subprocess.Popen([sys.executable, "-m", "freehand.local_inference", *command],
                                           stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)
            deadline = time.monotonic() + 185
            while time.monotonic() < deadline:
                agent._check_cancel()
                if process.poll() is not None:
                    raise Unavailable("llama-server or GPU admission exited during startup")
                try:
                    healthy = local_json(port, "/health").get("status") == "ok"
                except (OSError, http.client.HTTPException, ValueError):
                    healthy = False
                if healthy:
                    props = local_json(port, "/props")
                    actual = props.get("default_generation_settings", {}).get("n_ctx")
                    if props.get("model_alias") != model or type(actual) is not int or actual <= 0:
                        raise Unavailable("llama-server did not report the selected model and context")
                    slots = local_json(port, "/slots", expected=list)
                    if not slots or not all(slot.get("speculative") is True for slot in slots):
                        raise Unavailable("the model did not initialize speculative decoding")
                    leases = discovery().get("active_leases") or []
                    if any(lease.get("owner") == owner and lease.get("state") == "active"
                           and set(lease.get("gpu_uuids") or []) == set(scope) for lease in leases):
                        output = min(int(cfg.get("max_output_tokens") or 32768), max(1, actual // 4))
                        effective = {**cfg, "api_base": url + "/v1", "context_window": actual,
                                     "max_output_tokens": output}
                        break
                agent._sleep(1)
            if effective is None:
                raise Unavailable("llama-server did not become ready")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError) as exc:
            if process is not None:
                close(process)
                process = None
            agent.log(f"Accelerated local inference unavailable ({exc}); using Ollama.")
        if effective is not None:
            agent.log(f"Using llama.cpp ngram-mod with {effective['context_window']:,} context tokens.")
            agent.cfg = effective
        yield
    finally:
        agent.cfg = cfg
        if process is not None:
            close(process)


if __name__ == "__main__":
    sys.exit(supervise(sys.argv[1:]))
