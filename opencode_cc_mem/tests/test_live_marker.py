"""M0: the live marker must never hide a live test silently."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = """
from tests.live.helpers import require_live

require_live()


def test_live_probe():
    assert True
"""


def run_probe(tmp_path: Path, *, live: bool) -> subprocess.CompletedProcess:
    test_file = tmp_path / "test_live_probe.py"
    test_file.write_text(PROBE, encoding="utf-8")
    env = dict(os.environ)
    env.pop("MAGNOLIA_LIVE", None)
    if live:
        env["MAGNOLIA_LIVE"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(test_file),
            "-q",
            "-p",
            "no:cacheprovider",
            "-rs",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_live_tests_do_not_skip_when_live_is_requested(tmp_path):
    result = run_probe(tmp_path, live=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout, result.stdout
    assert "skipped" not in result.stdout.lower(), result.stdout


def test_live_tests_skip_with_a_reason_when_live_is_not_requested(tmp_path):
    result = run_probe(tmp_path, live=False)
    # pytest exits 5 (E_NO_TESTS) when the only test was skipped at module level.
    assert result.returncode in (0, 5), result.stdout + result.stderr
    assert "1 skipped" in result.stdout, result.stdout
    assert "MAGNOLIA_LIVE=1" in result.stdout, result.stdout
