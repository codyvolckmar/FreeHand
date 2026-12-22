"""freehand-local updates: the registry's newest version, a daily background check that installs it, /update."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from http.server import BaseHTTPRequestHandler

import pytest

from fakes import FakeResponses, call, say, send_json
from freehand import __version__, cli, goals, selfupdate, session
from repl_driver import Driver, wait_until
from test_runtime import serve


def bumped(version: str = __version__) -> str:
    major, minor, patch = (int(p) for p in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


@pytest.fixture
def registry(monkeypatch):
    """A fake npm registry answering /freehand-local/latest with state["version"]; counts the requests."""
    state = {"version": bumped(), "hits": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            state["hits"] += 1
            if self.path == "/freehand-local/latest":
                data = {"name": "freehand-local", "version": state["version"]}
                if "tarball" in state:
                    digest = base64.b64encode(hashlib.sha512(state["tarball"]).digest()).decode()
                    data["dist"] = {"tarball": f"http://127.0.0.1:{self.server.server_port}/tarball",
                                    "integrity": state.get("integrity", f"sha512-{digest}")}
                send_json(self, 200, data)
            elif self.path == "/tarball" and "tarball" in state:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(state["tarball"])
            else:
                send_json(self, 404, {"error": "not found"})

        def log_message(self, *args):
            pass

    server, url = serve(Handler)
    monkeypatch.setenv("FREEHAND_NPM_REGISTRY", url)
    monkeypatch.setenv("FREEHAND_NPM_INSTALL", "1")
    monkeypatch.delenv("FREEHAND_NO_UPDATE_CHECK", raising=False)
    yield state
    server.shutdown()


@pytest.fixture
def npm(tmp_path, monkeypatch):
    """A fake npm on PATH that records its arguments (and fails when FAKE_NPM_FAIL is set)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "npm.log"
    script = bin_dir / "npm"
    script.write_text(f'#!/bin/sh\nif [ "$1" = prefix ]; then printf "%s\\n" "{tmp_path}"; exit; fi\n'
                      f'echo "$@" >> {log}\n'
                      'if [ -n "$FAKE_NPM_FAIL" ]; then echo "npm ERR! code EACCES" >&2; exit 243; fi\n'
                      'echo "changed 1 package"\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def test_versions_compare_as_numbers():
    assert selfupdate.newer("0.1.10", "0.1.9")
    assert not selfupdate.newer("0.1.5", "0.1.5")
    assert not selfupdate.newer("0.1.4", "0.1.5")
    assert not selfupdate.newer("garbage", "0.1.5")
    assert not selfupdate.newer(None, "0.1.5")


def test_update_installs_the_newest_release_with_npm(registry, npm):
    rc, said = selfupdate.update_now()
    assert rc == 0
    assert npm.read_text().split() == ["install", "-g", "--prefer-online", "--registry", selfupdate.registry(),
                                      f"freehand-local@{registry['version']}"]
    assert registry["version"] in said and "next launch" in said
    assert selfupdate.read_state()["installed"] == registry["version"]


def test_update_says_when_this_is_the_newest(registry, npm):
    registry["version"] = __version__
    rc, said = selfupdate.update_now()
    assert rc == 0 and "is the newest" in said
    assert not npm.exists()


def test_update_reports_npm_failure(registry, npm, monkeypatch):
    monkeypatch.setenv("FAKE_NPM_FAIL", "1")
    rc, said = selfupdate.update_now()
    assert rc == 1 and "EACCES" in said


def test_freehand_update_command_uses_npm_for_npm_installs(registry, npm, capsys):
    assert cli.main(["update"]) == 0
    assert f"freehand-local@{registry['version']}" in npm.read_text()
    assert "Installed freehand-local" in capsys.readouterr().out


def test_background_check_installs_once_and_then_waits_a_day(registry, npm):
    told: list[str] = []
    selfupdate.check_in_background({}, told.append, now=1_000_000)
    assert told == [f"Updated freehand-local to {registry['version']}. /update restarts this session."]
    assert npm.read_text().count("install") == 1
    # the next launch the same day: no request, nothing installed again, a reminder to restart
    told.clear()
    selfupdate.check_in_background({}, told.append, now=1_000_000 + 3600)
    assert registry["hits"] == 1
    assert npm.read_text().count("install") == 1
    assert told == [f"freehand-local {registry['version']} is installed. /update restarts this session."]
    # a day later it asks again
    selfupdate.check_in_background({}, told.append, now=1_000_000 + selfupdate.DAY_S + 1)
    assert registry["hits"] == 2


def test_background_check_only_tells_when_auto_update_is_off(registry, npm):
    told: list[str] = []
    selfupdate.check_in_background({"auto_update": False}, told.append, now=1_000_000)
    assert told == [f"freehand-local {registry['version']} is out (this is {__version__}): /update installs it."]
    assert not npm.exists()


def test_background_check_is_quiet_when_up_to_date_offline_or_not_from_npm(registry, npm, monkeypatch):
    told: list[str] = []
    registry["version"] = __version__
    selfupdate.check_in_background({}, told.append, now=1_000_000)
    assert told == [] and not npm.exists()
    monkeypatch.setenv("FREEHAND_NPM_REGISTRY", "http://127.0.0.1:9")       # nothing listens there
    selfupdate.write_state(checked=0)
    selfupdate.check_in_background({}, told.append, now=1_000_000)
    assert told == []
    monkeypatch.delenv("FREEHAND_NPM_INSTALL")
    hits = registry["hits"]
    selfupdate.check_in_background({}, told.append, now=9_000_000)
    assert registry["hits"] == hits and told == []


def test_the_state_file_lives_in_freehand_home(registry, npm):
    selfupdate.update_now()
    from freehand.runtime import auth
    data = json.loads((auth.home() / "update.json").read_text())
    assert data["latest"] == registry["version"]


def test_slash_update_when_current_and_toggles_auto_update(tmp_path, registry, npm, monkeypatch):
    from test_tui_fixes import started
    registry["version"] = __version__
    monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")            # only the explicit /update below
    srv, drv = started(tmp_path, [[say("hi")]])
    try:
        drv.turn("hello")
        drv.send("/update\r")
        wait_until(lambda: "is the newest" in drv.out, what="the update")
        assert not npm.exists()
        drv.send("/update off\r")
        wait_until(lambda: session.load_settings().get("auto_update") is False, what="auto update off")
        drv.send("/update on\r")
        wait_until(lambda: session.load_settings().get("auto_update") is True, what="auto update on")
        drv.quit()
    finally:
        srv.close()


def fake_launcher(npm, version):
    launcher = npm.parent / "bin" / "freehand"
    launcher.write_text(f"#!/bin/sh\nprintf 'freehand {version}\\n'\n")
    launcher.chmod(0o755)
    return launcher


def test_slash_update_reopens_the_same_idle_session(tmp_path, registry, npm, monkeypatch):
    monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")
    launcher = fake_launcher(npm, registry["version"])
    launches = []
    monkeypatch.setattr(selfupdate, "relaunch", lambda *args: launches.append(args))
    model = FakeResponses([[say("Previous reply.")]])
    session.save_setting("api_base", model.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    try:
        drv.turn("Keep this context.")
        drv.send("/update\r")
        wait_until(lambda: bool(launches), what="the updated launcher")
        assert launches == [(launcher, tmp_path, ["--resume", d.name])]
        assert len(model.requests) == 1 and drv.app.agent.meta["status"] == "idle"
        assert f"freehand-local@{registry['version']}" in npm.read_text()
    finally:
        drv.quit()
        model.close()


@pytest.mark.parametrize("failure", ["", "install", "launcher"])
def test_update_continues_a_goal_from_the_saved_tool_result(tmp_path, registry, npm, monkeypatch, failure):
    monkeypatch.setenv("FREEHAND_NO_UPDATE_CHECK", "1")
    if failure == "install":
        monkeypatch.setenv("FAKE_NPM_FAIL", "1")
    launcher = fake_launcher(npm, __version__ if failure == "launcher" else registry["version"])
    launches = []
    monkeypatch.setattr(selfupdate, "relaunch", lambda *args: launches.append(args))
    model = FakeResponses([
        [call("note", 1, action="save", id="evidence", kind="commitment", text="Verify the completed command."),
         call("bash", 2, command="touch started; while [ ! -f release ]; do sleep .05; done; echo checked >> proof")],
        [say("GOAL COMPLETE: The saved tool result verified the work.")],
    ])
    session.save_setting("api_base", model.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    try:
        drv.send("/goal Verify the work.\r")
        wait_until(lambda: (tmp_path / "started").exists(), what="the goal's tool")
        drv.send("/update\r")
        wait_until(lambda: "Update queued" in drv.out, what="the queued update")
        assert not npm.exists() and not launches
        (tmp_path / "release").touch()
        if not failure:
            wait_until(lambda: bool(launches), what="restart after the tool")
            assert launches == [(launcher, tmp_path, ["--resume", d.name])]
            assert drv.app.agent.meta["status"] == "update_checkpoint"
            assert goals.GoalFile(d).load().in_flight
            assert len(model.requests) == 1
            drv.quit()
            drv = None
            drv = Driver(d, tmp_path)
        wait_until(lambda: "Goal complete" in drv.out, what="continuation of the original goal turn")
        drv.wait_idle()
        assert len(model.requests) == 2
        assert "checked" in str(model.requests[1]["input"])
        if not failure:
            assert "evidence (commitment)" in str(model.requests[1]["input"])
        assert (tmp_path / "proof").read_text() == "checked\n"
        goal = goals.GoalFile(d).load()
        assert goal.status == "complete" and goal.turns == 1
        assert "update_checkpoint" not in drv.app.agent.meta
        if failure:
            assert not launches
            assert ("EACCES" if failure == "install" else "Could not verify the updated launcher") in drv.out
    finally:
        (tmp_path / "release").touch()
        if drv is not None:
            drv.quit()
        model.close()


def test_update_targets_the_launchers_actual_npm_prefix(monkeypatch, tmp_path):
    prefix = tmp_path / "user npm"
    monkeypatch.setenv("FREEHAND_NPM_PREFIX", str(prefix))
    assert selfupdate.install_command("9.8.7") == [
        "npm", "install", "-g", "--prefix", str(prefix), "--prefer-online", "--registry", selfupdate.registry(),
        "freehand-local@9.8.7",
    ]


@pytest.mark.parametrize("corrupt", [False, True])
def test_update_recovers_from_stale_npm_manifest_with_verified_tarball(registry, npm, monkeypatch, corrupt):
    registry["tarball"] = b"synthetic release contents"
    if corrupt:
        registry["integrity"] = "sha512-incorrect"
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if len(commands) == 1:
            return subprocess.CompletedProcess(command, 1, "", "npm error code ETARGET\n"
                                               "npm error notarget No matching version found for "
                                               f"freehand-local@{registry['version']}.")
        assert "--prefer-online" in command
        path = Path(command[-1])
        assert path.read_bytes() == registry["tarball"]
        return subprocess.CompletedProcess(command, 0, "changed 1 package", "")

    monkeypatch.setattr(selfupdate.subprocess, "run", run)
    code, message = selfupdate.update_now()
    if corrupt:
        assert code == 1 and "integrity check" in message and "ETARGET" in message
        assert len(commands) == 1
    else:
        assert code == 0 and selfupdate.read_state()["installed"] == registry["version"]
        assert len(commands) == 2 and not Path(commands[-1][-1]).exists()
