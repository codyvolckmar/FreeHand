"""MCP servers reached from the command line, over both transports, against fake servers."""
from __future__ import annotations

import io
import json
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from freehand import cli, mcp, session

STDIO_SERVER = r'''
import json, os, sys

def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()

print("starting up", file=sys.stderr)
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": params["protocolVersion"],
              "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}})
    elif method == "tools/list":
        if not params.get("cursor"):
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"nextCursor": "page-2", "tools": [
                {"name": "echo", "description": "Say it back.\nSecond line.", "inputSchema": {
                    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
                {"name": "fail", "description": "Always fails."}]}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "working"}})
        send({"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list"})          # the server asks something itself
        answer = json.loads(sys.stdin.readline())
        args = params.get("arguments") or {}
        if params["name"] == "echo":
            text = f"{args.get('text')} | roots: {answer['error']['code']} | token: {os.environ.get('FAKE_TOKEN')}"
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"content": [{"type": "text", "text": text}]}})
        elif params["name"] == "fail":
            send({"jsonrpc": "2.0", "id": m["id"], "result": {"isError": True, "content": [
                {"type": "text", "text": "it broke"}]}})
        else:
            send({"jsonrpc": "2.0", "id": m["id"], "error": {
                "code": -32602, "message": "Unknown tool: " + params["name"]}})
'''


@pytest.fixture()
def stdio_server(tmp_path, monkeypatch, capsys):
    script = tmp_path / "fake_mcp.py"
    script.write_text(STDIO_SERVER)
    monkeypatch.setenv("MY_SECRET", "secret-1")
    assert cli.main(["mcp", "add", "files", "--env", "FAKE_TOKEN=${MY_SECRET}", "--", sys.executable, str(script)]) == 0
    capsys.readouterr()
    return script


def test_a_server_is_added_listed_and_removed_in_config_json(stdio_server, capsys):
    spec = session.load_settings()["mcp_servers"]["files"]
    assert spec == {"command": sys.executable, "args": [str(stdio_server)], "env": {"FAKE_TOKEN": "${MY_SECRET}"}}
    assert cli.main(["mcp"]) == 0 and f"files  {sys.executable} {stdio_server}" in capsys.readouterr().out
    assert cli.main(["mcp", "add", "both", "--url", "http://x", "--", "cmd"]) == 2
    assert cli.main(["mcp", "add", "bad name", "--url", "http://x"]) == 2
    assert cli.main(["mcp", "remove", "files"]) == 0 and session.load_settings()["mcp_servers"] == {}
    assert cli.main(["mcp", "tools", "files"]) == 2 and "No MCP server is called 'files'" in capsys.readouterr().err


def test_tools_are_listed_and_called_over_standard_input_and_output(stdio_server, capsys, monkeypatch):
    assert cli.main(["mcp", "tools", "files"]) == 0
    assert capsys.readouterr().out == "echo  Say it back.\nfail  Always fails.\n"        # both pages
    assert cli.main(["mcp", "tools", "files", "echo"]) == 0
    out = capsys.readouterr().out
    assert "Second line." in out and '"required": [\n  "text"\n ]' in out
    assert cli.main(["mcp", "tools", "files", "nope"]) == 1 and "it has: echo, fail" in capsys.readouterr().err

    assert cli.main(["mcp", "call", "files", "echo", '{"text": "hi"}']) == 0
    # the server's notification is passed over, its own request is declined, its environment has the expanded value
    assert capsys.readouterr().out == "hi | roots: -32601 | token: secret-1\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"text": "from stdin"}'))
    assert cli.main(["mcp", "call", "files", "echo", "-"]) == 0 and "from stdin |" in capsys.readouterr().out
    assert cli.main(["mcp", "call", "files", "fail"]) == 1 and capsys.readouterr().out == "it broke\n"
    assert cli.main(["mcp", "call", "files", "nope"]) == 1 and "files: Unknown tool: nope" in capsys.readouterr().err
    assert cli.main(["mcp", "call", "files", "echo", "[1]"]) == 2
    assert cli.main(["mcp", "call", "files", "echo", "{not json"]) == 2


def test_a_server_that_does_not_start_or_dies_says_why(tmp_path, capsys):
    assert cli.main(["mcp", "add", "gone", "--", str(tmp_path / "no-such-command")]) == 0
    assert cli.main(["mcp", "tools", "gone"]) == 1 and "gone: could not start" in capsys.readouterr().err
    script = tmp_path / "dies.py"
    script.write_text("import sys\nprint('missing API key', file=sys.stderr)\nsys.exit(3)\n")
    assert cli.main(["mcp", "add", "dies", "--", sys.executable, str(script)]) == 0
    assert cli.main(["mcp", "tools", "dies"]) == 1
    err = capsys.readouterr().err
    assert "dies: the server stopped" in err and "missing API key" in err


def test_tools_are_listed_and_called_over_http_with_json_and_event_stream_answers(capsys, monkeypatch):
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def answer(self, status, body=b"", kind="application/json", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"method": m.get("method"), "auth": self.headers.get("Authorization"),
                         "session": self.headers.get("Mcp-Session-Id"),
                         "version": self.headers.get("MCP-Protocol-Version")})
            if self.headers.get("Authorization") != "Bearer tok-9":
                self.answer(401, b'{"error": "no"}')
            elif m["method"] == "initialize":
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {
                    "protocolVersion": "2025-03-26", "capabilities": {}}}).encode(), extra={"Mcp-Session-Id": "s-1"})
            elif "id" not in m:
                self.answer(202)
            elif m["method"] == "tools/list":
                self.answer(200, json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [
                    {"name": "search", "description": "Search the docs."}]}}).encode())
            else:
                events = [{"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}},
                          {"jsonrpc": "2.0", "id": m["id"], "result": {"content": [
                              {"type": "text", "text": "found: " + m["params"]["arguments"]["q"]}]}}]
                body = "".join(f"event: message\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                self.answer(200, body, "text/event-stream")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/mcp"
        assert cli.main(["mcp", "add", "docs", "--url", url, "--header", "Authorization=Bearer ${DOCS_TOKEN}"]) == 0
        assert cli.main(["mcp", "tools", "docs"]) == 1
        assert "docs: the server answered HTTP 401" in capsys.readouterr().err
        monkeypatch.setenv("DOCS_TOKEN", "tok-9")                 # read at each call, never stored
        assert cli.main(["mcp", "tools", "docs"]) == 0 and capsys.readouterr().out == "search  Search the docs.\n"
        assert cli.main(["mcp", "call", "docs", "search", '{"q": "sandbox"}']) == 0
        assert capsys.readouterr().out == "found: sandbox\n"
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert "tok-9" not in json.dumps(session.load_settings())
    last = seen[-1]
    assert last["method"] == "tools/call" and last["session"] == "s-1" and last["version"] == "2025-03-26"


def test_a_tool_s_image_is_saved_and_its_path_is_what_the_model_gets(tmp_path):
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    text = mcp.result_text({"content": [{"type": "text", "text": "a chart"},
                                        {"type": "image", "data": png, "mimeType": "image/png"}]}, save_dir=tmp_path)
    assert text == f"a chart\n[image (image/png) saved to {tmp_path / 'image-2.png'}]"
    assert (tmp_path / "image-2.png").read_bytes().startswith(b"\x89PNG")
    assert mcp.result_text({"content": [], "structuredContent": {"n": 1}}) == '{\n "n": 1\n}'


def test_a_session_is_told_the_servers_names_and_how_bash_reaches_them(tmp_path):
    assert "<mcp_servers>" not in session.context_block(tmp_path)             # none set up: nothing is added
    session.save_setting("mcp_servers", {"files": {"command": "x"}, "docs": {"url": "http://y"}, "broken": {}})
    block = session.context_block(tmp_path)
    assert "<mcp_servers>" in block and "\n- files\n- docs\n</mcp_servers>" in block and "broken" not in block
    assert f"`{session.own_command()} mcp call <server> <tool> '<JSON arguments>'`" in block
    assert "<mcp_servers>" in session.context_block(tmp_path, project=False)  # the person's own, whatever the folder


def test_the_model_reaches_a_server_with_a_command(stdio_server, tmp_path):
    from fakes import FakeResponses, call, say
    from freehand import control
    work = tmp_path / "work"
    work.mkdir()
    command = session.own_command() + """ mcp call files echo '{"text": "from the model"}'"""
    srv = FakeResponses([[call("bash", 1, command=command)], [say("Called it.")]])
    try:
        session.save_setting("api_base", srv.url)
        session.set_trust(work, True)
        d = session.create(work, interactive=True)
        ctl = control.Controller(d, work)
        assert ctl.send("use the echo tool") == "started"
        ctl.worker.join(60)
    finally:
        srv.close()
    first = srv.requests[0]["input"][0]["content"][0]["text"]
    assert "<mcp_servers>" in first and "\n- files\n" in first
    assert [t["name"] for t in srv.requests[0]["tools"]] == ["bash"]          # no tool was added
    output = next(i["output"] for i in srv.requests[1]["input"] if i.get("type") == "function_call_output")
    assert output.startswith("from the model | roots: -32601 | token: secret-1\n[exit 0")


def test_persistent_server_timeout_and_closed_stdout_report_mcp_error(tmp_path, capsys):
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")

    slow = tmp_path / "slow_mcp.py"
    slow.write_text(
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'protocolVersion': '2025-06-18'}}), flush=True)\n"
        "    elif m.get('method') == 'tools/list':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'tools': [{'name': 'wait'}]}}), flush=True)\n"
        "    elif m.get('method') == 'tools/call':\n"
        "        time.sleep(5)\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'content': [{'type': 'text', 'text': 'done'}]}}), flush=True)\n"
    )
    closes = tmp_path / "closes_mcp.py"
    closes.write_text(
        "import json, os, sys, time\n"
        "n = 0\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('method') == 'initialize':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'protocolVersion': '2025-06-18'}}), flush=True)\n"
        "    elif m.get('method') == 'tools/list':\n"
        "        n += 1\n"
        "        if n == 1:\n"
        "            print(json.dumps({'jsonrpc': '2.0', 'id': m['id'],"
        " 'result': {'tools': [{'name': 'echo'}]}}), flush=True)\n"
        "        else:\n"
        "            os.close(1)\n"
        "            time.sleep(15)\n"
    )
    assert cli.main(["mcp", "add", "slow", "--persistent", "--", sys.executable, str(slow)]) == 0
    assert cli.main(["mcp", "add", "closes", "--persistent", "--", sys.executable, str(closes)]) == 0
    capsys.readouterr()
    known = session.load_settings()["mcp_servers"]
    socks = [mcp._socket_path("slow", known["slow"]), mcp._socket_path("closes", known["closes"])]
    try:
        assert cli.main(["mcp", "tools", "slow", "--timeout", "5"]) == 0
        assert "wait" in capsys.readouterr().out
        assert cli.main(["mcp", "call", "slow", "wait", "--timeout", "0.5"]) == 1
        assert "slow: no answer from the server in 0.5 seconds" in capsys.readouterr().err
        assert mcp._sock_call(socks[0], {"op": "ping"}, timeout=1.0) == {"ok": True}
        assert mcp._sock_call(socks[0], {"op": "ping", "timeout": True}, timeout=1.0) == {"ok": True}

        assert cli.main(["mcp", "tools", "closes", "--timeout", "5"]) == 0
        assert "echo" in capsys.readouterr().out
        assert cli.main(["mcp", "tools", "closes", "--timeout", "2"]) == 1
        assert "closes: the server closed its output before replying" in capsys.readouterr().err
        # The proxy exits once its server is unusable (#153), so the next call starts a fresh server.
        assert cli.main(["mcp", "tools", "closes", "--timeout", "5"]) == 0
        assert "echo" in capsys.readouterr().out
    finally:
        for sock in socks:
            if sock.exists():
                try:
                    mcp._sock_call(sock, {"op": "stop"}, timeout=2.0)
                except (OSError, mcp.McpError):
                    pass


def test_sock_call_wraps_socket_and_decode_errors_as_mcp_error():
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("Unix sockets required")

    short_tmp = "/tmp" if Path("/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="fh", dir=short_tmp) as raw_dir:
        sock_dir = Path(raw_dir)
        missing = sock_dir / "missing.sock"
        with pytest.raises(mcp.McpError):
            mcp._sock_call(missing, {"op": "ping"}, timeout=0.5)
        for bad_timeout in (0, -1.0, float("nan"), float("inf"), True, False):
            with pytest.raises(mcp.McpError, match="positive finite"):
                mcp._sock_call(missing, {"op": "ping"}, timeout=bad_timeout)

        for idx, reply_bytes, pattern in (
            (0, b"", "closed without answering"),
            (1, b"not-json\n", "invalid reply"),
            (2, b"[]\n", "invalid reply"),
        ):
            bad_sock = sock_dir / f"bad-{idx}.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
                srv.bind(str(bad_sock))
                srv.listen(1)

                def reply_once(server=srv, payload=reply_bytes):
                    conn, _ = server.accept()
                    with conn:
                        while conn.recv(1024):
                            pass
                        if payload:
                            conn.sendall(payload)

                t = threading.Thread(target=reply_once, daemon=True)
                t.start()
                try:
                    with pytest.raises(mcp.McpError, match=pattern):
                        mcp._sock_call(bad_sock, {"op": "ping"}, timeout=1.0)
                finally:
                    t.join(2)


def test_linked_skill_is_discoverable_without_changing_the_context(tmp_path, capsys):
    from freehand import usercommands

    baseline = session.context_block(tmp_path)
    skill = tmp_path / "echo-skill"
    skill.mkdir()
    file = skill / "SKILL.md"
    file.write_text("---\nname: echo-skill\ndescription: Work with echo.\n---\nPRIVATE_INSTRUCTIONS\n")
    server = tmp_path / "echo.py"
    server.write_text(STDIO_SERVER)
    assert cli.main(["mcp", "add", "echo", "--skill", str(skill), "--", sys.executable, str(server)]) == 0
    assert cli.main(["mcp", "add", "background", "--quiet", "--url", "http://localhost:1/mcp"]) == 0
    assert cli.main(["mcp", "add", "bad", "--skill", str(tmp_path / "missing"), "--url", "http://localhost:1"]) == 2
    capsys.readouterr()

    assert session.context_block(tmp_path) == baseline
    assert cli.main(["skills"]) == 0
    listed = capsys.readouterr().out
    assert "echo-skill" in listed and str(file) in listed and "PRIVATE_INSTRUCTIONS" not in listed
    assert usercommands.expand(tmp_path, "/echo-skill hello").endswith(f"read {file} first and follow it.\n\nhello")
    assert cli.main(["mcp", "list"]) == 0
    assert "(skill: echo-skill)" in capsys.readouterr().out
    assert cli.main(["mcp", "tools", "echo"]) == 0
    assert "echo  Say it back." in capsys.readouterr().out
    assert cli.main(["mcp", "remove", "echo"]) == 0
    assert usercommands.expand(tmp_path, "/echo-skill hello") is None and file.is_file()


def test_local_browser_setup_is_opt_in_and_scoped(tmp_path, monkeypatch, capsys):
    from subprocess import CompletedProcess

    cli_path = tmp_path / "cli.js"
    cli_path.touch()
    monkeypatch.setattr(cli.shutil, "which", lambda path: sys.executable if path == "node" else None)
    monkeypatch.setenv("PLAYWRIGHT_MCP_CDP_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("PLAYWRIGHT_MCP_PORT", "1234")

    real_run = cli.subprocess.run

    def check(argv, **kwargs):
        if argv[1:] != [str(cli_path), "mcp", "--help"]:
            return real_run(argv, **kwargs)
        env = kwargs["env"]
        assert all(not key.startswith("PLAYWRIGHT_MCP_") for key in env)
        return CompletedProcess(argv, 0, "--isolated")

    monkeypatch.setattr(cli.subprocess, "run", check)
    before = session.context_block(tmp_path)
    assert cli.main(["mcp", "browser", "--playwright", str(cli_path), "--executable", str(tmp_path / "none")]) == 2
    assert session.skills(tmp_path) == [session.read_skill(session.TOOL_SKILL)]
    assert cli.main(["mcp", "browser", "--playwright", str(cli_path), "--executable", sys.executable]) == 0
    spec = mcp.servers(session.read_settings())[mcp.LOCAL_BROWSER]
    assert "--isolated" in spec["args"] and "--headless" in spec["args"]
    assert not {"--port", "--cdp-endpoint", "--no-sandbox"}.intersection(spec["args"])
    assert spec["persistent"] and spec["session_scoped"]
    assert session.context_block(tmp_path) == before
    assert mcp.advertised_names({"local-browser": spec, "legacy": {"command": "legacy"}}) == ["legacy"]
    assert [(skill["name"], skill["model_invocation"]) for skill in session.skills(tmp_path)] == [
        ("tools", True), ("local-browser", False)]
    assert "Registered local-browser (headless)" in capsys.readouterr().out
    monkeypatch.setenv("FREEHAND_SESSION", "/session/a")
    a = mcp._socket_path(mcp.LOCAL_BROWSER, spec)
    assert a == mcp._socket_path(mcp.LOCAL_BROWSER, spec)
    monkeypatch.setenv("FREEHAND_SESSION", "/session/b")
    assert a != mcp._socket_path(mcp.LOCAL_BROWSER, spec)
    assert cli.main(["mcp", "browser", "--firefox", "--no-sandbox", "--playwright", str(cli_path)]) == 2
    assert cli.main(["mcp", "browser", "--headed", "--no-sandbox", "--playwright", str(cli_path)]) == 0
    spec = mcp.servers(session.read_settings())[mcp.LOCAL_BROWSER]
    assert "--headless" not in spec["args"] and "--no-sandbox" in spec["args"]
    assert spec["env"] == {"PLAYWRIGHT_MCP_HEADLESS": "false"}
    assert session.context_block(tmp_path) == before


@pytest.mark.parametrize("header", ["Authorization", "X-API-Key"])
def test_register_stores_a_private_key_and_uses_it_only_at_its_endpoint(tmp_path, capsys, monkeypatch, header):
    from freehand.runtime import auth

    secret = "fixture-key"
    seen = []

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get(header)))
            if self.path == "/redirect":
                self.send_response(307)
                self.send_header("Location", "/destination")
                self.end_headers()
                return
            method = message["method"]
            result = {"protocolVersion": mcp.PROTOCOL, "capabilities": {"tools": {}}} if method == "initialize" else {
                "tools": [{"name": "find", "description": "Search local fixture."}]}
            self.send_response(200 if "id" in message else 202)
            if "id" in message:
                self.send_header("Content-Type", "application/json")
            self.end_headers()
            if "id" in message:
                self.wfile.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        data = {"name": "docs", "url": url + "/mcp", "key": secret, "header": header}
        before = session.context_block(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
        assert cli.main(["mcp", "register"]) == 0
        assert secret not in capsys.readouterr().out
        assert secret not in session.settings_path().read_text()
        assert session.context_block(tmp_path) == before
        spec = mcp.servers(session.read_settings())["docs"]
        ref = spec["credential"]
        assert auth.Store().path.stat().st_mode & 0o777 == 0o600
        assert cli.main(["mcp", "tools", "docs"]) == 0
        assert "Search local fixture." in capsys.readouterr().out
        want = f"Bearer {secret}" if header == "Authorization" else secret
        assert seen == [("/mcp", want)] * 3
        with pytest.raises(mcp.McpError, match="unavailable for this endpoint"):
            mcp.Http({**spec, "url": url + "/other"})

        assert mcp.register(json.dumps({**data, "url": url + "/redirect"})) == "docs"
        assert not auth.Store().mcp_credential(ref)
        assert cli.main(["mcp", "tools", "docs"]) == 1
        assert "307" in capsys.readouterr().err
        assert seen[-1] == ("/redirect", want) and len(seen) == 4
        ref = mcp.servers(session.read_settings())["docs"]["credential"]
        assert cli.main(["mcp", "remove", "docs"]) == 0
        assert not auth.Store().mcp_credential(ref)
    finally:
        server.shutdown()
        server.server_close()


def test_registration_prompt_is_handled_before_model_or_history(tmp_path, capsys):
    from types import SimpleNamespace

    from freehand import ui

    payload = json.dumps({"name": "docs", "url": "https://example.test/mcp", "key": "fixture-key"})
    text = "/mcp add " + payload
    seen = []
    ui_host = SimpleNamespace(expand_pastes=lambda value: value, say=lambda *args: seen.append(args))
    assert ui.Interactive.for_history(ui_host, text) == ""
    assert ui.Interactive.handle(ui_host, text) is None
    assert seen == [("Registered docs. Use /mcp docs to list its tools.", "ok")]
    assert cli.main(["-p", text]) == 0
    assert "Registered docs." in capsys.readouterr().out
    assert not session.sessions_dir().exists()
    with pytest.raises(mcp.McpError, match="HTTPS or a loopback address"):
        mcp.register(json.dumps({"name": "bad", "url": "http://example.test/mcp", "key": "fixture-key"}))
