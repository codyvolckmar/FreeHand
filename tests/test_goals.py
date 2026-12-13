from dataclasses import replace

import pytest

from fake_providers import FakeChat
from fakes import FakeResponses, call, say
from freehand import goalnotes, goals, session
from repl_driver import Driver, wait_until


def stored_goal(directory, objective, **changes):
    state = goals.GoalFile(directory)
    assert state.acquire()
    goal = replace(goals.Goal.start(objective), **changes)
    state.save(goal)
    state.close()
    return goal


def test_goal_keeps_working_until_a_reply_cites_evidence(tmp_path):
    model = FakeResponses([
        [call("bash", 1, command="printf 'ready\\n' > result.txt")],
        [say("The artifact is written. I still need to verify it.")],
        [call("bash", 2, command="test \"$(cat result.txt)\" = ready && echo verified")],
        [say("The file contains the expected result.\nGOAL COMPLETE: The content check passed.")],
        [say("Ordinary turn.")],
    ])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/goal Write result.txt and verify its contents\r")
        wait_until(lambda: "Goal complete" in driver.out, what="goal completion")
        driver.wait_idle()
        state = goals.GoalFile(directory).load()
        assert state.status == "complete" and state.turns == 2 and not state.in_flight
        assert state.detail == "The content check passed."
        assert (tmp_path / "result.txt").read_text() == "ready\n"
        assert len(model.requests) == 4
        assert "Write result.txt and verify its contents" in str(model.requests[0]["input"])
        driver.turn("a regular message")
        assert len(model.requests) == 5
        driver.send("/goal clear\r")
        wait_until(lambda: "Goal cleared" in driver.out)
        assert goals.GoalFile(directory).load() is None
    finally:
        driver.quit()
        model.close()


def test_goal_respects_a_draft_and_pauses_on_a_turn_without_tools(tmp_path):
    model = FakeResponses([
        [call("bash", 1, command="touch started; while [ ! -e release ]; do sleep 0.05; done")],
        [say("First step done.")],
        [say("I would need to inspect the files before going further.")],
    ])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/goal Inspect the project\r")
        wait_until(lambda: (tmp_path / "started").exists(), what="goal command")
        driver.send("my draft")
        wait_until(lambda: driver.app.prompt.buffer.text == "my draft", what="draft")
        (tmp_path / "release").touch()
        driver.wait_idle()
        assert len(model.requests) == 2 and driver.app.prompt.buffer.text == "my draft"
        assert goals.GoalFile(directory).load().status == "active"
        driver.send("\x03")
        wait_until(lambda: "The last turn used no tools" in driver.out, what="idle guard")
        driver.wait_idle()
        assert len(model.requests) == 3
        assert goals.GoalFile(directory).load().status == "paused"
    finally:
        (tmp_path / "release").touch()
        driver.quit()
        model.close()


def test_goal_recovery_budget_and_blocked_state(tmp_path):
    model = FakeResponses([
        [call("bash", 1, command="echo checked")],
        [say("One more step is required.")],
        [say("GOAL BLOCKED: Please provide the expected value.")],
    ])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    stored_goal(directory, "Check the expected value", in_flight=True, turns=1, budget=2)
    driver = Driver(directory, tmp_path)
    try:
        state = goals.GoalFile(directory).load()
        assert state.status == "paused" and not state.in_flight and state.turns == 1
        assert model.requests == []
        driver.send("/goal resume\r")
        wait_until(lambda: "Goal budget-limited" in driver.out, what="budget limit")
        driver.wait_idle()
        driver.send("/goal resume\r")
        wait_until(lambda: "Increase the turn budget" in driver.out)
        assert len(model.requests) == 2
        driver.send("/goal budget 3\r")
        wait_until(lambda: goals.GoalFile(directory).load().budget == 3)
        driver.send("/goal resume\r")
        wait_until(lambda: "Goal blocked" in driver.out, what="model blocker")
        driver.wait_idle()
        state = goals.GoalFile(directory).load()
        assert state.status == "blocked" and state.detail == "Please provide the expected value."
    finally:
        driver.quit()
        model.close()


def test_interrupt_pauses_and_releases_goal_on_exit(tmp_path):
    model = FakeResponses([[call("bash", 1, command="touch started; sleep 30")]])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/goal Run a long command\r")
        wait_until(lambda: (tmp_path / "started").exists(), what="goal command")
        peer = goals.GoalFile(directory)
        assert not peer.acquire()
        driver.send("\x1b")
        driver.wait_idle()
        state = peer.load()
        assert state.status == "paused" and state.detail == "Interrupted by the user."
        assert not state.in_flight and len(model.requests) == 1
    finally:
        driver.quit()
        model.close()
    assert peer.acquire()
    peer.close()


def test_pause_lets_current_turn_finish_and_user_can_resume(tmp_path):
    model = FakeResponses([
        [call("bash", 1, command="touch started; while [ ! -e release ]; do sleep 0.05; done")],
        [say("Work is ready to check.")],
        [say("GOAL COMPLETE: The existing command produced the expected artifact.")],
    ])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/goal Check the results\r")
        wait_until(lambda: (tmp_path / "started").exists(), what="goal command")
        driver.send("/goal pause\r")
        wait_until(lambda: "Paused by the user" in driver.out, what="pause command")
        assert driver.app.busy and len(model.requests) == 1
        (tmp_path / "release").touch()
        driver.wait_idle()
        state = goals.GoalFile(directory).load()
        assert state.status == "paused" and not state.in_flight and len(model.requests) == 2
        driver.send("/goal resume\r")
        wait_until(lambda: "Goal complete" in driver.out, what="resumed work")
        driver.wait_idle()
        assert len(model.requests) == 3
    finally:
        (tmp_path / "release").touch()
        driver.quit()
        model.close()


def test_model_can_plan_and_set_a_goal_over_chat_completions(tmp_path):
    objective = "Write result.txt containing ready, then read it back before reporting completion."
    model = FakeChat([
        {"content": "First write the file, then verify it.", "tool_calls": [("create_goal", {"objective": objective})]},
        {"content": "I saved the plan as a goal."},
        {"tool_calls": [("bash", {"command": "printf ready > result.txt && test \"$(cat result.txt)\" = ready"})]},
        {"content": "GOAL COMPLETE: The contents check passed."},
    ])
    session.save_setting("provider", "openai-chat")
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    driver = Driver(directory, tmp_path)
    try:
        driver.send("Plan how to write and verify result.txt, then set a goal and work on it.\r")
        wait_until(lambda: "Goal complete" in driver.out, what="model-started goal to finish")
        driver.wait_idle()
        state = goals.GoalFile(directory).load()
        assert state.status == "complete" and state.objective == objective and state.turns == 1
        assert (tmp_path / "result.txt").read_text() == "ready"
        assert [tool["function"]["name"] for tool in model.requests[0]["tools"]] == ["bash", "create_goal"]
        assert "Goal set." in str(model.requests[1]["messages"])
        assert objective in str(model.requests[2]["messages"][-1])
        assert len(model.requests) == 4
    finally:
        driver.quit()
        model.close()


def test_model_cannot_replace_an_unfinished_goal(tmp_path):
    model = FakeResponses([
        [call("create_goal", 1, objective="  "), call("create_goal", 2, objective="Replace the existing goal")],
        [say("The existing goal is still set.")],
    ])
    session.save_setting("api_base", model.url)
    directory = session.create(tmp_path, interactive=True)
    original = stored_goal(directory, "Verify the original result", status="paused")
    driver = Driver(directory, tmp_path)
    try:
        driver.turn("Can you set another goal?")
        assert len(model.requests) == 2
        assert [tool["name"] for tool in model.requests[0]["tools"]] == ["bash", "create_goal"]
        results = [item["output"] for item in model.requests[1]["input"] if item.get("type") == "function_call_output"]
        assert results == ["Provide the objective and how to verify it.",
                           "This session already has a goal. The user can replace it with /goal clear."]
        assert goals.GoalFile(directory).load() == original
    finally:
        driver.quit()
        model.close()


@pytest.mark.parametrize("on_open", [False, True])
def test_resume_continue_restarts_an_interrupted_goal_with_its_notes(tmp_path, on_open):
    model = FakeResponses([[say("GOAL COMPLETE: The pending check is verified.")]])
    session.save_setting("api_base", model.url)
    previous = session.create(tmp_path, interactive=True)
    goal = stored_goal(previous, "Verify the pending check.", turns=1, in_flight=True)
    notebook = goalnotes.Notebook(previous, goal.id, tmp_path)
    assert notebook.tool({"action": "save", "id": "pending-check", "kind": "commitment",
                          "text": "Verify the result already written to disk."})[0]
    current = previous if on_open else session.create(tmp_path, interactive=True)
    driver = Driver(current, tmp_path, continue_on_open=on_open)
    try:
        if not on_open:
            driver.send(f"/resume continue {previous.name}\r")
        wait_until(lambda: "Goal complete" in driver.out, what="interrupted goal completion")
        driver.wait_idle()
        state = goals.GoalFile(previous).load()
        assert driver.app.dir == previous
        assert state.id == goal.id and state.status == "complete" and state.turns == 2
        assert len(model.requests) == 1
        request = model.requests[0]
        assert "Verify the pending check." in str(request["input"])
        assert "pending-check (commitment)" in str(request["input"])
        assert [tool["name"] for tool in request["tools"]] == ["bash", "note"]
    finally:
        driver.quit()
        model.close()


def test_resume_continue_leaves_a_peer_owned_goal_alone(tmp_path):
    model = FakeResponses([])
    session.save_setting("api_base", model.url)
    previous = session.create(tmp_path, interactive=True)
    goal = stored_goal(previous, "Already running in another terminal.", in_flight=True)
    peer = goals.GoalFile(previous)
    assert peer.acquire()
    driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        driver.send(f"/resume continue {previous.name}\r")
        wait_until(lambda: "This goal is open in another terminal." in driver.out, what="peer goal lock")
        assert not model.requests
        assert peer.load() == goal
    finally:
        driver.quit()
        peer.close()
        model.close()


def test_goal_notebook_restores_a_peer_handoff_on_resume(tmp_path):
    coordination = tmp_path / "gpu-use.md"
    coordination.write_text("Freehand requested a pilot window.\n")
    model = FakeResponses([
        [call("note", 1, action="save", id="gpu-handoff", kind="commitment",
              text="Read the peer reply and verify capacity for the pilot.", watch_file="gpu-use.md")],
        [say("GOAL BLOCKED: Awaiting the GPU handoff.")],
        [call("bash", 2, command="cat gpu-use.md")],
        [call("note", 3, action="resolve", id="gpu-handoff", evidence="Codex released the slot at 16:20.")],
        [say("GOAL COMPLETE: The peer confirmed release.")],
        [say("Ordinary reply.")],
    ])
    session.save_setting("api_base", model.url)
    session.save_setting("session_titles", "off")
    directory = session.create(tmp_path, interactive=True)
    driver = Driver(directory, tmp_path)
    try:
        driver.send("/goal Coordinate the GPU handoff\r")
        wait_until(lambda: "Goal blocked" in driver.out, what="goal waiting for the peer")
        driver.wait_idle()
        goal = goals.GoalFile(directory).load()
        saved = goalnotes.Notebook(directory, goal.id, tmp_path).load()
        assert saved["gpu-handoff"].watch == str(coordination)
        assert not saved["gpu-handoff"].resolution
        assert [tool["name"] for tool in model.requests[0]["tools"]] == ["bash", "note"]
        assert "Saved goal notes" not in str(model.requests[0]["input"])
        driver.quit()
        driver = None

        coordination.write_text("Codex released the slot at 16:20.\n")
        driver = Driver(directory, tmp_path)
        driver.send("/goal resume\r")
        wait_until(lambda: "Goal complete" in driver.out, what="completion after the peer replied")
        driver.wait_idle()
        digest = str(model.requests[2]["input"])
        assert "gpu-handoff (commitment; watched file changed)" in digest
        assert "Codex released the slot at 16:20." not in digest
        assert "Codex released the slot at 16:20." in str(model.requests[3]["input"])
        assert str(model.requests[3]["input"]).count("Saved goal notes") == 1
        resolved = goalnotes.Notebook(directory, goal.id, tmp_path).load()["gpu-handoff"]
        assert resolved.resolution == "Codex released the slot at 16:20."
        driver.turn("A regular message after the goal.")
        assert [tool["name"] for tool in model.requests[5]["tools"]] == ["bash", "create_goal"]
        assert str(model.requests[5]["input"]).count("Saved goal notes") == 1
    finally:
        if driver is not None:
            driver.quit()
        model.close()


def test_goal_notebook_reminds_once_per_due_check_or_file_change(tmp_path, monkeypatch):
    now = 100.0
    monkeypatch.setattr(goalnotes.time, "time", lambda: now)
    notebook = goalnotes.Notebook(tmp_path, "first-goal", tmp_path)
    assert notebook.reminder() is None
    args = {"action": "save", "id": "handoff", "kind": "commitment", "text": "Check for a peer reply.",
            "watch_file": "gpu-use.md", "check_in_seconds": 5}
    assert notebook.tool(args)[0]
    assert notebook.reminder() is None
    now = 106.0
    assert "check due" in notebook.reminder()
    assert notebook.reminder() is None
    (tmp_path / "gpu-use.md").write_text("reply")
    assert "watched file changed" in notebook.reminder()
    assert notebook.reminder() is None
    assert notebook.tool(args)[0]
    assert notebook.reminder() is None
    assert not notebook.tool({**args, "blocked_by": ["missing"]})[0]
    assert notebook.tool({"action": "list", "id": "handoff"})[0]
    assert goalnotes.Notebook(tmp_path, "other-goal", tmp_path).load() == {}
