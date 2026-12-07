"""M1: one always-on loop per enabled lane, and the starter never kills.

These tests start real loop processes on scratch lanes and stop them by pid.
They never call pkill, and they never touch a live lane.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from router_runner import always_on_loops as loops
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree


def _talk(root: Path, name: str = "talk") -> Path:
    return make_scratch_project(
        root, name, agent_json={"enabled": True, "always_on": {"enabled": True}}
    )


def _builder(root: Path, name: str = "builder") -> Path:
    return make_scratch_project(root, name, agent_json={"enabled": True})


def _stop(*pids: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.time() + 5
    while time.time() < deadline:
        if all(not loops._alive(pid) for pid in pids):
            return
        time.sleep(0.05)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("MAGNOLIA_ALWAYS_ON", None)
    return env


def test_starter_run_twice_keeps_one_loop_per_enabled_lane(tmp_path):
    talk = _talk(tmp_path)
    _builder(tmp_path)
    started = loops.start_all(tmp_path, env=_env())
    assert len(started) == 1
    pid = started[0]["pid"]
    try:
        assert started[0]["started"] is True
        assert loops.find_running_loop(talk) == pid
        again = loops.start_all(tmp_path, env=_env())
        assert again[0]["started"] is False
        assert again[0]["pid"] == pid
        assert loops.find_running_loop(talk) == pid
        assert loops.find_running_loop(tmp_path / "opencode_cc_mem" / "projects" / "builder") is None
    finally:
        _stop(pid)


def test_lane_without_always_on_gets_no_loop(tmp_path):
    builder = _builder(tmp_path)
    assert loops.start_all(tmp_path, env=_env()) == []
    assert loops.find_running_loop(builder) is None
    assert not (builder / ".magnolia" / loops.PID_NAME).exists()


def test_kill_switch_starts_nothing(tmp_path, monkeypatch):
    talk = _talk(tmp_path)
    monkeypatch.setenv("MAGNOLIA_ALWAYS_ON", "0")
    assert loops.main(["--root", str(tmp_path)]) == 0
    assert loops.find_running_loop(talk) is None
    assert not (talk / ".magnolia" / loops.PID_NAME).exists()


def test_stale_pid_file_is_replaced(tmp_path):
    talk = _talk(tmp_path)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    pid_file = talk / ".magnolia" / loops.PID_NAME
    pid_file.write_text(f"{dead.pid}\n", encoding="utf-8")

    started = loops.start_all(tmp_path, env=_env())
    pid = started[0]["pid"]
    try:
        assert started[0]["started"] is True
        assert pid != dead.pid
        assert pid_file.read_text(encoding="utf-8").strip() == str(pid)
    finally:
        _stop(pid)


def test_pid_reused_by_another_process_is_not_killed(tmp_path):
    talk = _talk(tmp_path)
    decoy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (talk / ".magnolia" / loops.PID_NAME).write_text(f"{decoy.pid}\n", encoding="utf-8")
        started = loops.start_all(tmp_path, env=_env())
        pid = started[0]["pid"]
        try:
            assert started[0]["started"] is True
            assert decoy.poll() is None
            assert loops._alive(decoy.pid)
            assert pid != decoy.pid
        finally:
            _stop(pid)
    finally:
        _stop(decoy.pid)


def test_hand_started_loop_without_pid_file_is_detected(tmp_path):
    talk = _talk(tmp_path)
    decoy = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            loops.MODULE,
            "--project-dir",
            str(talk),
        ]
    )
    try:
        assert loops.find_running_loop(talk) == decoy.pid
        started = loops.start_all(tmp_path, env=_env())
        assert started[0]["started"] is False
        assert started[0]["pid"] == decoy.pid
        assert decoy.poll() is None
    finally:
        _stop(decoy.pid)


def test_pid_file_and_log_stay_inside_the_lane_directory(tmp_path):
    talk = _talk(tmp_path)
    before = snapshot_tree(
        tmp_path, exclude=["opencode_cc_mem/projects/talk/.magnolia/"]
    )
    started = loops.start_all(tmp_path, env=_env())
    pid = started[0]["pid"]
    try:
        assert (talk / ".magnolia" / loops.PID_NAME).is_file()
        log = talk / ".magnolia" / loops.LOG_NAME
        deadline = time.time() + 10
        while time.time() < deadline and (not log.is_file() or log.stat().st_size == 0):
            time.sleep(0.1)
        assert log.is_file() and log.stat().st_size > 0
        after = snapshot_tree(
            tmp_path, exclude=["opencode_cc_mem/projects/talk/.magnolia/"]
        )
        assert after == before
    finally:
        _stop(pid)


def test_starter_never_calls_pkill(tmp_path):
    talk = _talk(tmp_path)
    decoy = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            "something-like-router_runner.always_on",
            "--project-dir",
            str(talk.parent / "other"),
        ]
    )
    try:
        started = loops.start_all(tmp_path, env=_env())
        pid = started[0]["pid"]
        try:
            assert decoy.poll() is None
            assert loops._alive(decoy.pid)
        finally:
            _stop(pid)
    finally:
        _stop(decoy.pid)
