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


def test_memory_propose_from_stdin_and_mismatched_response(monkeypatch, capsys):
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
