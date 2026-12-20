"""Updates of the freehand-local npm package: ask the registry for its newest version and install it with npm.

A session checks at most once a day in the background (the answer is kept in $FREEHAND_HOME/update.json) and, unless
`"auto_update": false`, installs a newer release itself; the running session stays as it is and the next launch
runs the new one. /update and `freehand update` check now."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable

from freehand import __version__, session
from freehand.runtime import auth

PACKAGE = "freehand-local"
DAY_S = 24 * 3600


def registry() -> str:
    return (os.environ.get("FREEHAND_NPM_REGISTRY") or "https://registry.npmjs.org").rstrip("/")


def from_npm() -> bool:
    """This Freehand was started by the npm package's launcher."""
    return os.environ.get("FREEHAND_NPM_INSTALL") == "1"


def parse(version: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", version.strip())
    return tuple(int(p) for p in m.groups()) if m else None


def newer(candidate: str | None, current: str = __version__) -> bool:
    a, b = parse(candidate or ""), parse(current)
    return a is not None and b is not None and a > b


def latest(timeout: float = 5.0) -> str:
    """The version npm installs as freehand-local@latest. Raises OSError or ValueError when it cannot be read."""
    req = urllib.request.Request(f"{registry()}/{PACKAGE}/latest", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310  (the registry's https URL)
        version = json.loads(resp.read().decode())["version"]
    if parse(str(version)) is None:
        raise ValueError(f"the registry gave an unexpected version: {version!r}")
    return str(version)


def state_path() -> Path:
    return auth.home() / "update.json"


def read_state() -> dict:
    try:
        data = json.loads(state_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(**values: object) -> None:
    data = {**read_state(), **values}
    session._atomic_write_json(state_path(), data)


def install_command(version: str) -> list[str]:
    command = ["npm", "install", "-g"]
    prefix = os.environ.get("FREEHAND_NPM_PREFIX")
    if prefix:
        command += ["--prefix", prefix]
    return command + [f"{PACKAGE}@{version}"]


def install(version: str, timeout: float = 600) -> tuple[bool, str]:
    """Run npm; (installed, what npm said last)."""
    cmd = install_command(version)
    if not shutil.which(cmd[0]):
        return False, "npm is not on PATH"
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    said = (done.stderr.strip() or done.stdout.strip()).splitlines()
    return done.returncode == 0, (said[-1] if said else f"exit {done.returncode}")


def update_now() -> tuple[int, str]:
    """/update and `freehand update` from an npm install: (exit code, what happened)."""
    try:
        version = latest()
    except (OSError, ValueError) as exc:
        return 1, f"Could not ask npm for the newest {PACKAGE}: {exc}"
    write_state(checked=time.time(), latest=version)
    if not newer(version):
        return 0, f"Freehand {__version__} is the newest {PACKAGE}."
    ok, said = install(version)
    if not ok:
        return 1, f"{' '.join(install_command(version))} failed: {said}"
    write_state(installed=version)
    return 0, f"Installed {PACKAGE} {version} (this is {__version__}): the next launch runs it."


def update_for_restart() -> tuple[Path | None, str]:
    """Return a launcher only once the installed npm CLI reports a newer version."""
    rc, message = update_now()
    installed = read_state().get("installed")
    if rc or not isinstance(installed, str) or not newer(installed):
        return None, message
    try:
        prefix = os.environ.get("FREEHAND_NPM_PREFIX")
        if not prefix:
            prefix = subprocess.check_output(["npm", "prefix", "-g"], text=True, timeout=10).strip()
        if not prefix or not Path(prefix).is_absolute():
            raise ValueError("npm did not return its installation prefix")
        launcher = Path(prefix) / "bin" / "freehand"
        reported = subprocess.check_output([launcher, "--version"], text=True, timeout=90).strip()
        name, _, version = reported.partition(" ")
        if name != "freehand" or not newer(version) or newer(installed, version):
            raise ValueError(f"the installed launcher reported {reported!r}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return None, f"{message} Could not verify the updated launcher for restart: {exc}"
    return launcher, f"Updated {PACKAGE} to {version}. Restarting this session."


def relaunch(launcher: Path, cwd: Path, args: list[str]) -> None:
    previous = Path.cwd()
    os.chdir(cwd)
    try:
        os.execv(launcher, [str(launcher), *args])
    finally:
        os.chdir(previous)


def auto_update_on(settings: dict) -> bool:
    return settings.get("auto_update", True) is not False and os.environ.get("FREEHAND_NO_UPDATE_CHECK") != "1"


def check_in_background(settings: dict, tell: Callable[[str], None], now: float | None = None) -> None:
    """Run in a thread at the start of an interactive session; tells the user only when there is something new."""
    if not from_npm() or os.environ.get("FREEHAND_NO_UPDATE_CHECK") == "1":
        return
    now = time.time() if now is None else now
    state = read_state()
    version = state.get("latest")
    if now - float(state.get("checked") or 0) >= DAY_S or not isinstance(version, str):
        try:
            version = latest()
        except (OSError, ValueError):
            return                                             # offline: try again next launch
        write_state(checked=now, latest=version)
    if not newer(version):
        return
    if state.get("installed") == version:
        tell(f"{PACKAGE} {version} is installed. /update restarts this session.")
        return
    if not auto_update_on(settings):
        tell(f"{PACKAGE} {version} is out (this is {__version__}): /update installs it.")
        return
    ok, said = install(version)
    if ok:
        write_state(installed=version)
        tell(f"Updated {PACKAGE} to {version}. /update restarts this session.")
    else:
        tell(f"{PACKAGE} {version} is out, but installing it failed ({said}): /update tries again.")
