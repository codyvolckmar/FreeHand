"""The opt-in memory command stays on loopback and uses typed operations."""

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from freehand import cli, memory


def test_memory_read_dispatches_explicit_scope_before_session_settings(tmp_path, monkeypatch, capsys):
    config = tmp_path / "connection.json"
    monkeypatch.setenv("FREEHAND_MEMORY_CONNECTION", str(config))
    answer = {"scope": "lab/voltage", "result": {"status": "reported"}, "epoch": 3}
    with patch.object(memory, "call", return_value=answer) as call:
        assert cli.main(["memory", "read", "lab/voltage", "--field", "status"]) == 0
    call.assert_called_once_with(config, "/v1/claims/read", {"scope": "lab/voltage", "fields": ["status"]})
    assert json.loads(capsys.readouterr().out) == answer


def test_memory_propose_from_stdin_and_mismatched_response(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREEHAND_MEMORY_CONNECTION", str(tmp_path / "connection.json"))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"scope":"lab/voltage"}')))
    with patch.object(memory, "call", return_value={"candidate": "pending"}) as call:
        assert cli.main(["memory", "propose", "-"]) == 0
    assert call.call_args.args[1:] == ("/v1/claims/propose", {"scope": "lab/voltage"})
    capsys.readouterr()
    with patch.object(memory, "call", return_value={"scope": "different", "result": {"value": "secret"}}):
        assert cli.main(["memory", "read", "lab/voltage"]) == 1
    message = capsys.readouterr()
    assert not message.out
    assert "selected scope" in message.err and "secret" not in message.err


def test_memory_rejects_forwarding_credentials_to_nonlocal_host(tmp_path):
    config = Path(tmp_path) / "connection.json"
    config.write_text(json.dumps({"protocol": memory.PROTOCOL, "url": "http://example.com:8765",
                                  "token": "synthetic_private_connection_token"}))
    with patch.object(memory, "build_opener") as opener:
        with pytest.raises(memory.MemoryError, match="loopback"):
            memory.call(config, "/health")
    opener.assert_not_called()


def test_bundled_memory_uses_local_store_with_no_daemon(tmp_path, monkeypatch, capsys):
    pytest.importorskip("neural_commits_bridge")
    from neural_commits_bridge.backend import OllamaBackend

    monkeypatch.setenv("FREEHAND_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("FREEHAND_MEMORY_CONNECTION", raising=False)
    from freehand import session

    config = {"provider": "openai-chat", "api_base": "http://localhost:11434/v1", "model": "lab:q4"}
    monkeypatch.setattr(session, "read_settings", lambda: config)
    monkeypatch.setattr(OllamaBackend, "model_digest", lambda self: "sha256:" + "a" * 64)
    monkeypatch.setattr(OllamaBackend, "read", lambda self, record, fields: {key: record[key] for key in fields})
    monkeypatch.setattr(memory, "call", lambda *args: pytest.fail("native memory contacted a companion daemon"))

    assert cli.main(["memory", "status"]) == 0
    assert not json.loads(capsys.readouterr().out)["initialized"]
    proposal = tmp_path / "claim.json"
    proposal.write_text(json.dumps(dict(scope="lab/voltage", value="37 volts", status="reported",
                                        evidence_digest="sha256:" + "b" * 64, source="synthetic fixture")))
    assert cli.main(["memory", "propose", str(proposal)]) == 0
    candidate = json.loads(capsys.readouterr().out)["candidate"]
    assert cli.main(["memory", "read", "lab/voltage"]) == 1
    assert "no active revision" in capsys.readouterr().err
    with pytest.raises(memory.MemoryError, match="receipt"):
        other = tmp_path / "other.json"
        other.write_text(proposal.read_text().replace("37 volts", "39 volts"))
        memory.terminal(f"approve {candidate} {other}", config)
    memory.terminal(f"approve {candidate} {proposal}", config)
    assert cli.main(["memory", "read", "lab/voltage", "--field", "status"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["result"] == {"status": "reported"}
    assert result["revision"] == candidate


def test_accelerated_claim_reader_checks_binding_and_uses_resident_model(tmp_path, monkeypatch):
    pytest.importorskip("neural_commits_bridge")
    from neural_commits_bridge import protocol
    from freehand import local_inference, memory_native, session
    from types import SimpleNamespace

    cfg = {**session.with_default_connection({}), "model": "lab:q4"}
    weights = tmp_path / "weights"
    weights.touch()
    endpoint = {"source": cfg["api_base"], "api_base": "http://127.0.0.1:34567/v1",
                "model": "lab:q4", "alias": "resident", "weights": str(weights)}
    monkeypatch.setenv("FREEHAND_ACCELERATED_ENDPOINT", json.dumps(endpoint))
    monkeypatch.setattr(local_inference, "model_files", lambda _: ([weights], {}))
    original_read = lambda *_: pytest.fail("The accelerated read must reuse its resident model")
    store = SimpleNamespace(backend=SimpleNamespace(model="lab:q4", origin="http://127.0.0.1:11434",
                            read=original_read, model_digest=lambda: "sha256:" + "a" * 64))
    requests = []
    result = {"value": "37 volts"}

    def request(origin, path, value=None, **kwargs):
        assert origin == "http://127.0.0.1:34567"
        requests.append(path)
        if path == "/props":
            return {"model_alias": "resident", "model_path": str(weights)}
        assert path == "/completion" and value["json_schema"]["properties"]["value"]["enum"] == ["37 volts"]
        return {"content": json.dumps(result), "stop_type": "eos", "truncated": False}

    monkeypatch.setattr(protocol, "request_json", request)
    read = memory_native.claim_reader(store, protocol, cfg)
    assert read({"value": "37 volts", "status": "verified"}, ["value"]) == result
    assert requests == ["/props", "/completion", "/props"]
    result["value"] = "wrong"
    with pytest.raises(protocol.BridgeError, match="scoped claim check"):
        read({"value": "37 volts"}, ["value"])
    store.backend.model = "different:q4"
    assert memory_native.claim_reader(store, protocol, cfg) is original_read
