"""The one-stop installer orchestrator: syntax and a safe dry run."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "softwares" / "bin" / "magnolia-install"


def test_script_is_executable_and_parses():
    assert SCRIPT.is_file()
    assert SCRIPT.stat().st_mode & 0o111
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_help_lists_the_steps():
    result = subprocess.run([str(SCRIPT), "--help"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    for step in ("preflight", "core", "runtime", "signin", "model", "desktop", "autostart", "launch"):
        assert step in result.stdout


def test_dry_run_prints_the_plan_and_changes_nothing():
    result = subprocess.run(
        [str(SCRIPT), "--dry-run", "--project", "demo_project"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "Magnolia one-stop installer" in out
    assert "demo_project" in out
    assert "[dry-run]" in out
    assert "Dry run complete. Nothing changed." in out


def test_unknown_option_fails():
    result = subprocess.run([str(SCRIPT), "--bogus"], capture_output=True, text=True)
    assert result.returncode == 1
    assert "unknown option" in result.stderr


def test_project_needs_a_valid_value():
    for args in (["--project"], ["--project", ""], ["--project", "-x"], ["--project", "/abs"],
                 ["--project", ".."], ["--project", "a/b"], ["--project", "a b"],
                 ["--project", "ab\ncd"], ["--project", "ab\n"]):
        result = subprocess.run([str(SCRIPT), *args], capture_output=True, text=True)
        assert result.returncode == 1, args
        assert "--project must match" in result.stderr
