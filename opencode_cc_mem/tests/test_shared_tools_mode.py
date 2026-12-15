"""Shared multi-project compchem-tools daemon: script mode and launcher wiring."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]  # opencode_cc_mem
DAEMON = ROOT / "softwares" / "bin" / "compchem-tools-daemon.sh"
AGENTS = ROOT / "softwares" / "bin" / "magnolia-agents-daemon"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _load_agents():
    spec = importlib.util.spec_from_file_location(
        "agents_daemon_shared_test", AGENTS,
        loader=SourceFileLoader("agents_daemon_shared_test", str(AGENTS)),
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_agents_daemon_shared_port_and_config_header(tmp_path, monkeypatch):
    mod = _load_agents()
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2", "1")
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    assert mod._tools_port("gui", str(tmp_path)) == 8201

    root = tmp_path / "tree"
    project = root / "opencode_cc_mem" / "projects" / "gui"
    (project / ".magnolia").mkdir(parents=True)
    shutil.copy(ROOT / "opencode.json.template",
                root / "opencode_cc_mem" / "opencode.json.template")
    link = tmp_path / "tree-link"
    link.symlink_to(root)
    real = str(root.resolve())
    override_rule = {"action": "edit", "resource": f"{real}/opencode_cc_mem/rules/magnolia.md",
                     "effect": "allow"}
    (project / ".magnolia" / "model-overrides.json").write_text(json.dumps({
        "permissions": [override_rule, "bad-entry"]
    }), encoding="utf-8")
    mod._render_project_config(str(link), "gui")
    cfg = json.loads((project / "opencode.json").read_text(encoding="utf-8"))
    ct = cfg["mcp"]["servers"]["compchem-tools"]
    assert ct["url"] == "http://127.0.0.1:8201/mcp"
    assert ct["headers"] == {
        "X-Magnolia-Project-Dir": os.path.realpath(str(project)),
    }
    perms = cfg["permissions"]
    assert perms[-1] == override_rule
    assert all(isinstance(p, dict) for p in perms)
    assert {"action": "external_directory", "resource": "*", "effect": "deny"} in perms
    assert {"action": "edit",
            "resource": f"{real}/opencode_cc_mem/rules/*", "effect": "deny"} in perms
    assert {"action": "external_directory",
            "resource": f"{real}/opencode_cc_mem/projects/gui/*", "effect": "allow"} in perms
    assert {"action": "shell", "resource": "*", "effect": "deny"} in perms
    assert "~/repos" not in json.dumps(perms)
    assert str(link) not in json.dumps(perms)


def test_agents_daemon_runner_pins_daemon_port_in_env(tmp_path, monkeypatch):
    mod = _load_agents()
    root = tmp_path / "tree"
    root.mkdir()
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2", "1")
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    monkeypatch.setenv("COMPCHEM_TOOLS_PORT", "9999")
    seen: dict[str, str] = {}

    def fake_once(model, project_dir, env, timeout_s, extra_args, run_log, **kwargs):
        return {"session_id": "ses_1", "final_text": "FINAL ANSWER: ok",
                "all_text": "FINAL ANSWER: ok", "n_tools": 1, "rc": 0,
                "stderr_tail": ""}

    def fake_ensure(root_arg, env):
        seen.update(env)

    monkeypatch.setattr(mod, "_run_once", fake_once)
    monkeypatch.setattr(mod, "_ensure_tools_daemon", fake_ensure)
    out = mod.default_runner("literature", "/tmp/x", str(root), "PROMPT", 60)
    assert out == "FINAL ANSWER: ok"
    assert seen["COMPCHEM_TOOLS_PORT"] == "8201"
    assert seen["MAGNOLIA_OPENCODE_V2"] == "1"


def test_shared_daemon_health_routes_and_owner_guard(tmp_path):
    tree = tmp_path / "tree"
    bin_dir = tree / "opencode_cc_mem" / "softwares" / "bin"
    bin_dir.mkdir(parents=True)
    daemon = bin_dir / "compchem-tools-daemon.sh"
    shutil.copy2(DAEMON, daemon)
    projects = tree / "opencode_cc_mem" / "projects"
    (projects / "gui" / ".magnolia").mkdir(parents=True)
    (projects / "beta").mkdir(parents=True)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    port = _free_port()
    env = {k: v for k, v in os.environ.items()
           if k not in ("MAGNOLIA_PROJECT_DIR", "COMPCHEM_TOOLS_PORT",
                        "MAGNOLIA_TOOLS_SHARED")}
    env.update({
        "MAGNOLIA_PYTHON": sys.executable,
        "PYTHONPATH": os.pathsep.join([
            str(ROOT / "mcp-servers" / "compchem-tools" / "src"),
            str(ROOT / "mcp-servers" / "compchem-memory" / "src"),
        ]),
        "MAGNOLIA_TOOLS_SHARED": "1",
        "MAGNOLIA_OPENCODE_V2": "1",
        "COMPCHEM_TOOLS_PORT": str(port),
        "XDG_RUNTIME_DIR": str(run_dir),
        "MAGNOLIA_DISABLE_BACKGROUND_POLLER": "1",
    })

    def run_daemon(action: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(daemon), action],
            capture_output=True, text=True, env={**env, **extra}, timeout=60,
        )

    try:
        started = run_daemon("start")
        assert started.returncode == 0, started.stderr + started.stdout
        sidecar = run_dir / f"compchem-tools-daemon-{port}.project"
        assert sidecar.read_text().strip() == f"shared:{tree.resolve()}"
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/p/gui/health", timeout=5) as resp:
            assert resp.status == 200
            assert json.loads(resp.read())["project"] == "gui"
        for path in ("/p/nope/health", "/p/beta/health"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5)
            assert exc.value.code == 404, path
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)
        assert exc.value.code == 400
        # A project-pinned daemon must not stop the shared daemon.
        refused = run_daemon(
            "stop", MAGNOLIA_TOOLS_SHARED="0",
            MAGNOLIA_PROJECT_DIR=str(projects / "gui"),
        )
        assert refused.returncode == 1
        assert "refusing to stop" in refused.stderr
        assert run_daemon("status").returncode == 0
    finally:
        run_daemon("stop")
    assert not (run_dir / f"compchem-tools-daemon-{port}.pid").exists()
