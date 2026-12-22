"""Computer use from bash: coordinates, reading the screen, the grid, and how a session is told about it."""
from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from fakes import say
from freehand import computer, session
from repl_driver import wait_until
from test_tui_fixes import started


def test_coordinates_are_screenshot_pixels_scaled_back_to_the_screen():
    with mock.patch.object(computer, "screen_size", return_value=(2560, 1440)):
        assert computer.to_screen(640, 360) == (1280, 720)
    with mock.patch.object(computer, "screen_size", return_value=(1024, 768)):   # small screens are not enlarged
        assert computer.to_screen(100, 50) == (100, 50)


LINES = [[("Page", 10, 10, 40, 20), ("1", 54, 10, 8, 20), ("|", 66, 10, 4, 20), ("Page", 74, 10, 40, 20),
          ("3", 118, 10, 8, 20)],
         [("Harbor", 400, 600, 120, 40), ("Lights", 530, 600, 110, 40)],
         [("Pagg", 400, 900, 40, 20), ("3", 444, 900, 8, 20)], [("Page", 400, 1000, 40, 20), ("2", 444, 1000, 8, 20)]]


def found(query):
    with mock.patch.object(computer, "capture", return_value=(Path("/nonexistent.png"), (2560, 1440))), \
            mock.patch.object(computer, "ocr", return_value=LINES):
        return computer.find(query)


def test_find_gives_click_points_of_the_words_asked_for_and_never_another_number():
    out = found("page 3")
    assert "2 match(es)" in out
    assert "  50,10: Page 3\n" in out                                       # the words alone, halved to screenshot
    assert "213,455: Pagg 3  (approximate reading)" in out                  # a misread letter
    assert "Page 2" not in out and "Page 1" not in out                       # never a different number
    assert "  260,310: Harbor Lights" in found("Harbor Lights")
    assert found("Page 4").startswith("no text like")
    assert not computer.close_reading("harbor river", "harbor archive")


def test_grid_cells_name_click_points_on_the_screenshot():
    runs = []
    with mock.patch.object(computer, "capture", return_value=(Path("/nonexistent.png"), (2560, 1440))), \
            mock.patch.object(computer, "run", side_effect=lambda *a, **k: runs.append(a) or ""), \
            mock.patch.object(computer.os, "chmod"):
        out = computer.grid("5", 3)
        assert "\n  5: 640,360" in out                                      # cell 5 of cell 5: the centre
        assert "\n  1: 498,280" in out and "enlarged 2.4x" in out
        with pytest.raises(computer.ComputerError):
            computer.grid("0", 3)
    assert any("-crop" in a and "853x480+853+480" in a for a in runs)        # the middle ninth of the screen


def test_flags_go_before_or_after_the_action(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(computer, "available", lambda: True)
    monkeypatch.setattr(computer, "act", lambda a: seen.append((a.action, getattr(a, "direction", None), getattr(a, "amount", None), a.no_text)))
    monkeypatch.setattr(computer, "screenshot", lambda with_text: f"shot text={with_text}")
    monkeypatch.setattr(computer.time, "sleep", lambda s: None)
    assert computer.main(["scroll", "down", "3", "--no-text"]) == 0
    assert seen == [("scroll", "down", 3, True)] and capsys.readouterr().out.strip() == "shot text=False"
    assert computer.main(["--no-shot", "key", "ctrl+l"]) == 0 and capsys.readouterr().out == ""


def test_without_a_display_it_says_so(monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("FREEHAND_DISPLAY", raising=False)
    assert computer.main(["screenshot"]) == 1 and "no display" in capsys.readouterr().out


def test_a_session_is_told_only_once_computer_use_is_turned_on(tmp_path, monkeypatch):
    monkeypatch.setattr(computer, "available", lambda: True)
    monkeypatch.delenv("FREEHAND_COMPUTER", raising=False)
    assert "<computer>" not in session.context_block(tmp_path)
    monkeypatch.setenv("FREEHAND_COMPUTER", "1")                              # freehand --computer
    assert "computer screenshot`" in session.context_block(tmp_path)


def test_slash_computer_turns_it_on_in_a_running_session_and_tells_the_model(tmp_path, monkeypatch):
    monkeypatch.setattr(computer, "available", lambda: True)
    monkeypatch.delenv("FREEHAND_COMPUTER", raising=False)
    srv, drv = started(tmp_path, [[say("hi")], [say("ok")]])
    try:
        drv.turn("hello")
        drv.send("/computer\r")
        wait_until(lambda: session.load_settings().get("computer") is True, what="the setting")
        assert any("<computer>" in n for n in drv.app.agent.notes)
        drv.send("/computer\r")
        wait_until(lambda: session.load_settings().get("computer") is False, what="off again")
        assert "computer use off" in drv.app.agent.notes[-1]
        drv.quit()
    finally:
        srv.close()
        monkeypatch.delenv("FREEHAND_COMPUTER", raising=False)


PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


@pytest.mark.parametrize("provider, kind", [("openai-chat", "image_url"), ("openai-responses", "input_image"),
                                            ("anthropic", "image")])
def test_view_puts_the_newest_screenshot_into_the_transcript_in_the_sessions_format(tmp_path, monkeypatch,
                                                                                   provider, kind):
    import json
    shots = tmp_path / "shots"
    shots.mkdir()
    (shots / "screen-1.png").write_bytes(PNG)
    monkeypatch.setenv("FREEHAND_SCREENSHOTS", str(shots))
    monkeypatch.setenv("FREEHAND_SESSION", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"provider": provider}))
    (tmp_path / "transcript.json").write_text(json.dumps({"items": [{"role": "user", "content": "hi"}]}))
    assert "viewing" in computer.view(None)
    items = json.loads((tmp_path / "transcript.json").read_text())["items"]
    assert len(items) == 2 and items[0]["content"] == "hi" and items[1]["role"] == "user"
    assert [p["type"] for p in items[1]["content"]][-1] == kind
    monkeypatch.delenv("FREEHAND_SESSION")
    with pytest.raises(computer.ComputerError):
        computer.view(None)


def test_view_accepts_local_jpeg_without_display(tmp_path, monkeypatch, capsys):
    import json

    monkeypatch.setattr(computer, "available", lambda: False)
    monkeypatch.setenv("FREEHAND_SESSION", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"provider": "openai-chat"}))
    transcript = tmp_path / "transcript.json"
    transcript.write_text('{"items": []}')
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"\xff\xd8\xffsynthetic")
    assert computer.main(["view", str(photo)]) == 0
    assert "next step" in capsys.readouterr().out
    part = json.loads(transcript.read_text())["items"][0]["content"][-1]
    assert part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/jpeg;base64,")
