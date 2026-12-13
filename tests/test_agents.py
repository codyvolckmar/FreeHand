import json
import shlex
import sys
from pathlib import Path

from fakes import FakeResponses, call, say
from freehand import agents, cli, session, usercommands
from freehand.runtime.agent import Agent
from repl_driver import wait_until


def test_delegate_command_discovers_local_cli_without_changing_the_prompt(tmp_path):
    text = usercommands.expand(tmp_path, "/delegate Check two independent failures.")
    assert "Use local Freehand agents" in text
    assert "Check two independent failures." in text
    assert "agent-team/SKILL.md" in text
    assert "agent-team/SKILL.md" not in session.context_block(tmp_path)


def test_spawn_inherits_the_effective_model_of_its_caller(tmp_path, monkeypatch, capsys):
    directory = session.create(tmp_path, interactive=True)
    monkeypatch.setenv("FREEHAND_SESSION", str(directory))
    monkeypatch.setenv("FREEHAND_ACTIVE_MODEL", "local-qwen:latest")
    monkeypatch.setenv("FREEHAND_ACTIVE_EFFORT", "medium")
    monkeypatch.setattr(agents.Team, "launch", lambda *args: None)
    assert cli.main(["agents", "spawn", "check", "Verify the receipt."]) == 0
    launched = json.loads(capsys.readouterr().out)
    cfg = json.loads((session.sessions_dir() / launched["session"] / "config.json").read_text())
    assert (cfg["model"], cfg["reasoning_effort"]) == ("local-qwen:latest", "medium")


def test_two_workers_exchange_messages_and_keep_separate_contexts(tmp_path, capsys):
    agent_command = f"{shlex.quote(sys.executable)} -m freehand agents"
    model = FakeResponses([
        [call("bash", 1, command=f'{agent_command} send parent "alpha started"; '
                                 "touch alpha-started; while [ ! -e release-alpha ]; do sleep .05; done")],
        [call("bash", 2, command=f'{agent_command} send main.alpha "peer information for alpha"')],
        [say("beta result")],
        [say("alpha result")],
        [say("root synthesis")],
        [say("root continued")],
        [say("alpha follow-up result")],
    ])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    team = agents.Team(directory)
    paths = []
    try:
        assert cli.main(["agents", "--session", directory.name, "spawn", "alpha", "only alpha sees this"]) == 0
        alpha = json.loads(capsys.readouterr().out)
        paths.append(session.sessions_dir() / alpha["session"])
        wait_until(lambda: (tmp_path / "alpha-started").exists(), what="alpha working")
        assert any(row["text"] == "alpha started" for row in team.wait(0, 5))

        beta = team.spawn("beta", "only beta sees this")
        paths.append(session.sessions_dir() / beta["session"])
        wait_until(lambda: any(row["sender"] == beta["agent"] and row["kind"] == "result" for row in team.inbox()),
                   what="beta finishing while alpha is still working")
        assert next(row for row in team.members() if row["name"] == alpha["agent"])["status"] == "running"
        assert "only alpha sees this" not in str(model.requests[1]["input"])

        team.send(alpha["agent"], "new information for alpha")
        (tmp_path / "release-alpha").touch()
        wait_until(lambda: any(row["sender"] == alpha["agent"] and row["kind"] == "result" for row in team.inbox()),
                   what="alpha finishing")
        assert "new information for alpha" in str(model.requests[3]["input"])
        assert "peer information for alpha" in str(model.requests[3]["input"])
        assert "only beta sees this" not in str(model.requests[3]["input"])
        assert {req["model"] for req in model.requests} == {"gpt-6.1-sol"}

        root = Agent(directory)
        root.start()
        root.log_to_stderr = False
        agents.bind(root, directory)
        assert root.submit("Collect both independent results.") == ("replied", "root synthesis")
        assert "alpha result" in str(model.requests[4]["input"])
        assert "beta result" in str(model.requests[4]["input"])
        assert "only alpha sees this" not in str(model.requests[4]["input"])
        reopened = Agent(directory)
        reopened.start()
        reopened.log_to_stderr = False
        agents.bind(reopened, directory)
        assert reopened.submit("Continue coordinating.") == ("replied", "root continued")
        assert str(model.requests[5]["input"]).count("Messages from fellow agents") == 1

        team.send(alpha["agent"], "follow-up task for alpha", task=True)
        wait_until(lambda: any("alpha follow-up result" in row["text"] for row in team.inbox()), what="follow-up")
        assert "only alpha sees this" in str(model.requests[6]["input"])
        assert "follow-up task for alpha" in str(model.requests[6]["input"])
        assert "new information for alpha" in str(model.requests[6]["input"])
    finally:
        (tmp_path / "release-alpha").touch()
        for name in ("alpha", "beta"):
            if any(row["name"] == f"main.{name}" for row in team.members()):
                team.stop(name, "close")
        wait_until(lambda: not any(agents.worker_running(path) for path in paths), what="worker processes exiting")
        model.close()


def test_interrupt_preserves_the_worker_for_follow_up(tmp_path):
    model = FakeResponses([
        [call("bash", 1, command="touch forbidden")],
        [call("bash", 2, command="touch worker-started; sleep 45")],
        [say("finished follow-up")],
    ])
    session.save_setting("api_base", model.url)
    session.save_setting("hooks", {"pre_bash": ["case $(cat) in *forbidden*) exit 2;; esac"]})
    root = session.create(tmp_path, interactive=True)
    team = agents.Team(root)
    launched = team.spawn("checks", "Start the first task.")
    child = session.sessions_dir() / launched["session"]
    try:
        wait_until(lambda: (tmp_path / "worker-started").exists(), what="worker shell")
        assert not (tmp_path / "forbidden").exists()
        assert "blocked by hook" in str(model.requests[1]["input"])
        team.stop("checks", "interrupt")
        wait_until(lambda: any(row["kind"] == "error" for row in team.inbox()), what="interrupt result")
        team.send("checks", "Start the follow-up task.", task=True)
        wait_until(lambda: any("finished follow-up" in row["text"] for row in team.inbox()), what="follow-up result")
        assert "Start the follow-up task." in str(model.requests[2]["input"])
        assert Path(child, "transcript.json").is_file()
    finally:
        team.stop("checks", "close")
        wait_until(lambda: not agents.worker_running(child), what="worker exit")
        model.close()
