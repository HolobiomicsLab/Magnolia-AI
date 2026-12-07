"""M1: the launcher scaffolds the front home project without a terminal."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "softwares" / "bin" / "magnolia"
TEMPLATE = ROOT / "opencode.json.template"


def _tree(tmp_path: Path) -> tuple[Path, Path, Path]:
    tree = tmp_path / "tree"
    opencode = tree / "opencode_cc_mem"
    (opencode / "softwares" / "bin").mkdir(parents=True)
    (opencode / ".magnolia").mkdir(parents=True)
    shutil.copy2(LAUNCHER, opencode / "softwares" / "bin" / "magnolia")
    shutil.copy2(TEMPLATE, opencode / "opencode.json.template")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python").symlink_to(sys.executable)
    return tree, opencode, bin_dir


def _run(opencode: Path, bin_dir: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["MAGNOLIA_ALLOW_NONMASTER"] = "1"
    env.pop("MAGNOLIA_PROJECT_DIR", None)
    return subprocess.run(
        ["bash", str(opencode / "softwares" / "bin" / "magnolia"), *args],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        timeout=90,
    )


def _processes_under(root: Path) -> list[str]:
    found: list[str] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if str(root) in raw.decode("utf-8", "replace"):
            found.append(raw.replace(b"\0", b" ").decode("utf-8", "replace"))
    return found


def test_front_project_is_scaffolded_without_a_terminal(tmp_path):
    _, opencode, bin_dir = _tree(tmp_path)
    result = _run(opencode, bin_dir, "--print-env", "front")

    assert result.returncode == 0, result.stdout + result.stderr
    front = opencode / "projects" / "front"
    assert (front / ".magnolia" / "entries").is_dir()
    goal = (front / "GOAL.md").read_text(encoding="utf-8")
    assert "front desk" in goal.lower()
    assert "Create it?" not in result.stderr


def test_other_missing_project_still_fails_without_a_terminal(tmp_path):
    _, opencode, bin_dir = _tree(tmp_path)
    result = _run(opencode, bin_dir, "--print-env", "other")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "no controlling terminal" in result.stderr
    assert not (opencode / "projects" / "other").exists()


def test_print_env_starts_no_daemon(tmp_path):
    _, opencode, bin_dir = _tree(tmp_path)
    before = _processes_under(tmp_path)
    result = _run(opencode, bin_dir, "--print-env", "front")
    after = _processes_under(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "workspace:" in result.stdout
    assert "front" in result.stdout
    assert after == before, after
