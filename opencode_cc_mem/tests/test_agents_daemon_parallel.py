"""Phase 1 deterministic test: parallel lane workers with real subprocesses.

No LLM: a stub `opencode` on PATH records invocations and can block lane alpha
on a barrier file. Covers the reviewed acceptance test:
- beta completes while alpha is still executing (out-of-order);
- a second alpha letter written mid-run waits behind alpha's flock and runs
  after the first one, per-lane FIFO;
- a second daemon (--once --force, as after a restart) skips the locked lane
  and does not duplicate the worker;
- per-lane state files parse and carry no cross-lane entries.
"""
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "softwares" / "bin" / "magnolia-agents-daemon"

STUB = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

prompt = sys.argv[-1] if len(sys.argv) > 1 else ""
lane = Path(os.getcwd()).name
count_dir = Path(os.environ["STUB_COUNT_DIR"])
count_dir.mkdir(parents=True, exist_ok=True)
tag = "SECOND" if "SECOND" in prompt else ("FIRST" if "FIRST" in prompt else "OTHER")
with (count_dir / f"{lane}.log").open("a") as fh:
    fh.write(tag + "\n")
barrier = os.environ.get("STUB_BARRIER")
if "HOLD_A" in prompt and barrier:
    deadline = time.time() + 20
    while not Path(barrier).exists() and time.time() < deadline:
        time.sleep(0.05)
print(json.dumps({"sessionID": "ses_" + lane,
                  "part": {"type": "text", "messageID": "m1",
                           "text": "FINAL ANSWER: done " + lane}}))
'''


def _wait_for(predicate, timeout=25.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def _letter(inbox: Path, name: str, body: str) -> Path:
    inbox.mkdir(parents=True, exist_ok=True)
    f = inbox / name
    f.write_text("# Task\n- from: xiulian\n- date: 2026-12-07\n- status: open\n\n"
                 f"## Request\n{body}\n", encoding="utf-8")
    return f


def _lane(root: Path, name: str) -> Path:
    proj = root / "opencode_cc_mem" / "projects" / name
    (proj / "inbox").mkdir(parents=True, exist_ok=True)
    (proj / "agent.json").write_text(
        json.dumps({"enabled": True, "model": "stub/model"}), encoding="utf-8")
    return proj


def _env(tmp_path: Path, barrier: Path) -> dict:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "opencode"
    stub.write_text(STUB, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
    env["STUB_COUNT_DIR"] = str(tmp_path / "counts")
    env["STUB_BARRIER"] = str(barrier)
    env["MAGNOLIA_AGENTD_AGENTS"] = ""          # no host lane config leakage
    env["MAGNOLIA_AGENTD_MAX_WORKERS"] = "2"
    env.pop("MAGNOLIA_OPENCODE_V2", None)       # use the PATH stub
    return env


def _daemon(root: Path, env: dict, *extra: str) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, str(_SCRIPT), "--root", str(root), *extra],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_parallel_lanes_out_of_order_restart_and_per_lane_fifo(tmp_path):
    root = tmp_path / "root"
    alpha = _lane(root, "alpha")
    beta = _lane(root, "beta")
    barrier = tmp_path / "release-alpha"
    env = _env(tmp_path, barrier)

    a_first = _letter(alpha / "inbox", "a_first.task.md", "HOLD_A\nFIRST")
    b_first = _letter(beta / "inbox", "b_first.task.md", "just beta")

    p1 = _daemon(root, env, "--once")
    try:
        # Beta finishes while alpha is still blocked in the stub.
        assert _wait_for(
            lambda: "status: done" in b_first.read_text(encoding="utf-8"))
        assert "status: open" in a_first.read_text(encoding="utf-8")
        assert p1.poll() is None, "daemon exited while alpha was still running"

        # "Restart": a second daemon must skip the locked lane, not duplicate it.
        p2 = _daemon(root, env, "--once", "--force")
        out2, err2 = p2.communicate(timeout=25)
        assert p2.returncode == 0, err2
        counts = (tmp_path / "counts")
        alpha_runs = (counts / "alpha.log").read_text().split()
        assert alpha_runs == ["FIRST"]          # still exactly one alpha run

        # Second alpha letter arrives mid-run; it must wait behind the flock.
        a_second = _letter(alpha / "inbox", "a_second.task.md", "SECOND")
        barrier.write_text("go", encoding="utf-8")

        out1, err1 = p1.communicate(timeout=45)
        assert p1.returncode == 0, err1
    finally:
        if p1.poll() is None:
            p1.kill()

    assert "status: done" in a_first.read_text(encoding="utf-8")
    assert "status: done" in a_second.read_text(encoding="utf-8")
    assert sorted((tmp_path / "counts" / "beta.log").read_text().split()) == ["OTHER"]
    assert (tmp_path / "counts" / "alpha.log").read_text().split() == ["FIRST", "SECOND"]

    # Replies exist for all three letters.
    assert (alpha / "inbox" / "a_first_reply.md").is_file()
    assert (alpha / "inbox" / "a_second_reply.md").is_file()
    assert (beta / "inbox" / "b_first_reply.md").is_file()

    # Per-lane state parses, contains only its own lane's done entries, and
    # no half-written temp files remain.
    lanes_dir = root / ".magnolia-agents" / "lanes"
    assert sorted(p.name for p in lanes_dir.glob("*.json")) == ["alpha.json", "beta.json"]
    assert list(lanes_dir.glob("*.tmp")) == []
    import importlib.util
    from importlib.machinery import SourceFileLoader
    spec = importlib.util.spec_from_file_location(
        "agents_daemon_par", _SCRIPT,
        loader=SourceFileLoader("agents_daemon_par", str(_SCRIPT)))
    d = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(d)
    alpha_state = d.load_lane_state(str(root), "alpha")
    beta_state = d.load_lane_state(str(root), "beta")
    alpha_done = set(alpha_state["done"])
    beta_done = set(beta_state["done"])
    assert alpha_done == {str(a_first), str(a_second)}
    assert beta_done == {str(b_first)}
    assert alpha_done.isdisjoint(beta_done)
