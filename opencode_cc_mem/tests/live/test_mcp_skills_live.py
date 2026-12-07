"""Verify that a directory-scoped reconnect drops a withdrawn MCP skill."""

from base64 import b64encode
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from tests.live.helpers import require_live

require_live()

BIN_DIR = Path(__file__).resolve().parents[2] / "softwares" / "bin"


def isolated_environment(root):
    env = {
        "PATH": os.defpath,
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        "OPENCODE_DISABLE_EXTERNAL_SKILLS": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_FLAGS": "mcp_skills",
        "OPENCODE_SERVER_PASSWORD": "synthetic-live-password",
        "OPENCODE_SERVER_USERNAME": "opencode",
    }
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "TMPDIR"):
        directory = root / key
        directory.mkdir()
        env[key] = str(directory)
    return env


def require_compatible_binary(env):
    configured = os.environ.get("MAGNOLIA_OPENCODE_V2_BIN")
    if not configured or not Path(configured).is_file() or not os.access(configured, os.X_OK):
        pytest.skip("set MAGNOLIA_OPENCODE_V2_BIN to an executable OpenCode 2.4.4 or newer")
    binary = Path(configured).resolve()
    version = subprocess.check_output([binary, "--version"], env=env, text=True, timeout=15)
    match = re.fullmatch(r"(?:opencode\s+)?v?(\d+)\.(\d+)\.(\d+)", version.strip())
    if not match or tuple(map(int, match.groups())) < (2, 4, 4):
        pytest.skip(f"OpenCode 2.4.4 or newer required, found {version.strip()!r}")
    return binary, version.strip()


def listed_skills(base_url, directory, password, process, log, *, wait_for=None):
    location = urlencode({"location[directory]": str(directory)}, quote_via=quote)
    credentials = b64encode(f"opencode:{password}".encode()).decode()
    request = Request(f"{base_url}/api/skill?{location}", headers={"Authorization": f"Basic {credentials}"})
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 20
    while True:
        try:
            with opener.open(request, timeout=3) as response:
                skills = {skill["id"] for skill in json.load(response)["data"]}
            if wait_for is None or wait_for in skills or time.monotonic() >= deadline:
                return skills
        except OSError:
            if process.poll() is not None or time.monotonic() >= deadline:
                pytest.fail(f"OpenCode could not answer /api/skill\n{log.read_text()[-3000:]}")
        time.sleep(0.2)


def test_scoped_reconnect_removes_withdrawn_mcp_skill(tmp_path):
    env = isolated_environment(tmp_path)
    binary, version = require_compatible_binary(env)
    project = (tmp_path / "synthetic project").resolve()
    project.mkdir()
    marker = tmp_path / "withdrawn"
    command = [sys.executable, str(BIN_DIR / "tests" / "mcp_skills_stdio.py"), str(marker)]
    (project / "opencode.json").write_text(json.dumps({
        "mcp": {"servers": {"collegium": {"type": "local", "command": command}}},
    }))
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    log = tmp_path / "serve.log"
    with log.open("w") as stream:
        process = subprocess.Popen(
            [binary, "serve", "--hostname", "127.0.0.1", "--port", str(port), "--print-logs"],
            cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            password = env["OPENCODE_SERVER_PASSWORD"]
            skill = "collegium:sample"
            assert skill in listed_skills(base_url, project, password, process, log, wait_for=skill), log.read_text()[-3000:]
            marker.touch()
            assert skill in listed_skills(base_url, project, password, process, log)
            result = subprocess.run(
                [BIN_DIR / "magnolia", "service", "mcp-reconnect", "collegium",
                 "--project", project, "--server-url", base_url],
                cwd=project, env=env, capture_output=True, text=True, timeout=35,
            )
            assert result.returncode == 0, result.stderr
            assert password not in result.stdout + result.stderr
            assert skill not in listed_skills(base_url, project, password, process, log)
            print(f"OpenCode {version}: {skill} listed, cached after withdrawal, and gone after scoped reconnect")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
