"""Exercise local acceleration without starting a GPU workload or contacting a model API."""
from contextlib import contextmanager
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from freehand import local_inference as fast, session
from freehand.runtime import agent as runtime


GPU_A = "GPU-a"
GPU_B = "GPU-b"
GPU_C = "GPU-c"


def inventory():
    return {"available": True, "selected_gpu_ids": [GPU_A, GPU_B, GPU_C],
            "gpus": [{"uuid": name, "total_mib": 81920, "free_mib": 1} for name in (GPU_A, GPU_B, GPU_C)],
            "active_leases": [{"gpu_uuids": [GPU_C]}], "unregistered_gpu_quarantine": []}


def test_model_files_resolve_ollama_ggufs_and_projectors(tmp_path, monkeypatch):
    weights, projector = tmp_path / "weights", tmp_path / "vision"
    for file in (weights, projector):
        file.write_bytes(b"GGUF")
    shown = {"details": {"format": "gguf"}, "capabilities": ["completion", "vision", "tools"],
             "modelfile": f"FROM {weights}\nFROM {projector}\n",
             "projector_info": {"clip.projector_type": "qwen3vl_merger"},
             "model_info": {"general.architecture": "some-architecture"}}
    monkeypatch.setattr(fast, "local_json", lambda port, path, body: shown)
    files, info = fast.model_files("namespace/custom-model:quant")
    assert files == [weights, projector]
    assert info == {**shown["model_info"], "freehand.requires_vision": True, "clip.projector_type": "qwen3vl_merger"}
    args = fast.launch_args("llama-server", "--image-min-tokens", files, "model", 8192, 1234,
                           [GPU_A], info["clip.projector_type"])
    assert args[args.index("--mmproj") + 1] == str(projector)
    assert args[args.index("--image-min-tokens") + 1] == "1024"
    with pytest.raises(fast.Unavailable, match="vision capability"):
        fast.verify_vision({"modalities": {"vision": False}}, info)
    fast.verify_vision({"modalities": {"vision": True}}, info)
    shown["modelfile"] += "ADAPTER /another/blob\n"
    with pytest.raises(fast.Unavailable, match="adapter"):
        fast.model_files("namespace/custom-model:quant")


def test_scope_uses_broker_inventory_and_estimated_context(tmp_path, monkeypatch):
    weights = tmp_path / "weights"
    weights.touch()
    # More than one 80 GB device is needed for this hypothetical long context, irrespective of free_mib.
    info = {"general.architecture": "other", "other.block_count": 40, "other.attention.head_count_kv": 8,
            "other.attention.key_length": 128, "other.attention.value_length": 128}
    data = inventory()
    assert fast.gpu_scope(data, [weights], info, 8192) == [GPU_A]
    assert fast.gpu_scope(data, [weights], info, 1048576) == [GPU_A, GPU_B]
    monkeypatch.setenv("FREEHAND_LLAMA_GPU_UUIDS", GPU_B)
    assert fast.gpu_scope(data, [weights], info, 8192) == [GPU_B]
    data["unregistered_gpu_quarantine"] = [GPU_B]
    with pytest.raises(fast.Unavailable, match="requested GPU scope"):
        fast.gpu_scope(data, [weights], info, 8192)
    monkeypatch.delenv("FREEHAND_LLAMA_GPU_UUIDS")
    data["inference_hold"] = {"active": True}
    with pytest.raises(fast.Unavailable, match="withholding"):
        fast.gpu_scope(data, [weights], info, 8192)


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEHAND_LOCAL_INFERENCE", "auto")
    monkeypatch.delenv("FREEHAND_LLAMA_GPU_UUIDS", raising=False)
    model = "namespace/any-model:quant"
    cfg = {**session.with_default_connection({}), "model": model, "context_window": 65536,
           "request_extra": {"temperature": 0.3}}
    messages, commands, stopped = [], [], []
    agent = SimpleNamespace(cfg=cfg, log_dir=tmp_path, log=messages.append, _check_cancel=lambda: None,
                            _sleep=lambda seconds: None)
    weights = tmp_path / "weights"
    weights.touch()
    monkeypatch.setattr(fast, "server_binary", lambda: "/test/llama-server")
    monkeypatch.setattr(fast, "server_help", lambda binary: "--lazy-mode")
    monkeypatch.setattr(fast, "model_files", lambda selected: ([weights], {"general.architecture": "any"}))

    class Process:
        def poll(self):
            return None

    proc = Process()

    def popen(command, **kwargs):
        assert command[1:3] == ["-m", "freehand.local_inference"]
        commands.append(command[3:])
        assert kwargs["start_new_session"]
        return proc

    def discovery():
        data = inventory()
        if commands:
            command = commands[0]
            data["active_leases"].append({"owner": command[command.index("--owner") + 1],
                                          "state": "active", "gpu_uuids": [GPU_A]})
        return data

    def local_json(port, path, **kwargs):
        if path == "/slots":
            assert kwargs["expected"] is list
            return [{"speculative": True}]
        return {"status": "ok"} if path == "/health" else {
            "model_alias": model, "default_generation_settings": {"n_ctx": 32768}}

    monkeypatch.setattr(fast.subprocess, "Popen", popen)
    monkeypatch.setattr(fast, "discovery", discovery)
    monkeypatch.setattr(fast, "broker_status", lambda: {"foreign_gpu_processes": {}, "parallel_pool": {"lanes": []}})
    monkeypatch.setattr(fast, "local_json", local_json)
    monkeypatch.setattr(fast, "close", stopped.append)
    return agent, cfg, commands, stopped, proc


def test_turn_uses_actual_context_and_preserves_ollama_selection(launch):
    agent, original, commands, stopped, proc = launch
    with fast.accelerated(agent):
        command, = commands
        assert command[:3] == ["docker", "gpu", "run"]
        assert command[command.index("--gpu") + 1] == GPU_A
        assert command[command.index("--device") + 1] == "CUDA0"
        assert command[command.index("--alias") + 1] == original["model"]
        assert command[command.index("--spec-type") + 1] == "ngram-mod"
        assert command[command.index("--spec-ngram-mod-n-max") + 1] == "64"
        assert command[command.index("-c") + 1] == "65536"
        assert command[command.index("-ctk") + 1] == "q8_0"
        assert command[command.index("-ctv") + 1] == "q8_0"
        assert agent.cfg["api_base"].startswith("http://127.0.0.1:")
        assert agent.cfg["context_window"] == 32768
        assert agent.cfg["max_output_tokens"] == 8192
        assert agent.cfg["request_extra"] == original["request_extra"]
        assert agent.accelerated_endpoint["api_base"] == agent.cfg["api_base"]
        assert agent.accelerated_endpoint["source"] == original["api_base"]
    assert agent.accelerated_endpoint is None
    assert agent.cfg is original
    assert stopped == [proc]


def test_cancelled_startup_cleans_up_lease(launch):
    agent, original, commands, stopped, proc = launch

    def cancelled():
        raise runtime.Cancelled()

    agent._check_cancel = cancelled
    with pytest.raises(runtime.Cancelled):
        with fast.accelerated(agent):
            pytest.fail("inference must not begin after cancellation")
    assert agent.cfg is original
    assert stopped == [proc]


def test_failed_launch_falls_back_before_sending(launch, monkeypatch):
    agent, original, commands, stopped, proc = launch
    monkeypatch.setattr(proc, "poll", lambda: 1)
    with fast.accelerated(agent):
        assert agent.cfg is original
        assert stopped == [proc]
    assert len(commands) == 1
    assert stopped == [proc]


def test_opt_out_and_other_connections_never_start_acceleration(launch, monkeypatch):
    agent, original, commands, _, _ = launch
    monkeypatch.setenv("FREEHAND_LOCAL_INFERENCE", "ollama")
    with fast.accelerated(agent):
        assert not commands
    monkeypatch.setenv("FREEHAND_LOCAL_INFERENCE", "auto")
    agent.cfg = {**original, "api_base": "https://example.com/v1"}
    with fast.accelerated(agent):
        assert not commands


def test_installed_runtime_routes_whole_turn_through_acceleration(monkeypatch):
    events = []

    @contextmanager
    def accelerated(agent):
        events.append("enter")
        yield
        events.append("exit")

    def run(self, interactive, *, checkpoint):
        assert interactive and checkpoint == {"turn": 5}
        events.append("turn")
        return "replied", "done"

    monkeypatch.setattr(fast, "accelerated", accelerated)
    monkeypatch.setattr(runtime.Agent, "_run_turn", run)
    instance = object.__new__(runtime.Agent)
    assert instance.run_turn(True, checkpoint={"turn": 5}) == ("replied", "done")
    assert events == ["enter", "turn", "exit"]


def test_backend_without_active_speculation_falls_back(launch, monkeypatch):
    agent, original, commands, stopped, proc = launch
    local_json = fast.local_json
    monkeypatch.setattr(fast, "local_json", lambda port, path, **kwargs:
                        [{"speculative": False}] if path == "/slots" else local_json(port, path, **kwargs))
    with fast.accelerated(agent):
        assert agent.cfg is original
    assert len(commands) == 1
    assert stopped == [proc]


def test_supervisor_stops_child_when_parent_pipe_closes(tmp_path):
    ready, stopped = tmp_path / "ready", tmp_path / "stopped"
    script = ("import pathlib, sys, time\n"
              "try:\n"
              "    pathlib.Path(sys.argv[1]).touch()\n"
              "    while True: time.sleep(1)\n"
              "except KeyboardInterrupt:\n"
              "    pathlib.Path(sys.argv[2]).touch()\n")
    process = subprocess.Popen([sys.executable, "-m", "freehand.local_inference",
                                sys.executable, "-c", script, str(ready), str(stopped)],
                               stdin=subprocess.PIPE, start_new_session=True)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready.exists()
        fast.close(process)
        assert stopped.exists()
        assert process.returncode == 0
    finally:
        fast.close(process)


def test_registered_workflow_continues_using_its_configured_endpoint(launch):
    agent, original, commands, _, _ = launch
    agent.workflow_scope = lambda endpoint: "project-scope" if endpoint == original["api_base"] else None
    with fast.accelerated(agent):
        assert agent.cfg is original
    assert not commands


def test_effective_config_uses_the_template_effort_levels():
    cfg = {"model": "arbitrary/model", "reasoning_effort": "max", "max_output_tokens": 4096}
    props = {"default_generation_settings": {"n_ctx": 1048576},
             "chat_template_caps": {"reasoning_effort_levels": ["low", "high", "xhigh"],
                                    "reasoning_effort_rejected": ["max", "medium"]}}
    effective = fast.effective_config(cfg, "http://127.0.0.1:8000", props)
    assert effective["reasoning_effort"] == "xhigh"
    assert cfg["reasoning_effort"] == "max"
    assert effective["context_window"] == 1048576
    assert effective["max_output_tokens"] == 4096
    cfg["reasoning_effort"] = "none"
    assert fast.effective_config(cfg, "http://127.0.0.1:8000", props)["reasoning_effort"] == "none"


def test_unleased_existing_gguf_blocks_duplicate_load(launch, monkeypatch):
    agent, original, commands, stopped, _ = launch
    weights = agent.log_dir / "weights"
    monkeypatch.setattr(fast, "process_args", lambda pid: ["llama-server", "-m", str(weights), "--port", "47083",
                                                          "--spec-type", "ngram-mod"])
    monkeypatch.setattr(fast, "broker_status", lambda: {"foreign_gpu_processes": {"123@GPU-a": 5000}, "leases": []})
    with pytest.raises(fast.AccelerationConflict, match="no usable GPU lease"):
        with fast.accelerated(agent):
            pytest.fail("Must not route to Ollama while the selected GGUF is already loaded without a lease")
    assert not commands and not stopped and agent.cfg is original


def test_matching_leased_server_is_reused_with_its_alias(launch, monkeypatch):
    agent, original, commands, stopped, _ = launch
    weights = agent.log_dir / "weights"
    monkeypatch.setattr(fast, "process_args", lambda pid: ["llama-server", "-m", str(weights), "--port", "47083",
                                                          "--spec-type", "ngram-mod"])
    monkeypatch.setattr(fast, "broker_status", lambda: {"foreign_gpu_processes": {"123@GPU-a": 5000},
                        "leases": [{"state": "active", "cuda_processes": ["123@GPU-a"], "gpu_uuids": [GPU_A]}]})
    monkeypatch.setattr(fast, "local_json", lambda port, path, **kw: [{"speculative": True}] if path == "/slots" else
                        {"model_alias": "resident", "model_path": str(weights),
                         "default_generation_settings": {"n_ctx": 32768}})
    with fast.accelerated(agent):
        assert agent.cfg["api_base"] == "http://127.0.0.1:47083/v1"
        assert agent.cfg["model"] == original["model"]
        assert agent.cfg["request_extra"]["model"] == "resident"
    assert not commands and not stopped and agent.cfg is original


def test_busy_managed_ollama_copy_prevents_second_load(launch, monkeypatch):
    agent, original, commands, stopped, _ = launch
    monkeypatch.setattr(fast, "broker_status", lambda: {"foreign_gpu_processes": {}, "parallel_pool": {"lanes": [
        {"model": original["model"], "gpu_uuids": [GPU_B], "in_flight": 1}]}})
    with fast.accelerated(agent):
        assert agent.cfg is original
    assert not commands and not stopped


def test_idle_managed_copy_is_retired_through_ollama_before_launch(monkeypatch):
    agent = SimpleNamespace(log=lambda text: None, _check_cancel=lambda: None, _sleep=lambda seconds: None)
    lane = {"model": "test:latest", "gpu_uuids": [GPU_A], "in_flight": 0}
    status = {"parallel_pool": {"lanes": [lane]}}
    requests = []
    def request(port, path, body, **kwargs):
        requests.append((port, path, body))
        status["parallel_pool"]["lanes"].clear()
        return {}
    monkeypatch.setattr(fast, "local_json", request)
    monkeypatch.setattr(fast, "broker_status", lambda: status)
    fast.retire_idle_managed_copy(agent, status, "test")
    assert requests == [(11434, "/api/generate", {"model": "test", "keep_alive": 0, "stream": False})]


def test_shared_plan_uses_active_promises_and_exact_single_gpu(tmp_path, monkeypatch):
    weights = tmp_path / "weights"
    weights.touch()
    with weights.open("r+b") as f:
        f.truncate(35000 * 1048576)
    discovered = inventory()
    discovered["lease_policy"] = {"sharing": {"single_gpu": "positive budgets"}}
    discovered["parallel_pool"] = {"vram_reserve_mib": 8192}
    discovered["active_leases"] = [
        {"gpu_uuids": [GPU_A], "requested_mib": 16000, "committed_mib": 16000, "state": "active"},
        {"gpu_uuids": [GPU_B], "requested_mib": 22500, "committed_mib": 22500, "state": "active"},
        {"gpu_uuids": [GPU_C], "requested_mib": 5000, "exclusive": True, "state": "active"},
    ]
    info = {"general.architecture": "x", "x.block_count": 40, "x.attention.head_count_kv": 2,
            "x.attention.key_length": 256, "x.attention.value_length": 256}
    assert fast.shared_plan(discovered, {}, "model", weights, info, 1048576) == ([GPU_A], 57728)
    monkeypatch.setenv("FREEHAND_LLAMA_GPU_UUIDS", GPU_B)
    assert fast.shared_plan(discovered, {}, "model", weights, info, 1048576) == ([GPU_B], 51228)


def test_shared_worker_pins_fitted_context_and_disables_unbounded_fit(monkeypatch):
    contexts, executed = [], []
    def fit_memory(binary, args, context):
        contexts.append(context)
        return 35000, context // 64, 1000
    monkeypatch.setattr(fast, "fit_memory", fit_memory)
    def execute(binary, args):
        executed.append((binary, args))
        raise SystemExit(0)
    monkeypatch.setattr(fast.os, "execv", execute)
    args = ["/fake/llama-server", "-c", "0", "--fit", "on"]
    with pytest.raises(SystemExit):
        fast.shared_worker(50000, 1048576, "/fake/llama-fit-params", args)
    assert contexts[0] == 1048576 and contexts[-1] < contexts[0]
    assert args[args.index("-c") + 1] == str(contexts[-1]) and args[args.index("--fit") + 1] == "off"
    assert executed
