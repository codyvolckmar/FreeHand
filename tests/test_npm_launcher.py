"""Exercise the npm command with and without a preinstalled uv."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def executable(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body)
    path.chmod(0o755)


@pytest.mark.parametrize("installed", ["compatible", "missing", "obsolete"])
def test_npm_launcher_provisions_uv_if_needed(tmp_path, installed):
    prefix = tmp_path / "prefix with spaces"
    package = prefix / "lib" / "node_modules" / "freehand-local"
    package.mkdir(parents=True)
    shutil.copy2(ROOT / "npm/freehand", package / "freehand")
    wheel = package / "freehand_ai-0.1.21-py3-none-any.whl"
    adapter = package / "neural_commits_bridge-0.1.0-py3-none-any.whl"
    wheel.touch()
    adapter.touch()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    provisioned = tmp_path / "provisioned uv"
    provisioned.mkdir()
    args = tmp_path / "args"
    calls = tmp_path / "provisioned"
    script = ('if [ "$*" = "tool run --help" ]; then echo "--isolated"; exit; fi\n'
              'printf "%s\\n" "$FREEHAND_NPM_INSTALL" "$FREEHAND_NPM_PREFIX" "$FREEHAND_OPERATOR_PATH" "$@" > "$TEST_ARGS"\n')
    executable(provisioned / "uv", script)
    if installed == "compatible":
        executable(bin_dir / "uv", script)
    elif installed == "obsolete":
        executable(bin_dir / "uv", 'echo "old uv"\n')
    executable(bin_dir / "node", 'touch "$TEST_CALLS"\nprintf "%s\\n" "$TEST_UV"\n')
    for name in ("dirname", "readlink", "grep", "touch"):
        (bin_dir / name).symlink_to(shutil.which(name))
    command = bin_dir / "freehand"
    command.symlink_to(package / "freehand")
    env = {**os.environ, "PATH": str(bin_dir), "TEST_ARGS": str(args),
           "TEST_CALLS": str(calls), "TEST_UV": str(provisioned / "uv")}
    subprocess.run([str(command), "--model", "model with spaces"], check=True, env=env)
    assert calls.exists() == (installed != "compatible")
    assert args.read_text().splitlines() == [
        "1", str(prefix), str(bin_dir) if installed == "compatible" else f"{provisioned}:{bin_dir}",
        "tool", "run", "--isolated", "--python", "3.12",
        "--from", str(wheel), "--with", str(adapter), "python", "-m", "freehand", "--model", "model with spaces",
    ]


def test_uv_platform_selection():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the npm release")
    script = """
const {candidates} = require('./npm/provision-uv.js');
const cases = [['linux','x64','2.36',0,'LE'], ['linux','arm64',null,0,'LE'],
    ['darwin','arm64',null,0,'LE'], ['linux','arm','2.31',7,'LE'],
    ['linux','ppc64',null,0,'BE'], ['win32','x64',null,0,'LE']];
console.log(JSON.stringify(cases.map(c => candidates(...c))));
"""
    output = subprocess.check_output([node, "-e", script], cwd=ROOT, text=True)
    assert json.loads(output) == [
        ["x86_64-unknown-linux-gnu", "x86_64-unknown-linux-musl"],
        ["aarch64-unknown-linux-musl", "aarch64-unknown-linux-gnu"],
        ["aarch64-apple-darwin"],
        ["armv7-unknown-linux-gnueabihf", "armv7-unknown-linux-musleabihf"],
        [], [],
    ]
