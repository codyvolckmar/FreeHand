#!/usr/bin/env python3
"""Build the freehand-local npm tarball from this checkout's Python wheel."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


MEMORY_REPO = "https://github.com/robit-man/neural-commits-bridge.git"
MEMORY_TAG = "v0.1.0"
MEMORY_COMMIT = "994ac07dcaba5c00780fd48d4b0734464f052295"


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=root / "dist")
    out = parser.parse_args().out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as dependency:
        package = Path(tmp)
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(package)], cwd=root, check=True)
        wheel, = package.glob("freehand_ai-*.whl")
        subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", MEMORY_TAG,
                        MEMORY_REPO, dependency], cwd=root, check=True)
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=dependency, text=True).strip()
        if actual != MEMORY_COMMIT:
            raise RuntimeError("The pinned Neural Commits source revision differs.")
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(package)], cwd=dependency, check=True)
        adapter, = package.glob("neural_commits_bridge-*.whl")
        manifest = {"name": "freehand-local", "version": wheel.name.split("-")[1], "license": "MIT",
                    "description": "Freehand coding agent with Ollama as the default",
                    "bin": {"freehand": "freehand"}, "os": ["darwin", "linux"],
                    "engines": {"node": ">=18"}, "dependencies": {"tar": "7.5.24"},
                    "files": ["freehand", "provision-uv.js", wheel.name, adapter.name, "THIRD_PARTY_NOTICES.md"]}
        (package / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        for filename in ("freehand", "provision-uv.js", "README.md"):
            shutil.copy2(root / "npm" / filename, package / filename)
        for filename in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            shutil.copy2(root / filename, package / filename)
        subprocess.run(["npm", "pack", "--pack-destination", str(out)], cwd=package, check=True)


if __name__ == "__main__":
    main()
