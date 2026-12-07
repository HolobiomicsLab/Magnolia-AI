"""M5-1 to M5-3: the change executor.

The tests use real processes, a real ``flock`` and the real control engine. The
LLM worker is a double (``tests.change_worker``), because the executor's job is
to start and resume a campaign, not to write a patch.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from router_runner import front
from router_runner.taskpacks import campaign_directories
from router_runner.testing.scratch_project import make_scratch_project

ROOT = Path(__file__).resolve().parents[1]
LANE = "pilot"
X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
PASS = [sys.executable, "-c", "pass"]


def _request(tmp_path: Path, name: str = "request.json") -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "title": "fix status",
                "request": "make status return right",
                "targets": [X],
                "read_only": ["docs/readme.md"],
                "verify": list(PASS),
                "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _setup(tmp_path: Path, monkeypatch, *, double: str = "waiting") -> tuple[Path, dict]:
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    monkeypatch.setenv("MAGNOLIA_CHANGE_WORKER_FACTORY", f"tests.change_worker:{double}")
    project = make_scratch_project(
        tmp_path, LANE, {X: X_BASE, "docs/readme.md": "read me\n"}
    )
    asked = front.change_submit(LANE, _request(tmp_path), root=tmp_path)
    front.change_approve(LANE, asked["work_item"], asked["nonce"], root=tmp_path)
    return project, asked


def _start(project: Path, *, once: bool = False) -> subprocess.Popen:
    argv = [
        sys.executable,
        "-m",
        "router_runner.change_executor",
        "--project-dir",
        str(project),
    ]
    if once:
        argv.append("--once")
    return subprocess.Popen(
        argv,
        cwd=str(ROOT),
        env=dict(os.environ),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def _wait_started(project: Path, work_item: str, seconds: float = 30.0) -> Path:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        directories = campaign_directories(project.resolve(), work_item)
        if directories and (directories[0] / "STARTED").is_file():
            return directories[0]
        time.sleep(0.05)
    raise AssertionError(f"the worker never started for {work_item}")


def _attempts(run_dir: Path) -> list[Path]:
    folder = run_dir / "attempts" / "make_change"
    return sorted(path for path in folder.glob("*") if path.is_dir()) if folder.is_dir() else []


def test_executor_resumes_an_interrupted_job_exactly_once(tmp_path, monkeypatch):
    project, asked = _setup(tmp_path, monkeypatch)
    first = _start(project)
    try:
        run_dir = _wait_started(project, asked["work_item"])
    finally:
        if first.poll() is None:
            os.kill(first.pid, signal.SIGKILL)
            first.wait(timeout=10)
    # The first executor was killed while the worker waited. The second one
    # recovers the dead attempt and reconciles the campaign that already exists.
    (run_dir / "RELEASE").write_text("go\n", encoding="utf-8")
    second = _start(project, once=True)
    out = second.communicate(timeout=60)[0]
    assert second.returncode == 0, out
    lines = [line for line in out.splitlines() if line.strip().startswith("{")]
    assert lines, out
    summary = json.loads(lines[-1])
    assert summary["errors"] == [], summary
    assert summary["ran"], summary
    assert len(campaign_directories(project.resolve(), asked["work_item"])) == 1
    protocol = json.loads((run_dir / "control" / "protocol.json").read_text(encoding="utf-8"))
    budget = protocol["budget"]["max_attempts_per_stage"]
    assert len(_attempts(run_dir)) <= budget, _attempts(run_dir)


def test_two_executors_on_one_lane_do_not_run_two_jobs(tmp_path, monkeypatch):
    project, asked = _setup(tmp_path, monkeypatch)
    first = _start(project)
    run_dir = None
    try:
        run_dir = _wait_started(project, asked["work_item"])
        second = _start(project, once=True)
        out = second.communicate(timeout=30)[0]
        assert second.returncode == 3, out
        assert "another change executor" in out
        assert len(campaign_directories(project.resolve(), asked["work_item"])) == 1
        assert len(_attempts(run_dir)) == 1
    finally:
        if run_dir is not None:
            (run_dir / "RELEASE").write_text("go\n", encoding="utf-8")
        if first.poll() is None:
            first.terminate()
            try:
                first.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.kill(first.pid, signal.SIGKILL)
                first.wait(timeout=10)


def test_executor_ignores_candidate_and_stopped_items(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    monkeypatch.setenv("MAGNOLIA_CHANGE_WORKER_FACTORY", "tests.change_worker:patch")
    project = make_scratch_project(
        tmp_path, LANE, {X: X_BASE, "docs/readme.md": "read me\n"}
    )
    candidate = front.change_submit(LANE, _request(tmp_path, "candidate.json"), root=tmp_path)
    stopped = front.change_submit(LANE, _request(tmp_path, "stopped.json"), root=tmp_path)
    front.change_approve(LANE, stopped["work_item"], stopped["nonce"], root=tmp_path)
    front.change_stop(LANE, stopped["work_item"], root=tmp_path)

    executor = _start(project, once=True)
    out = executor.communicate(timeout=60)[0]
    assert executor.returncode == 0, out
    assert out.strip() == "", out

    assert campaign_directories(project.resolve(), candidate["work_item"]) == []
    assert campaign_directories(project.resolve(), stopped["work_item"]) == []
    engine, _project = front.open_agentd(tmp_path, LANE)
    try:
        assert engine.store.all("assignments") == []
    finally:
        engine.store.close()
