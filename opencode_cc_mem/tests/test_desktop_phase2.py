"""Phase 2 launcher fixes: clean serve skeleton, no pin leak, port-reuse modes."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]  # opencode_cc_mem
DESKTOP = ROOT / "softwares" / "bin" / "magnolia-desktop"

_CLEAR_ENV = (
    "MAGNOLIA_PROJECT_DIR", "COMPCHEM_TOOLS_PORT", "MAGNOLIA_TOOLS_SHARED",
    "MAGNOLIA_TOOLS_PORT", "MAGNOLIA_V2_PORT", "MAGNOLIA_PER_PROJECT_CONFIG",
    "MAGNOLIA_PROJECT_WORKSPACE", "OPENCODE_CONFIG", "OPENCODE_DB",
    "OPENCODE_DISABLE_PROJECT_CONFIG", "OPENCODE_SERVER_PASSWORD",
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _tree(tmp_path: Path, projects=("gui", "bots"), name: str = "tree") -> Path:
    repo = tmp_path / name
    for name in projects:
        (repo / "opencode_cc_mem" / "projects" / name / ".magnolia").mkdir(parents=True)
    plugin = repo / "opencode_cc_mem" / "desktop_plugin"
    (plugin / "dist").mkdir(parents=True)
    (plugin / "dist" / "gui-experimental.cjs").write_text("", encoding="utf-8")
    shutil.copy(ROOT / "opencode.json.template",
                repo / "opencode_cc_mem" / "opencode.json.template")
    (repo / "home").mkdir()
    (repo / "state").mkdir()
    return repo


def _write_setup(repo: Path, main_model: str = "test/model") -> None:
    mag = repo / "opencode_cc_mem" / ".magnolia"
    mag.mkdir(parents=True, exist_ok=True)
    (mag / "llm-setup.json").write_text(
        json.dumps({"main_model": main_model, "memory_enabled": False}), encoding="utf-8"
    )


def _desktop_cmd(repo: Path, *args: str, repo_arg: Path | None = None) -> list[str]:
    return [
        str(DESKTOP), "--repo-root", str(repo_arg or repo), "--project", "gui",
        "--plugin-dir", str(repo / "opencode_cc_mem" / "desktop_plugin"),
        "--python", sys.executable,
        "--state-dir", str(repo / "state"),
        "--allow-nonmaster", "--skip-daemons", *args,
    ]


def _run_desktop(repo: Path, *args: str, env_extra: dict | None = None,
                 path_prefix: Path | None = None,
                 repo_arg: Path | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _CLEAR_ENV}
    env["MAGNOLIA_ALLOW_NONMASTER"] = "1"
    env["HOME"] = str(repo / "home")
    if path_prefix is not None:
        env["PATH"] = str(path_prefix) + os.pathsep + env.get("PATH", "")
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        _desktop_cmd(repo, *args, repo_arg=repo_arg),
        capture_output=True, text=True, env=env, timeout=40,
    )


def _rendered_config(result: subprocess.CompletedProcess) -> dict:
    marker = "rendered_config:\n"
    assert marker in result.stdout, result.stdout + result.stderr
    text = result.stdout.split(marker, 1)[1]
    return json.loads(text[: text.rindex("}") + 1])


def test_per_project_serve_config_is_a_clean_skeleton(tmp_path):
    repo = _tree(tmp_path)
    _write_setup(repo)
    project = repo / "opencode_cc_mem" / "projects" / "gui"
    (project / "opencode.json").write_text(json.dumps({
        "model": "junk/model",
        "mcp": {"servers": {
            "compchem-tools": {"type": "remote", "url": "http://127.0.0.1:9999/mcp"},
            "compchem-memory": {"type": "local", "command": ["x"]},
            "project-only": {"type": "remote", "url": "http://example.invalid/mcp"},
        }},
        "permissions": [{"action": "edit", "resource": "~/repos/**", "effect": "allow"}],
    }), encoding="utf-8")

    shared = _run_desktop(repo, "--dry-run", "--serve", "--per-project-config")
    assert shared.returncode == 0, shared.stderr
    cfg = _rendered_config(shared)
    assert cfg["model"] == "test/model"
    assert cfg.get("logLevel") == "INFO"
    servers = cfg["mcp"]["servers"]
    assert set(servers) == {"perspicacite"}
    assert servers["perspicacite"]["type"] == "remote"
    perms = cfg.get("permissions")
    assert isinstance(perms, list)
    root = str(repo.resolve())
    assert {"action": "external_directory", "resource": "*", "effect": "deny"} in perms
    for rel in ("rules/*", "AGENTS.md", ".opencode/*", "docs/*"):
        resource = f"{root}/opencode_cc_mem/{rel}"
        assert {"action": "external_directory", "resource": resource, "effect": "allow"} in perms
        assert {"action": "read", "resource": resource, "effect": "allow"} in perms
        assert {"action": "edit", "resource": resource, "effect": "deny"} in perms
    assert {"action": "shell", "resource": "*", "effect": "deny"} in perms
    assert not any(p["resource"] == f"{root}/opencode_cc_mem/*" for p in perms)
    # The shared skeleton has no per-project own-entry alias allow.
    assert not any("projects/gui/*" in p["resource"] for p in perms)
    assert "~/repos/**" not in json.dumps(perms)
    assert "@@MAGNOLIA_ROOT@@" not in json.dumps(perms)
    plugins = cfg.get("plugins")
    assert isinstance(plugins, list) and len(plugins) == 1
    opts = plugins[0]["options"]
    assert opts["repoRoot"] == str(repo)
    assert opts["pythonBin"] == sys.executable

    # A symlinked --repo-root still renders canonical shared-path resources.
    link = tmp_path / "tree-link"
    link.symlink_to(repo)
    symlinked = _run_desktop(
        repo, "--dry-run", "--serve", "--per-project-config", repo_arg=link,
    )
    assert symlinked.returncode == 0, symlinked.stderr
    sym_perms = _rendered_config(symlinked)["permissions"]
    assert {"action": "edit",
            "resource": f"{root}/opencode_cc_mem/rules/*", "effect": "deny"} in sym_perms
    assert all(str(link) not in json.dumps(p) for p in sym_perms)

    legacy = _run_desktop(repo, "--dry-run", "--serve")
    assert legacy.returncode == 0, legacy.stderr
    legacy_cfg = _rendered_config(legacy)
    # Only the per-project skeleton drops project servers; legacy keeps them.
    assert "compchem-tools" in legacy_cfg["mcp"]["servers"]
    assert "project-only" in legacy_cfg["mcp"]["servers"]


def _fake_opencode(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "opencode"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "opencode v2.3.0"; exit 0; fi\n'
        'if [ -n "${ENV_DUMP_FILE:-}" ]; then\n'
        '  { echo "MAGNOLIA_PROJECT_DIR=${MAGNOLIA_PROJECT_DIR-<unset>}";\n'
        '    echo "COMPCHEM_TOOLS_PORT=${COMPCHEM_TOOLS_PORT-<unset>}";\n'
        '    echo "MAGNOLIA_PER_PROJECT_CONFIG=${MAGNOLIA_PER_PROJECT_CONFIG-<unset>}";\n'
        '    echo "MAGNOLIA_REPO_ROOT=${MAGNOLIA_REPO_ROOT-<unset>}";\n'
        '  } > "$ENV_DUMP_FILE"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_per_project_serve_does_not_inherit_project_pin(tmp_path):
    repo = _tree(tmp_path)
    _write_setup(repo)
    bin_dir = tmp_path / "bin"
    fake = _fake_opencode(bin_dir)
    dump = tmp_path / "env.txt"

    port = str(_free_port())
    shared = _run_desktop(
        repo, "--serve", "--per-project-config", "--port", port,
        env_extra={"OPENCODE_BIN": str(fake), "ENV_DUMP_FILE": str(dump)},
    )
    assert shared.returncode == 0, shared.stderr
    seen = dict(line.split("=", 1) for line in dump.read_text().splitlines())
    assert seen["MAGNOLIA_PROJECT_DIR"] == "<unset>"
    assert seen["COMPCHEM_TOOLS_PORT"] == "<unset>"
    assert seen["MAGNOLIA_PER_PROJECT_CONFIG"] == "1"
    assert seen["MAGNOLIA_REPO_ROOT"] == str(repo.resolve())

    pinned = _run_desktop(
        repo, "--serve", "--port", port,
        env_extra={"OPENCODE_BIN": str(fake), "ENV_DUMP_FILE": str(dump)},
    )
    assert pinned.returncode == 0, pinned.stderr
    seen = dict(line.split("=", 1) for line in dump.read_text().splitlines())
    assert seen["MAGNOLIA_PROJECT_DIR"] == str(repo / "opencode_cc_mem" / "projects" / "gui")
    assert seen["COMPCHEM_TOOLS_PORT"].isdigit()
    assert seen["MAGNOLIA_PER_PROJECT_CONFIG"] == "0"


_FAKE_SERVE = """
import http.server, sys, json
port = int(sys.argv[-1])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


def _start_fake_serve(tmp_path: Path, port: int, mode: str, repo: Path,
                      cwd: Path | None = None) -> subprocess.Popen:
    script = tmp_path / "fake-opencode-serve.py"
    script.write_text(_FAKE_SERVE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _CLEAR_ENV}
    env["MAGNOLIA_PER_PROJECT_CONFIG"] = "1" if mode == "per-project" else "0"
    env["MAGNOLIA_REPO_ROOT"] = str(repo)
    proc = subprocess.Popen(
        [sys.executable, str(script), "serve", "--port", str(port)],
        cwd=str(cwd or repo), env=env,
    )
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/project", timeout=1)
            return proc
        except Exception:
            time.sleep(0.05)
    proc.terminate()
    raise AssertionError("fake serve did not start")


def _fake_desktop(bin_dir: Path, args_file: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "opencode-desktop"
    script.write_text(
        '#!/bin/sh\nprintf "%s " "$@" > "$DESKTOP_ARGS_FILE"\nexit 0\n',
        encoding="utf-8",
    )
    script.chmod(0o755)


def _reuse_setup(tmp_path, monkeypatch):
    repo = _tree(tmp_path)
    _write_setup(repo)
    port = _free_port()
    state = repo / "state"
    bin_dir = tmp_path / "bin"
    fake = _fake_opencode(bin_dir)
    args_file = tmp_path / "desktop_args.txt"
    _fake_desktop(bin_dir, args_file)
    monkeypatch.setenv("DESKTOP_ARGS_FILE", str(args_file))
    return repo, port, state, bin_dir, fake, args_file


def _write_pidfile(state: Path, port: int, pid: int) -> None:
    (state / f"serve-{port}.pid").write_text(f"{pid}\n", encoding="utf-8")


def test_per_project_launcher_reuses_same_tree_server(tmp_path, monkeypatch):
    repo, port, state, bin_dir, fake, args_file = _reuse_setup(tmp_path, monkeypatch)
    server = _start_fake_serve(tmp_path, port, "per-project", repo)
    _write_pidfile(state, port, server.pid)
    try:
        result = _run_desktop(
            repo, "--desktop", "--per-project-config", "--port", str(port),
            env_extra={"OPENCODE_BIN": str(fake), "DESKTOP_ARGS_FILE": str(args_file)},
            path_prefix=bin_dir,
        )
        assert result.returncode == 0, result.stderr
        assert "reusing the Magnolia server" in result.stderr
        assert f"--server http://127.0.0.1:{port}" in args_file.read_text()
        # A pinned invocation must refuse the per-project server.
        pinned = _run_desktop(
            repo, "--desktop", "--port", str(port),
            env_extra={"OPENCODE_BIN": str(fake), "DESKTOP_ARGS_FILE": str(args_file)},
            path_prefix=bin_dir,
        )
        assert pinned.returncode != 0
        assert "held by a per-project server" in pinned.stderr
    finally:
        server.terminate()
        server.wait(timeout=5)


def test_per_project_launcher_refuses_pinned_and_other_tree_servers(tmp_path, monkeypatch):
    repo, port, state, bin_dir, fake, args_file = _reuse_setup(tmp_path, monkeypatch)
    pinned_server = _start_fake_serve(tmp_path, port, "pinned", repo)
    _write_pidfile(state, port, pinned_server.pid)
    try:
        result = _run_desktop(
            repo, "--desktop", "--per-project-config", "--port", str(port),
            env_extra={"OPENCODE_BIN": str(fake), "DESKTOP_ARGS_FILE": str(args_file)},
            path_prefix=bin_dir,
        )
        assert result.returncode != 0
        assert "held by a pinned" in result.stderr
    finally:
        pinned_server.terminate()
        pinned_server.wait(timeout=5)

    other = _tree(tmp_path / "other")
    other_server = _start_fake_serve(tmp_path, port, "per-project", other)
    _write_pidfile(state, port, other_server.pid)
    try:
        result = _run_desktop(
            repo, "--desktop", "--per-project-config", "--port", str(port),
            env_extra={"OPENCODE_BIN": str(fake), "DESKTOP_ARGS_FILE": str(args_file)},
            path_prefix=bin_dir,
        )
        assert result.returncode != 0
        assert "another tree" in result.stderr
    finally:
        other_server.terminate()
        other_server.wait(timeout=5)


def test_dead_pid_marker_does_not_masquerade_as_live_server(tmp_path, monkeypatch):
    repo, port, state, bin_dir, fake, args_file = _reuse_setup(tmp_path, monkeypatch)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    _write_pidfile(state, port, dead.pid)
    (state / f"serve-{port}.mode").write_text(
        f"mode=per-project\npid={dead.pid}\nrepo={repo.resolve()}\nproject=gui\n",
        encoding="utf-8",
    )
    script = tmp_path / "other_listener.py"
    script.write_text(
        "import http.server, sys\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.end_headers()\n"
        "    def log_message(self, *a): pass\n"
        "http.server.HTTPServer(('127.0.0.1', int(sys.argv[1])), H).serve_forever()\n",
        encoding="utf-8",
    )
    listener = subprocess.Popen([sys.executable, str(script), str(port)])
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            break
        except Exception:
            time.sleep(0.05)
    try:
        result = _run_desktop(
            repo, "--desktop", "--per-project-config", "--port", str(port),
            env_extra={"OPENCODE_BIN": str(fake), "DESKTOP_ARGS_FILE": str(args_file)},
            path_prefix=bin_dir,
        )
        assert result.returncode != 0
        assert "already in use" in result.stderr
        assert "held by a" not in result.stderr
    finally:
        listener.terminate()
        listener.wait(timeout=5)


def test_env_fallback_repo_symlink_and_space_path(tmp_path, monkeypatch):
    for case, (name, make_link) in enumerate((("tree with space", False), ("tree", True))):
        base = tmp_path / f"case{case}"
        repo = _tree(base, name=name)
        _write_setup(repo)
        env_repo = repo
        if make_link:
            link = base / "repo-link"
            link.symlink_to(repo)
            env_repo = link
        port = _free_port()
        bin_dir = base / "bin"
        fake = _fake_opencode(bin_dir)
        args_file = base / "args.txt"
        _fake_desktop(bin_dir, args_file)
        server = _start_fake_serve(base, port, "per-project", env_repo)
        _write_pidfile(repo / "state", port, server.pid)
        try:
            result = _run_desktop(
                repo, "--desktop", "--per-project-config", "--port", str(port),
                env_extra={"OPENCODE_BIN": str(fake), "DESKTOP_ARGS_FILE": str(args_file)},
                path_prefix=bin_dir,
            )
            assert result.returncode == 0, (name, result.stderr)
            assert "reusing the Magnolia server" in result.stderr
        finally:
            server.terminate()
            server.wait(timeout=5)


def _function(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^{re.escape(name)}\(\) \{{.*?^\}}$", text, re.M | re.S)
    assert match, name
    return match.group(0)


def test_serve_mode_marker_round_trip(tmp_path):
    repo = _tree(tmp_path)
    state = repo / "state"
    fn_marker = _function(DESKTOP, "write_serve_mode_marker")
    fn_meta = _function(DESKTOP, "serve_meta_of_pid")
    script = (
        "set -e\n"
        f"STATE_DIR={state}\nPORT=4999\nREPO_ROOT={repo}\nPROJECT=gui\n"
        f"{fn_marker}\n{fn_meta}\n"
        "PER_PROJECT_CONFIG=1 write_serve_mode_marker $$\n"
        "mount=$(serve_meta_of_pid $$)\n"
        'printf "%s\\n" "$mount"\n'
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    mode, repo_out = result.stdout.strip().split("\t")
    assert mode == "per-project"
    assert repo_out == str(repo.resolve())
