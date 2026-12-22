"""Literal computer use from bash: `freehand computer ACTION ...` takes screenshots and moves the mouse and keyboard
the way a person does (xdotool on X11; scrot, grim or ImageMagick to capture; ImageMagick to scale and draw).

Nothing here is a tool of the model. It runs these commands from bash and views a screenshot the way it views any
image, by adding it to its transcript. Coordinates are screenshot pixels: screenshots are scaled down to at most
SCREENSHOT_EDGE, and every action scales back to the screen. Each action ends with a fresh screenshot whose path and
on-screen text (OCR with positions, when tesseract is there) are printed, so most steps need no image at all."""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

SCREENSHOT_EDGE = 1280          # longest side of a screenshot the model sees
ZOOM_EDGE = 1024                # longest side of a grid's enlarged view
KEEP = 40                       # screenshots kept on disk
TEXT_CHARS = 3000               # of on-screen text printed with a screenshot


class ComputerError(RuntimeError):
    pass


def env() -> dict[str, str]:
    """The environment of the display to use: FREEHAND_DISPLAY (and FREEHAND_XAUTHORITY) aim at another one, such as
    an Xvfb desktop, without moving the person's own pointer."""
    out = dict(os.environ)
    if os.environ.get("FREEHAND_DISPLAY"):
        out["DISPLAY"] = os.environ["FREEHAND_DISPLAY"]
        out.pop("WAYLAND_DISPLAY", None)
    if os.environ.get("FREEHAND_XAUTHORITY"):
        out["XAUTHORITY"] = os.environ["FREEHAND_XAUTHORITY"]
    return out


def available() -> bool:
    e = env()
    return bool(e.get("DISPLAY") or e.get("WAYLAND_DISPLAY"))


def run(*cmd: str, timeout: float = 20.0) -> str:
    if not shutil.which(cmd[0]):
        raise ComputerError(f"{cmd[0]} is not installed (apt install {PACKAGES.get(cmd[0], cmd[0])})")
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env())
    if p.returncode:
        raise ComputerError(f"{cmd[0]} failed: {(p.stderr or p.stdout).strip()[:400]}")
    return p.stdout


PACKAGES = {"convert": "imagemagick", "import": "imagemagick", "identify": "imagemagick", "tesseract": "tesseract-ocr"}


def root() -> Path:
    d = Path(os.environ.get("FREEHAND_SCREENSHOTS") or Path.home() / ".freehand" / "screenshots")
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


# ---- the screen ---------------------------------------------------------------------------------------------------
def capture() -> tuple[Path, tuple[int, int]]:
    """A full-resolution screenshot and the screen's size."""
    path = root() / f"full-{time.time_ns()}.png"
    e = env()
    if e.get("WAYLAND_DISPLAY") and shutil.which("grim"):
        run("grim", str(path))
    elif shutil.which("scrot"):
        run("scrot", "-o", str(path))
    else:
        run("import", "-window", "root", str(path))
    os.chmod(path, 0o600)
    w, h = run("identify", "-format", "%w %h", str(path)).split()
    return path, (int(w), int(h))


def scale_of(size: tuple[int, int]) -> float:
    return min(1.0, SCREENSHOT_EDGE / max(size))


def screen_size() -> tuple[int, int]:
    w, h = run("xdotool", "getdisplaygeometry").split()
    return int(w), int(h)


def pointer() -> tuple[int, int]:
    found = dict(re.findall(r"(\w+):(\d+)", run("xdotool", "getmouselocation")))
    return int(found["x"]), int(found["y"])


def to_screen(x: float, y: float) -> tuple[int, int]:
    s = scale_of(screen_size())
    return round(x / s), round(y / s)


def tidy() -> None:
    shots = sorted(root().glob("*.png"), key=lambda p: p.stat().st_mtime)
    for old in shots[:-KEEP]:
        old.unlink(missing_ok=True)


def screenshot(with_text: bool = True) -> str:
    """Capture, scale, mark the pointer (a magenta ring) and describe: the lines printed after every action."""
    full, size = capture()
    s = scale_of(size)
    w, h = round(size[0] * s), round(size[1] * s)
    px, py = (round(c * s) for c in pointer())
    shot = root() / f"screen-{time.strftime('%H%M%S')}-{time.time_ns() % 10**6:06d}.png"
    run("convert", str(full), "-resize", f"{w}x{h}!", "-fill", "none", "-stroke", "magenta", "-strokewidth", "2",
        "-draw", f"circle {px},{py} {px + 9},{py}", "-draw", f"line {px - 14},{py} {px + 14},{py}",
        "-draw", f"line {px},{py - 14} {px},{py + 14}", str(shot))
    os.chmod(shot, 0o600)
    lines = [f"screenshot {shot} {w}x{h} (screen {size[0]}x{size[1]}; coordinates are screenshot pixels)",
             f"pointer {px},{py}"]
    if with_text and shutil.which("tesseract"):
        text, used = [], 0
        for words in ocr(full):
            line = " ".join(t for t, *_ in words)
            if sum(c.isalnum() for c in line) < 3:
                continue
            x, y = centre(words, s)
            row = f"  {x},{y}: {line}"
            used += len(row)
            if used > TEXT_CHARS:
                text.append("  … (more: `find TEXT` locates anything else)")
                break
            text.append(row)
        if text:
            lines.append("text on screen (x,y is the centre of each line):")
            lines += text
    full.unlink(missing_ok=True)
    tidy()
    return "\n".join(lines)


# ---- reading the screen -------------------------------------------------------------------------------------------
def ocr(image: Path) -> list[list[tuple[str, int, int, int, int]]]:
    """Lines of words read from *image*: (text, left, top, width, height) in its pixels."""
    # auto layout (psm 3) reads short words at the end of a line that sparse text mode (psm 11) drops
    out = run("tesseract", str(image), "stdout", "--psm", "3", "tsv", timeout=60)
    lines: dict[tuple[str, ...], list[tuple[str, int, int, int, int]]] = {}
    for row in out.splitlines()[1:]:
        f = row.split("\t")
        if len(f) == 12 and f[11].strip() and float(f[10]) > 30:
            lines.setdefault(tuple(f[2:5]), []).append((f[11].strip(), *map(int, f[6:10])))
    return [sorted(ws, key=lambda w: w[1]) for ws in lines.values()]


def centre(words: list[tuple[str, int, int, int, int]], s: float) -> tuple[int, int]:
    left, top = min(w[1] for w in words), min(w[2] for w in words)
    right, bottom = max(w[1] + w[3] for w in words), max(w[2] + w[4] for w in words)
    return round((left + right) / 2 * s), round((top + bottom) / 2 * s)


def norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


def close_reading(got: str, want: str) -> bool:
    """*got* reads as *want* with a few letters misread: word by word, each word mostly the same, and the very
    same digits (Page 2 is never Page 3)."""
    a, b = got.split(), want.split()
    return (len(a) == len(b) and re.findall(r"\d", got) == re.findall(r"\d", want)
            and all(difflib.SequenceMatcher(None, x, y).ratio() >= 0.75 for x, y in zip(a, b)))


def find(query: str) -> str:
    """Click points of *query* on screen: exact runs of words first, then close readings (OCR misreads letters,
    never numbers: a close match must have the same digits)."""
    full, size = capture()
    s, want = scale_of(size), norm(query)
    exact: list[tuple[int, int, str]] = []
    close: list[tuple[int, int, str]] = []
    try:
        n = len(want.split())
        for words in ocr(full):
            names = [norm(t) for t, *_ in words]
            for i in range(len(words)):
                # spans of the query's own length (a word OCR splits in two, or joins with the next, one more or less)
                for j in range(i + max(n - 1, 1), min(len(words), i + n + 1) + 1):
                    got = " ".join(x for x in names[i:j] if x)
                    if not got or not names[i] or not names[j - 1]:
                        continue
                    same = got.replace(" ", "") == want.replace(" ", "")      # split or joined words
                    if same or close_reading(got, want):
                        x, y = centre(words[i:j], s)
                        (exact if same else close).append((x, y, " ".join(t for t, *_ in words[i:j])))
    finally:
        full.unlink(missing_ok=True)
    seen, out = set(), []
    for x, y, text in exact + close:
        if all(abs(x - a) > 6 or abs(y - b) > 6 for a, b in seen):
            seen.add((x, y))
            out.append(f"  {x},{y}: {text}" + ("" if (x, y, text) in exact else "  (approximate reading)"))
    return (f"{len(out)} match(es) for {query!r} (click points in screenshot pixels):\n" + "\n".join(out[:12])
            if out else f"no text like {query!r} on screen; scroll, or look at the screenshot")


def grid(cells: str, divisions: int) -> str:
    """Zoom into a region by numbered cells (1 is top left, row by row): `grid` shows the whole screen divided,
    `grid 5` enlarges cell 5 divided again, `grid 5 2` goes one level deeper. Prints each cell's click point."""
    full, size = capture()
    s = scale_of(size)
    x0, y0, w, h = 0.0, 0.0, float(size[0]), float(size[1])
    for c in cells:
        i = int(c) - 1
        if not 0 <= i < divisions * divisions:
            raise ComputerError(f"cell {c} does not exist in a {divisions}x{divisions} grid")
        w, h = w / divisions, h / divisions
        x0, y0 = x0 + (i % divisions) * w, y0 + (i // divisions) * h
    z = ZOOM_EDGE / max(w, h)
    zw, zh = round(w * z), round(h * z)
    view = root() / f"grid-{time.strftime('%H%M%S')}-{time.time_ns() % 10**6:06d}.png"
    draw = []
    for k in range(1, divisions):
        draw += ["-draw", f"line {round(zw * k / divisions)},0 {round(zw * k / divisions)},{zh}",
                 "-draw", f"line 0,{round(zh * k / divisions)} {zw},{round(zh * k / divisions)}"]
    labels, points = [], []
    for i in range(divisions * divisions):
        cx, cy = (i % divisions + 0.5) / divisions, (i // divisions + 0.5) / divisions
        labels += ["-annotate", f"+{round(cx * zw) - 8}+{round(cy * zh) + 10}", str(i + 1)]
        points.append(f"  {i + 1}: {round((x0 + cx * w) * s)},{round((y0 + cy * h) * s)}")
    run("convert", str(full), "-crop", f"{round(w)}x{round(h)}+{round(x0)}+{round(y0)}", "+repage",
        "-resize", f"{zw}x{zh}!", "-stroke", "magenta", "-strokewidth", "2", *draw, "-stroke", "none",
        "-fill", "magenta", "-pointsize", "30", *labels, str(view))
    os.chmod(view, 0o600)
    full.unlink(missing_ok=True)
    tidy()
    where = f"cells {cells}" if cells else "the whole screen"
    return (f"grid {view} {zw}x{zh}: {where} enlarged {z / s:.1f}x and divided {divisions}x{divisions}\n"
            "click points of its cells (screenshot pixels):\n" + "\n".join(points))


# ---- seeing -------------------------------------------------------------------------------------------------------
def newest() -> Path | None:
    shots = sorted(list(root().glob("screen-*.png")) + list(root().glob("grid-*.png")), key=lambda f: f.stat().st_mtime)
    return shots[-1] if shots else None


def view(path: Path | None) -> str:
    """Put an image (the newest screenshot or grid by default) into the session's transcript as a message of its
    own, in the session's API format: the edit the prompt describes for viewing an image, done in one command. The
    model sees it on its next step and can take it out again like anything else in its context."""
    import json

    from freehand.runtime import providers
    from freehand.runtime.agent import image_part
    session = os.environ.get("FREEHAND_SESSION")
    if not session or not (Path(session) / "transcript.json").is_file():
        raise ComputerError("view works inside a Freehand session (FREEHAND_SESSION names it)")
    screenshot = path is None
    path = path or newest()
    if path is None or not path.is_file():
        raise ComputerError("no image to view: provide a file or run `screenshot` first")
    data = path.read_bytes()
    part = image_part(data)
    if part is None:
        raise ComputerError(f"{path} is not a PNG, JPEG, GIF or WebP image")
    if screenshot and shutil.which("convert"):
        # the transcript is sent again with every request: a JPEG of a screen is about a fifth of the PNG and as
        # legible
        small = subprocess.run(["convert", str(path), "-quality", "85", "jpg:-"], capture_output=True, timeout=30)
        if small.returncode == 0 and (compressed := image_part(small.stdout)):
            part = compressed
    transcript, config = Path(session) / "transcript.json", Path(session) / "config.json"
    cfg = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    item = providers.get(cfg.get("provider")).user([
        {"type": "input_text", "text": f"[image {path.name}, viewed with freehand computer view]"}, part])
    doc = json.loads(transcript.read_text(encoding="utf-8"))
    doc["items"].append(item)
    tmp = transcript.with_suffix(".json.view")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, transcript)
    return f"viewing {path}: the image is in your context from your next step"


# ---- acting -------------------------------------------------------------------------------------------------------
BUTTONS = {"left": "1", "middle": "2", "right": "3"}
WHEEL = {"up": "4", "down": "5", "left": "6", "right": "7"}


def act(a: argparse.Namespace) -> None:
    x = lambda v: str(v)                                     # noqa: E731
    if a.action in ("click", "move"):
        sx, sy = to_screen(a.x, a.y)
        run("xdotool", "mousemove", "--sync", x(sx), x(sy))
        if a.action == "click":
            run("xdotool", "click", "--repeat", x(a.count), "--delay", "80", BUTTONS[a.button])
    elif a.action == "drag":
        (sx, sy), (ex, ey) = to_screen(a.x, a.y), to_screen(a.x2, a.y2)
        run("xdotool", "mousemove", "--sync", x(sx), x(sy), "mousedown", "1", "sleep", "0.1",
            "mousemove", "--sync", x(ex), x(ey), "sleep", "0.1", "mouseup", "1")
    elif a.action == "type":
        run("xdotool", "type", "--delay", "12", "--", a.text, timeout=120)
    elif a.action == "key":
        run("xdotool", "key", "--delay", "40", "--", *a.keys)
    elif a.action == "scroll":
        if a.at:
            sx, sy = to_screen(*a.at)
            run("xdotool", "mousemove", "--sync", x(sx), x(sy))
        run("xdotool", "click", "--repeat", x(a.amount), "--delay", "30", WHEEL[a.direction])
    elif a.action == "wait":
        time.sleep(min(a.seconds, 60))


def parser(prog: str = "freehand computer") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description=__doc__.split("\n\n")[0])
    p.add_argument("--no-shot", action="store_true", help="skip the screenshot after the action (chain with &&)")
    p.add_argument("--no-text", action="store_true", help="screenshot without its on-screen text")
    p.add_argument("--view", action="store_true", help="also view the screenshot (or grid) it takes as an image")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("screenshot", help="what is on screen now")
    for name, more in (("click", "click X Y (--button right, --count 2 for a double click)"),
                       ("move", "move the pointer to X Y")):
        c = sub.add_parser(name, help=more)
        c.add_argument("x", type=float)
        c.add_argument("y", type=float)
        if name == "click":
            c.add_argument("--button", choices=list(BUTTONS), default="left")
            c.add_argument("--count", type=int, default=1)
    d = sub.add_parser("drag", help="press at X Y, move to X2 Y2, release")
    for n in ("x", "y", "x2", "y2"):
        d.add_argument(n, type=float)
    sub.add_parser("type", help="type TEXT as keystrokes").add_argument("text")
    sub.add_parser("key", help="press keys or chords in order: key ctrl+l, key Return, key ctrl+shift+t") \
        .add_argument("keys", nargs="+")
    s = sub.add_parser("scroll", help="scroll up/down/left/right N notches, at X Y if given")
    s.add_argument("direction", choices=list(WHEEL))
    s.add_argument("amount", type=int, nargs="?", default=5)
    s.add_argument("--at", type=float, nargs=2, metavar=("X", "Y"))
    sub.add_parser("find", help="click points of visible text (OCR)").add_argument("text")
    g = sub.add_parser("grid", help="zoom into numbered cells to aim precisely: grid, grid 5, grid 52")
    g.add_argument("cells", nargs="?", default="")
    g.add_argument("--divisions", type=int, choices=(2, 3), default=3)
    sub.add_parser("wait", help="wait SECONDS, then look").add_argument("seconds", type=float)
    sub.add_parser("view", help="view a local image or the newest screenshot on your next step") \
        .add_argument("path", nargs="?", type=Path)
    return p


def main(argv: list[str], prog: str = "freehand computer") -> int:
    flags = [f for f in argv if f in ("--no-shot", "--no-text", "--view")]   # anywhere: before or after the action
    a = parser(prog).parse_args(flags + [f for f in argv if f not in flags])
    try:
        if a.action != "view" and not available():
            raise ComputerError("no display: set DISPLAY (or FREEHAND_DISPLAY for another one)")
        if a.action == "find":
            print(find(a.text))
        elif a.action == "view":
            print(view(a.path))
        elif a.action == "grid":
            print(grid(a.cells, a.divisions))
            if a.view:
                print(view(None))
        else:
            act(a)
            if a.action == "screenshot" or not a.no_shot:
                if a.action != "screenshot":
                    time.sleep(0.25)                         # let the screen answer the input before looking
                print(screenshot(not a.no_text))
                if a.view:
                    print(view(None))
    except (ComputerError, subprocess.TimeoutExpired) as exc:
        print(f"computer: {exc}")
        return 1
    return 0


def note(command: str) -> str:
    """What a session's first message (or /computer later) tells the model."""
    return ("<computer>\nComputer use is on: you can work this machine's screen from bash the way a person does. "
            f"`{command} screenshot` shows the screen; `click X Y`, `type TEXT`, `key ctrl+l`, `scroll down 5`, "
            "`drag X1 Y1 X2 Y2` act and then take a fresh screenshot; `find TEXT` gives click points of visible "
            "text; `grid [CELLS]` enlarges numbered cells to aim precisely. Every screenshot prints its path, the "
            "pointer and the text on screen with positions; when the text is not enough, `view` (or `--view` on any "
            "action) puts the newest screenshot into your context as an image. "
            f"Coordinates are screenshot pixels. `{command} --help` lists everything.\n</computer>")
