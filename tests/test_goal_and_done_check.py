"""protect_goal (the person's messages survive the model's transcript edits) and the pre_done hook (a check that
sends a finished turn back to the model)."""
from __future__ import annotations

import json
import sys

from fakes import FakeResponses, call, make_session, meta, say, transcript
from freehand import hooks, session
from freehand.runtime import agent as runtime

TASK = "Create hello.txt containing hello.\n"
# the model prunes everything but its own last message: the person's task goes with it
PRUNE = "\n".join([
    "python3 - <<'PY'",
    "import json, os",
    "from pathlib import Path",
    "p = Path(os.environ['FREEHAND_SESSION']) / 'transcript.json'",
    "t = json.loads(p.read_text())",
    "t['items'] = [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'pruned'}]}]",
    "p.write_text(json.dumps(t))",
    "PY",
])


def texts(items):
    return [c.get("text", "") for i in items if isinstance(i.get("content"), list) for c in i["content"]]


def run_pruning(tmp_path, **config):
    srv = FakeResponses([[call("bash", 1, command=PRUNE)], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, **config)
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    return h, srv.requests[1]["input"]


def test_protect_goal_restores_the_task_a_transcript_edit_removed(tmp_path):
    h, sent = run_pruning(tmp_path, protect_goal=True)
    restored = [t for t in texts(sent) if runtime.GOAL_NOTE in t]
    assert len(restored) == 1 and restored[0].endswith(TASK.strip())
    assert meta(h)["goals"] == [TASK.strip()]


def test_without_protect_goal_an_edit_may_remove_the_task(tmp_path):
    h, sent = run_pruning(tmp_path)
    assert not any(TASK.strip() in t for t in texts(sent))
    assert "goals" not in meta(h)


def test_protect_goal_leaves_a_kept_task_and_the_context_block_alone(tmp_path):
    keep_task = PRUNE.replace("t['items'] = [", "t['items'] = t['items'][:1] + [")
    srv = FakeResponses([[call("bash", 1, command=keep_task)], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, protect_goal=True)
        (h / "task.md").write_text("<context>\n<environment>\nlong instructions\n</environment>\n</context>\n\n" + TASK)
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    assert not any(runtime.GOAL_NOTE in t for t in texts(srv.requests[1]["input"]))
    assert meta(h)["goals"] == [TASK.strip()]          # the person's words, without the context block


def done_hook(tmp_path, script: str, retries: int | None = None):
    check = tmp_path / "check.py"
    check.write_text(script)
    session.save_setting("hooks", {"pre_done": [f"{sys.executable} {check}"]})
    return {} if retries is None else {"done_check_retries": retries}


def test_pre_done_hook_sends_the_turn_back_until_the_check_passes(tmp_path):
    config = done_hook(tmp_path, "import json, os, sys\n"
                                 "ev = json.load(sys.stdin)\n"
                                 "assert ev['event'] == 'pre_done' and ev['interactive'] is False\n"
                                 "if not os.path.exists('hello.txt'):\n"
                                 "    print('noise ' * 2000 + 'FAILED: hello.txt is missing', file=sys.stderr)\n"
                                 "    sys.exit(1)\n")
    srv = FakeResponses([
        [say("all done")],                                       # claims done too early
        [call("bash", 1, command="echo hello > hello.txt")],
        [say("now really done")],
    ])
    try:
        h = make_session(tmp_path, srv.url, **config)
        agent = runtime.Agent(h)
        hooks.attach(agent, h, tmp_path / "work")
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3
    note = next(t for t in texts(srv.requests[1]["input"]) if "done check did not pass" in t)
    assert "(1/3)" in note and note.endswith("FAILED: hello.txt is missing") and len(note) < 4300
    m = meta(h)
    assert m["status"] == "done" and m["finish_summary"] == "now really done"
    events = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert [e["attempt"] for e in events if e["kind"] == "done_check"] == [1]


def test_pre_done_hook_gives_up_after_its_retries(tmp_path):
    config = done_hook(tmp_path, "import sys\nprint('still failing', file=sys.stderr)\nsys.exit(1)\n", retries=2)
    srv = FakeResponses([[say("done 1")], [say("done 2")], [say("done 3")]])
    try:
        h = make_session(tmp_path, srv.url, **config)
        agent = runtime.Agent(h)
        hooks.attach(agent, h, tmp_path / "work")
        assert agent.run() == 0
    finally:
        srv.close()
    assert len(srv.requests) == 3                        # two refusals, then the third reply ends the task
    assert meta(h)["finish_summary"] == "done 3"
    assert any("did not pass (2/2)" in t for t in texts(transcript(h)))


def test_pre_done_timeout_allows_a_test_suite():
    session.save_setting("hooks", {"pre_done": ["make test", {"command": "slow", "timeout_s": 99999}],
                                   "pre_bash": [{"command": "x", "timeout_s": 99999}]})
    assert [s["timeout_s"] for s in hooks.configured("pre_done")] == [300.0, 3600.0]
    assert hooks.configured("pre_bash")[0]["timeout_s"] == hooks.MAX_TIMEOUT_S


def test_protect_goal_and_retries_reach_new_sessions_from_config(tmp_path):
    session.save_setting("protect_goal", True)
    session.save_setting("done_check_retries", 5)
    cfg = session.new_config(tmp_path, interactive=True)
    assert cfg["protect_goal"] is True and cfg["done_check_retries"] == 5
