"""Scoped, model-independent llama.cpp acceleration of local Ollama chat sessions."""
from __future__ import annotations

import contextlib
import hashlib
import http.client
import json
import math
import re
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
from freehand.runtime import auth

try:
    import fcntl
except ImportError:
    fcntl = None


class Unavailable(ValueError):
    """The fast backend could not be started before inference began."""


class AccelerationConflict(Unavailable):
    """An existing copy cannot safely be used or duplicated."""


def server_binary() -> str | None:
    configured = os.environ.get("FREEHAND_LLAMA_SERVER")
    if configured:
        return shutil.which(os.path.expanduser(configured))
    cached = Path.home() / ".cache/llama.cpp-a100/build/bin/llama-server"
    return shutil.which("llama-server") or shutil.which(str(cached))


def local_json(port: int, path: str, body: dict | None = None, *, expected: type = dict,
               timeout: float = 3) -> Any:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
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
    info = dict(shown.get("model_info") or {})
    if "vision" in (shown.get("capabilities") or []):
        info["freehand.requires_vision"] = True
    projector_type = (shown.get("projector_info") or {}).get("clip.projector_type")
    if isinstance(projector_type, str):
        info["clip.projector_type"] = projector_type
    return files, info


def discovery() -> dict:
    result = subprocess.run(["docker", "gpu", "discover"], capture_output=True, text=True, timeout=10, check=True)
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or not data.get("available"):
        raise Unavailable("the GPU broker is unavailable")
    return data


def broker_status() -> dict:
    result = subprocess.run(["docker", "gpu", "status"], capture_output=True, text=True, timeout=10, check=True)
    status = json.loads(result.stdout)
    if not isinstance(status, dict) or not status.get("ok"):
        raise Unavailable("the GPU broker did not report its runtime state")
    return status


def argument(args: list[str], *names: str) -> str | None:
    for index, arg in enumerate(args):
        key, sep, value = arg.partition("=")
        if key in names:
            return value if sep else (args[index + 1] if index + 1 < len(args) else None)
    return None


def process_args(pid: int) -> list[str]:
    proc = Path("/proc") / str(pid)
    try:
        if not (proc / "exe").resolve(strict=True).name.startswith("llama-server"):
            return []
        return [part.decode(errors="replace") for part in (proc / "cmdline").read_bytes().split(b"\0") if part]
    except OSError:
        return []


def existing_server(status: dict, weights: Path, projector: Path | None = None) -> tuple[int, dict] | None:
    """Reuse a matching loopback server only when the broker verifies its resident CUDA process."""
    foreign = status.get("foreign_gpu_processes") or {}
    pids = {int(key.split("@", 1)[0]) for key in foreign if key.split("@", 1)[0].isdigit()}
    for pid in sorted(pids):
        args = process_args(pid)
        model_path = argument(args, "-m", "--model")
        if not model_path or Path(model_path).resolve() != weights.resolve():
            continue
        resident_projector = argument(args, "--mmproj")
        if projector is not None and (not resident_projector or Path(resident_projector).resolve() != projector):
            raise AccelerationConflict("The selected GGUF already has a server using a different vision projector.")
        identities = {key for key in foreign if key.startswith(f"{pid}@")}
        scope = {key.split("@", 1)[1] for key in identities}
        leased = any(lease.get("state") == "active" and identities <= set(lease.get("cuda_processes") or [])
                     and scope == set(lease.get("gpu_uuids") or []) for lease in status.get("leases") or [])
        if not leased or scope.intersection(status.get("unregistered_gpu_quarantine") or []):
            raise AccelerationConflict(f"The selected GGUF is already resident in llama-server PID {pid}, "
                                       "which has no usable GPU lease. Stop or re-lease that server before retrying.")
        requested = os.environ.get("FREEHAND_LLAMA_GPU_UUIDS")
        if requested and {gpu.strip() for gpu in requested.split(",")} != scope:
            raise AccelerationConflict("The selected model is already served on a different GPU scope.")
        host = argument(args, "--host") or "127.0.0.1"
        port = int(argument(args, "--port") or 8080)
        if host not in ("127.0.0.1", "localhost") or not 1 <= port <= 65535:
            raise AccelerationConflict("The selected GGUF is already served at a different address.")
        try:
            props = local_json(port, "/props")
            slots = local_json(port, "/slots", expected=list)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise AccelerationConflict(
                f"The selected GGUF already has a server on port {port} that is not ready.") from exc
        modes = (argument(args, "--spec-type") or "").split(",")
        if (Path(str(props.get("model_path") or "")).resolve() != weights.resolve()
                or "ngram-mod" not in modes or not isinstance(props.get("model_alias"), str)
                or not props.get("model_alias") or not slots
                or not all(slot.get("speculative") is True for slot in slots)):
            raise AccelerationConflict("The selected GGUF already has a server without verified speculative decoding.")
        return port, props
    return None


def managed_copies(status: dict, model: str) -> list[dict]:
    from freehand.contextwindow import tagged
    return [lane for lane in (status.get("parallel_pool") or {}).get("lanes", [])
            if lane.get("model") and tagged(lane["model"]) == tagged(model)]


def retire_idle_managed_copy(agent: Any, status: dict, model: str) -> None:
    """Transfer a selected idle Ollama model through its brokered unload API before loading the fast copy."""
    copies = managed_copies(status, model)
    if not copies:
        return
    if any(lane.get("in_flight") for lane in copies):
        raise Unavailable("Ollama is currently serving the selected model")
    report(agent, "Transferring the idle managed Ollama model to the accelerated backend.")
    agent._check_cancel()
    # Ollama's public broker retires its runner through the guarded lifecycle. An explicit unload does not
    # remove the model or change its cache policy; a later regular inference request can reload it.
    local_json(11434, "/api/generate", {"model": model, "keep_alive": 0, "stream": False}, timeout=30)
    deadline = time.monotonic() + 30
    while managed_copies(broker_status(), model):
        if time.monotonic() >= deadline:
            raise Unavailable("Ollama did not retire the idle model copy")
        agent._sleep(0.5)


def report(agent: Any, message: str, *, warning: bool = False) -> None:
    agent.log(message)
    observer = getattr(agent, "observe", None)
    if observer is not None:
        observer("local_inference", message=message, warning=warning)


@contextlib.contextmanager
def model_lock(agent: Any, weights: Path) -> Iterator[None]:
    """Serialize local turns for the same weights across Freehand processes."""
    root = auth.home() / "local-inference"
    root.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(os.fsencode(weights.resolve())).hexdigest()
    with (root / f"{key}.lock").open("a") as lock:
        waiting = False
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not waiting:
                    report(agent, "Waiting for another Freehand turn using the same local model.")
                    waiting = True
                agent._sleep(0.25)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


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


def fit_binary(binary: str) -> str | None:
    configured = os.environ.get("FREEHAND_LLAMA_FIT_PARAMS")
    if configured:
        return shutil.which(os.path.expanduser(configured))
    return shutil.which(str(Path(binary).with_name("llama-fit-params"))) or shutil.which("llama-fit-params")


def shared_plan(discovered: dict, status: dict, model: str, weights: Path,
                info: dict, context: int) -> tuple[list[str], int] | None:
    """Select a positive single-GPU budget using outstanding promises. The broker makes admission final."""
    if (discovered.get("inference_hold") or {}).get("active") or (discovered.get("gpu_health") or {}).get(
            "admission_blocked"):
        raise Unavailable("the GPU broker is withholding CUDA admission")
    sharing = (discovered.get("lease_policy") or {}).get("sharing") or {}
    if not sharing.get("single_gpu"):
        return None
    copies = managed_copies(status, model)
    if any(lane.get("in_flight") for lane in copies):
        raise Unavailable("Ollama is currently serving the selected model")
    requested = {gpu.strip() for gpu in os.environ.get("FREEHAND_LLAMA_GPU_UUIDS", "").split(",") if gpu.strip()}
    if len(requested) > 1:
        return None
    reserve = int((discovered.get("parallel_pool") or {}).get("vram_reserve_mib") or 8192)
    quarantine = set(discovered.get("unregistered_gpu_quarantine") or [])
    leases = discovered.get("active_leases") or []
    model_mib = math.ceil(weights.stat().st_size / 1048576)
    arch = info.get("general.architecture", "")
    dimensions = [info.get(f"{arch}.{key}") for key in ("block_count", "attention.head_count_kv",
                                                        "attention.key_length", "attention.value_length")]
    # The metadata gives an upper estimate for hybrid attention models. An actual fit probe inside a lease
    # decides how much context fits; the budget may be larger than the observed allocation.
    layers, heads, dim_k, dim_v = dimensions
    kv = (math.ceil(layers * heads * (dim_k + dim_v) * context * 1.0625 / 1048576)
          if all(type(value) is int and value > 0 for value in dimensions) else 0)
    estimate = model_mib + kv + 8192
    candidates = []
    for gpu in discovered.get("gpus") or []:
        uuid = gpu.get("uuid")
        if (uuid not in (discovered.get("selected_gpu_ids") or []) or uuid in quarantine
                or requested and uuid not in requested):
            continue
        peers = [lease for lease in leases if not lease.get("gpu_uuids") or uuid in lease["gpu_uuids"]]
        if not peers or any(len(lease.get("gpu_uuids") or []) != 1 or lease.get("exclusive")
                            or lease.get("state") == "revoking" or not lease.get("requested_mib") for lease in peers):
            continue
        promised = sum(max(int(lease.get("committed_mib") or 0), int(lease.get("requested_mib") or 0))
                       for lease in peers)
        budget = min(int(gpu["total_mib"]) - reserve - promised, estimate)
        if budget >= model_mib + 4096:
            candidates.append((budget, uuid))
    if candidates:
        budget, uuid = max(candidates)
        return [uuid], budget
    return None


def fit_memory(fit: str, args: list[str], context: int) -> tuple[int, int, int]:
    """Measure the weight, KV and graph allocation on the already-reserved CUDA device."""
    probe = [fit, "--fit-print", "on", "-c", str(context)]
    for flag in ("-m", "--device", "-ngl", "--split-mode", "-fa", "-np", "-b", "-ub", "-ctk", "-ctv",
                 "--lazy-mode"):
        value = argument(args, flag)
        if value is not None:
            probe.extend([flag, value])
    result = subprocess.run(probe, capture_output=True, text=True, timeout=35, check=True)
    rows = re.findall(r"^CUDA0\s+(\d+)\s+(\d+)\s+(\d+)\s*$", result.stdout, re.M)
    if len(rows) != 1:
        raise Unavailable("llama-fit-params did not report the reserved CUDA device's memory breakdown")
    return tuple(map(int, rows[0]))


def shared_worker(budget: int, native_context: int, fit: str, args: list[str]) -> None:
    """Run *inside* the foreground broker lease. Pin a measured fixed context before any weights are loaded."""
    margin = 4096  # CUDA runtime, speculative output, graph variability and rounding beyond the fit report.
    context = int(argument(args, "-c") or 0) or native_context
    minimum = min(context, 4096)
    for _ in range(5):
        weights, kv, compute = fit_memory(fit, args, context)
        projected = weights + kv + compute + margin
        if projected <= budget:
            args[args.index("-c") + 1] = str(context)
            args[args.index("--fit") + 1] = "off"
            print(f"Shared GPU fit: {projected} MiB including margin / {budget} MiB reserved, {context} context",
                  flush=True)
            os.execv(args[0], args)
        remaining = budget - margin - weights - compute
        if not kv or remaining <= 0 or context == minimum:
            break
        adjusted = min(context - 256, context * remaining // kv)
        context = max(minimum, adjusted // 256 * 256)
    raise Unavailable("The model's measured GPU allocation exceeds the shared VRAM reservation")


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
                scope: list[str], projector_type: str = "") -> list[str]:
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
        if projector_type.startswith(("qwen2vl", "qwen2.5vl", "qwen25vl", "qwen3vl")):
            if "--image-min-tokens" in help_text:
                args.extend(["--image-min-tokens", "1024"])
    return args


def verify_vision(props: dict, info: dict) -> None:
    if info.get("freehand.requires_vision") and (props.get("modalities") or {}).get("vision") is not True:
        raise Unavailable("llama-server did not initialize the model's vision capability")


def effective_config(cfg: dict, url: str, props: dict, model_alias: str | None = None) -> dict:
    """Use the running template's supported effort and context while preserving the saved model selection."""
    actual = props.get("default_generation_settings", {}).get("n_ctx")
    if type(actual) is not int or actual <= 0:
        raise Unavailable("llama-server did not report its context window")
    output = min(int(cfg.get("max_output_tokens") or 32768), max(1, actual // 4))
    effective = {**cfg, "api_base": url + "/v1", "context_window": actual, "max_output_tokens": output}
    from freehand.modelmetadata import LEVELS
    caps = props.get("chat_template_caps") or {}
    levels = [level for level in caps.get("reasoning_effort_levels", []) if level in LEVELS]
    rejected = caps.get("reasoning_effort_rejected", [])
    extra = dict(cfg.get("request_extra") or {})
    effort = extra.get("reasoning_effort", cfg.get("reasoning_effort"))
    if effort and effort not in ("none", "off"):
        if levels:
            fitted = session.fit_effort(effort, levels)
        elif effort in rejected:
            fitted = None
        else:
            fitted = effort
        effective["reasoning_effort"] = fitted
        if "reasoning_effort" in extra:
            if fitted is None:
                extra.pop("reasoning_effort")
            else:
                extra["reasoning_effort"] = fitted
    if model_alias and model_alias != cfg["model"]:
        extra["model"] = model_alias
    if extra or "request_extra" in cfg:
        effective["request_extra"] = extra
    return effective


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
    if (not session.uses_ollama(cfg) or not cfg.get("model") or cfg.get("auth") != "none" or fcntl is None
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
    locks = contextlib.ExitStack()
    try:
        try:
            model = str(cfg["model"])
            help_text = server_help(binary)
            files, info = model_files(model)
            locks.enter_context(model_lock(agent, files[0]))
            discovered = discovery()
            status = broker_status()
            resident = existing_server(status, files[0], files[1].resolve() if len(files) == 2 else None)
            if resident is not None:
                port, props = resident
                try:
                    verify_vision(props, info)
                except Unavailable as exc:
                    raise AccelerationConflict(str(exc)) from exc
                effective = effective_config(cfg, f"http://127.0.0.1:{port}", props, props["model_alias"])
                report(agent, f"Reusing broker-leased llama.cpp on port {port} for {model}.")
            if effective is None:
                trained = info.get(f"{info.get('general.architecture', '')}.context_length")
                trained = trained if type(trained) is int and trained > 0 else 0
                requested = cfg.get("context_window")
                requested = requested if type(requested) is int and requested > 0 else 0
                if requested and trained:
                    requested = min(requested, trained)
                fit = fit_binary(binary)
                plan = shared_plan(discovered, status, model, files[0], info,
                                   requested or trained or 8192) if fit else None
                if plan:
                    scope, budget = plan
                else:
                    scope, budget = gpu_scope(discovered, files, info, requested or trained or 8192), 0
                if managed_copies(status, model):
                    retire_idle_managed_copy(agent, status, model)
                    # Discovery is refreshed after the broker retires the selected model. Other lease holders
                    # may have changed while that transition was pending.
                    discovered, status = discovery(), broker_status()
                    plan = shared_plan(discovered, status, model, files[0], info,
                                       requested or trained or 8192) if fit else None
                    if plan:
                        scope, budget = plan
                    else:
                        scope, budget = gpu_scope(discovered, files, info, requested or trained or 8192), 0
                # A request for the full native window can use llama.cpp's automatic memory fit.
                context = 0 if requested == trained else requested
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                owner = f"freehand-local-{os.getpid()}-{port}"
                url = f"http://127.0.0.1:{port}"
                ready = shlex.join([sys.executable, "-c", "import urllib.request; "
                                    f"urllib.request.urlopen('{url}/health', timeout=2).close()"])
                command = ["docker", "gpu", "run", "--owner", owner, "--justification",
                           f"Freehand local inference ({model})", "--expected-duration", "1800",
                           "--ready-timeout", "180", "--ready-command", ready]
                command.extend(["--vram-mib", str(budget)] if budget else ["--exclusive"])
                for gpu in scope:
                    command.extend(["--gpu", gpu])
                args = launch_args(binary, help_text, files, model, context, port, scope,
                                   info.get("clip.projector_type", ""))
                if budget:
                    # Keep a multimodal projector on the CPU in shared mode, outside the GPU graph's measured budget.
                    if len(files) == 2:
                        if "--no-mmproj-offload" not in help_text:
                            raise Unavailable("Shared multimodal loading requires CPU projector support")
                        args.append("--no-mmproj-offload")
                    args = [sys.executable, "-m", "freehand.local_inference", "--shared-worker", str(budget),
                            str(trained or requested or 8192), fit, "--", *args]
                command.extend(["--", *args])
                allocation = f" ({budget:,} MiB shared GPU reservation)" if budget else ""
                report(agent, f"Starting accelerated local inference for {model}{allocation}.")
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
                        verify_vision(props, info)
                        actual = props.get("default_generation_settings", {}).get("n_ctx")
                        if props.get("model_alias") != model or type(actual) is not int or actual <= 0:
                            raise Unavailable("llama-server did not report the selected model and context")
                        slots = local_json(port, "/slots", expected=list)
                        if not slots or not all(slot.get("speculative") is True for slot in slots):
                            raise Unavailable("the model did not initialize speculative decoding")
                        leases = discovery().get("active_leases") or []
                        if any(lease.get("owner") == owner and lease.get("state") == "active"
                               and set(lease.get("gpu_uuids") or []) == set(scope) for lease in leases):
                            if managed_copies(broker_status(), model):
                                raise Unavailable("Ollama still has a managed copy of the selected model resident")
                            effective = effective_config(cfg, url, props)
                            break
                    agent._sleep(1)
                if effective is None:
                    raise Unavailable("llama-server did not become ready")
        except AccelerationConflict:
            raise
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError,
                subprocess.SubprocessError) as exc:
            if process is not None:
                close(process)
                process = None
            report(agent, f"Accelerated local inference unavailable ({exc}); using Ollama.", warning=True)
        if effective is not None:
            report(agent, f"Using llama.cpp ngram-mod with {effective['context_window']:,} context tokens.")
            if effective.get("reasoning_effort") != cfg.get("reasoning_effort"):
                agent.log(f"Template reasoning effort: {cfg.get('reasoning_effort')} → "
                          f"{effective.get('reasoning_effort') or 'default'}.")
            agent.cfg = effective
            agent.accelerated_endpoint = {"api_base": effective["api_base"], "source": cfg["api_base"],
                                          "model": model, "alias": props["model_alias"],
                                          "weights": str(files[0].resolve())}
        yield
    finally:
        agent.cfg = cfg
        agent.accelerated_endpoint = None
        try:
            if process is not None:
                close(process)
        finally:
            locks.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--shared-worker"]:
        try:
            shared_worker(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[6:])
        except (Unavailable, OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"Shared GPU preflight: {exc}", file=sys.stderr)
            sys.exit(1)
    sys.exit(supervise(sys.argv[1:]))
