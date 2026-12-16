"""Regression tests for shell helpers that are hard to reach from Python.

Each function is extracted from the shipped script and run under bash, so the
test uses the real definition rather than a copy.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "softwares" / "bin" / "magnolia-desktop"
AUTOSTART = ROOT / "softwares" / "bin" / "magnolia-autostart"
NODE = ROOT / "softwares" / "bin" / "magnolia-node"
DESKTOP_APP = ROOT / "softwares" / "bin" / "magnolia-desktop-app"
DESKTOP_PLUGIN_INSTALL = ROOT / "desktop_plugin" / "scripts" / "install-magnolia-desktop.sh"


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


def test_help_prints_only_the_comment_header():
    """A growing header must not spill shell code into --help."""
    install = ROOT / "softwares" / "bin" / "magnolia-install"
    for script in (AUTOSTART, install, NODE, DESKTOP_APP):
        result = subprocess.run([str(script), "--help"], capture_output=True, text=True)
        assert result.returncode == 0, script
        assert "Magnolia" in result.stdout, script
        assert "set -euo pipefail" not in result.stdout, script
        assert ";;" not in result.stdout, script


def test_desktop_app_wrapper_quotes_the_target_path(tmp_path):
    """A path with quote, $ and space must be data in the wrapper, not code."""
    fn = _function(DESKTOP_APP, "write_wrapper")
    target_dir = tmp_path / "weird ' $dir"
    target_dir.mkdir()
    target = target_dir / "run me.sh"
    target.write_text('#!/bin/sh\necho "wrapper-ok $1"\n', encoding="utf-8")
    target.chmod(0o755)
    log = "log() { :; }"
    body = "\n".join(
        [
            log,
            f'BIN_DIR="{tmp_path}/bin"',
            f'WRAPPER="$BIN_DIR/opencode-desktop"',
            fn,
            f"write_wrapper {shlex.quote(str(target))}",
            '"$WRAPPER" hello',
        ]
    )
    result = _bash(body)
    assert result.returncode == 0, result.stderr
    assert "wrapper-ok hello" in result.stdout


def test_node_and_desktop_app_reject_bad_inputs(tmp_path):
    """Paths, versions and asset names reach rm -rf, tar and URLs."""
    node_dir = str(tmp_path / "node")
    app_dir = str(tmp_path / "app")
    cases = (
        ([str(NODE), "--version", "1.2"], {"MAGNOLIA_NODE_DIR": node_dir}, "--version"),
        ([str(NODE), "check"], {"MAGNOLIA_NODE_DIR": "/"}, "filesystem root"),
        ([str(NODE), "check"], {"MAGNOLIA_NODE_DIR": "relative"}, "absolute path"),
        ([str(DESKTOP_APP), "--version", "../../x"],
         {"MAGNOLIA_DESKTOP_APP_DIR": app_dir}, "--version"),
        ([str(DESKTOP_APP), "--asset", "a/b"],
         {"MAGNOLIA_DESKTOP_APP_DIR": app_dir}, "--asset"),
        ([str(DESKTOP_APP), "--asset", ".."],
         {"MAGNOLIA_DESKTOP_APP_DIR": app_dir}, "--asset"),
        ([str(DESKTOP_APP), "check"], {"MAGNOLIA_DESKTOP_APP_DIR": "/"}, "filesystem root"),
        ([str(DESKTOP_APP), "check"], {"MAGNOLIA_DESKTOP_APP_DIR": "relative"}, "absolute path"),
    )
    for args, env, needle in cases:
        result = subprocess.run(
            args, capture_output=True, text=True, env={**os.environ, **env}
        )
        assert result.returncode == 1, args
        assert needle in result.stderr, (args, result.stderr)


def test_wsl_detection_uses_real_signals_not_proc_version():
    """Docker on WSL2 sees 'microsoft' in /proc/version but has no Windows."""
    for path in (DESKTOP, AUTOSTART, DESKTOP_APP, DESKTOP_PLUGIN_INSTALL):
        text = path.read_text(encoding="utf-8")
        assert "grep -qi microsoft /proc/version" not in text, path
        assert "WSLInterop-late" in text, path
    for path in (DESKTOP_APP, DESKTOP_PLUGIN_INSTALL):
        fn = _function(path, "is_wsl")
        result = subprocess.run(
            ["bash", "-c", fn + "\nWSL_DISTRO_NAME=Ubuntu is_wsl"],
            capture_output=True,
            text=True,
            env={k: v for k, v in os.environ.items()
                 if k not in ("WSL_DISTRO_NAME", "WSL_INTEROP")},
        )
        assert result.returncode == 0, (path, result.stderr)


def test_autostart_rejects_values_that_reach_the_boot_service():
    """--project and --repo-root are written into ExecStart/plist verbatim."""
    for args, needle in (
        (["install", "--project", "..", "--dry-run"], "--project must match"),
        (["install", "--project", "a\nb", "--dry-run"], "--project must match"),
        (["install", "--repo-root", "", "--dry-run"], "--repo-root must not be empty"),
    ):
        result = subprocess.run([str(AUTOSTART), *args], capture_output=True, text=True)
        assert result.returncode == 1, args
        assert needle in result.stderr, (args, result.stderr)


def _shell_scripts() -> list[Path]:
    candidates = [ROOT.parent / "install.sh"]
    candidates += sorted((ROOT / "softwares" / "bin").iterdir())
    candidates += sorted((ROOT / "desktop_plugin" / "scripts").glob("*.sh"))
    scripts = []
    for path in candidates:
        if path.is_file():
            first_line = path.read_bytes().split(b"\n", 1)[0]
            if first_line.startswith(b"#!") and first_line.rstrip().endswith(b"sh"):
                scripts.append(path)
    return scripts


def test_no_variable_name_runs_into_a_non_ascii_character():
    """bash 3.2, the system bash of macOS, reads the first byte of a UTF-8
    character as part of the variable name before it: "$NAME…" is then an
    unbound variable, and the script stops. Write "${NAME}…"."""
    scripts = _shell_scripts()
    assert len(scripts) > 5
    pattern = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7F]")
    found = [
        f"{path.relative_to(ROOT.parent)}:{number}: {line.strip()}"
        for path in scripts
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if pattern.search(line)
    ]
    assert not found, "\n".join(found)
