"""Regression tests for shell helpers that are hard to reach from Python.

Each function is extracted from the shipped script and run under bash, so the
test uses the real definition rather than a copy.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "softwares" / "bin" / "magnolia-desktop"
AUTOSTART = ROOT / "softwares" / "bin" / "magnolia-autostart"


def _function(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(rf"^{re.escape(name)}\(\) \{{.*?^\}}$", re.M | re.S)
    match = pattern.search(text)
    assert match, f"{name} not found in {path}"
    return match.group(0)


def _bash(body: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + body],
        capture_output=True,
        text=True,
    )


def test_pid_is_listener_requires_the_actual_port_owner():
    """M1: a stale pidfile pid must not pass the reuse check."""
    fn = _function(DESKTOP, "pid_is_listener")
    body = fn + r'''
pid_is_listener 4333 "4333 602"
if pid_is_listener 999 "4333 602"; then exit 1; fi
'''
    result = _bash(body)
    assert result.returncode == 0, result.stderr


def test_xml_escape_survives_bash_52_patsub_replacement():
    """The helper must not rely on ${s//pat/rep}; bash 5.2 changes '&'."""
    fn = _function(AUTOSTART, "xml_escape")
    body = fn + r'''
out="$(xml_escape 'a&b<c>d"e')"
[ "$out" = 'a&amp;b&lt;c&gt;d&quot;e' ]
'''
    result = _bash(body)
    assert result.returncode == 0, result.stderr


def test_clean_value_strips_comment_before_quotes():
    fn = _function(AUTOSTART, "clean_value")
    body = fn + r'''
out="$(clean_value '"abc" # note')"
[ "$out" = "abc" ]
if clean_value '$(cat ~/.key)' >/dev/null 2>&1; then exit 1; fi
'''
    result = _bash(body)
    assert result.returncode == 0, result.stderr
