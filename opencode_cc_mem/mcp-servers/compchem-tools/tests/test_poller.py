"""Poller policy: scan, dispatch, capture. Pure orchestration on top of
ssh_slurm primitives and ProjectManager. All network I/O is stubbed."""
from pathlib import Path
import yaml
import pytest

from compchem_tools.tools import poller
from compchem_memory.tiers.project import ProjectManager


def _write_run(runs_dir: Path, run_id: str, *, lifecycle: str | None,
                scheduler: str | None = "ssh-slurm", job_id: str | None = "100"):
    runs_dir.mkdir(parents=True, exist_ok=True)
    rec = {"run_id": run_id, "tool": "xtb", "status": None,
            "date": "2026-05-29", "metrics": {}, "quality_flags": [], "errors_solved": []}
    if lifecycle is not None:
        rec["lifecycle"] = lifecycle
    if scheduler is not None:
        rec["remote"] = {"scheduler": scheduler, "cluster": "azzurra",
                          "job_id": job_id, "local_run_dir": str(runs_dir / run_id),
                          "remote_run_dir": f"/r/{run_id}"}
    (runs_dir / f"20260529_{run_id}.yaml").write_text(yaml.dump(rec))


def test_scan_active_returns_only_ssh_slurm_submitted_or_running(tmp_path):
    pd = tmp_path / "proj"
    runs = pd / ".magnolia" / "runs"
    _write_run(runs, "r_submitted", lifecycle="submitted")
    _write_run(runs, "r_running",   lifecycle="running")
    _write_run(runs, "r_completed", lifecycle="completed")
    _write_run(runs, "r_fetched",   lifecycle="fetched")
    _write_run(runs, "r_cancelled", lifecycle="cancelled")
    _write_run(runs, "r_submitting", lifecycle="submitting")  # no job_id yet → skip
    _write_run(runs, "r_local",     lifecycle="submitted", scheduler="slurm")  # not ssh-slurm
    _write_run(runs, "r_nolife",    lifecycle=None)  # absent lifecycle (legacy local-only)

    active = poller._scan_active_runs(str(pd))
    ids = {r["run_id"] for r in active}
    assert ids == {"r_submitted", "r_running"}


def test_scan_active_skips_corrupt_yamls(tmp_path):
    pd = tmp_path / "proj"
    runs = pd / ".magnolia" / "runs"
    _write_run(runs, "r_ok", lifecycle="submitted")
    (runs / "20260529_broken.yaml").write_text("a: [unterminated\n")
    (runs / "20260529_scalar.yaml").write_text("just-a-string\n")
    active = poller._scan_active_runs(str(pd))  # no crash
    assert {r["run_id"] for r in active} == {"r_ok"}


def test_scan_active_skips_runs_missing_job_id(tmp_path):
    pd = tmp_path / "proj"
    runs = pd / ".magnolia" / "runs"
    _write_run(runs, "r_ok", lifecycle="submitted")
    _write_run(runs, "r_nojob", lifecycle="submitted", job_id=None)
    active = poller._scan_active_runs(str(pd))
    assert {r["run_id"] for r in active} == {"r_ok"}


def test_scan_active_returns_empty_when_runs_dir_absent(tmp_path):
    pd = tmp_path / "proj"
    pd.mkdir()
    assert poller._scan_active_runs(str(pd)) == []


class _RecordingMgr:
    """Stub ProjectManager that records calls."""
    def __init__(self):
        self.updates: list[dict] = []
        self.entries: list[dict] = []
    def update_run(self, project_dir, run_id, patch):
        self.updates.append({"run_id": run_id, "patch": patch})
        return f"/fake/{run_id}.yaml"
    def upsert_run(self, project_dir, run_id, tool, status=None, metrics=None,
                   quality_flags=None, exit_code=None, **_kw):
        self.updates.append({"run_id": run_id, "patch": {
            "status": status, "metrics": metrics,
            "quality_flags": quality_flags, "exit_code": exit_code}})
        return f"/fake/{run_id}.yaml"
    def create_entry(self, project_dir, title, content, *, tags=None,
                     source="auto", staging=False, entry_type="note", **_kw):
        self.entries.append({"title": title, "content": content,
                              "tags": tags or [], "staging": staging,
                              "entry_type": entry_type, "source": source})
        return f"/fake/staging/{title}.md"


@pytest.fixture(autouse=True)
def _no_real_remote_assessment(monkeypatch):
    """Never ssh to a cluster from a unit test."""
    monkeypatch.setattr(poller, "_REMOTE_ASSESS",
                        lambda **kw: {"ok": False, "message": "test stub"})
    # Keep the user's clusters.yaml out of the test: batch is the default.
    monkeypatch.setattr(poller.remote_assessment, "assessment_mode_for",
                        lambda cluster: "batch")


def test_capture_failure_writes_run_record_not_staging(tmp_path):
    run_dir = tmp_path / "rd"
    run_dir.mkdir()
    (run_dir / "job.err").write_text("\n".join(f"err line {i}" for i in range(80)) + "\n")
    (run_dir / "job.out").write_text("\n".join(f"out line {i}" for i in range(80)) + "\n")
    mgr = _RecordingMgr()
    poller.capture_failure(
        project_dir=str(tmp_path / "proj"),
        run_id="r1",
        tool="xtb",
        local_run_dir=run_dir,
        state="FAILED",
        exit_code="1:0",
        project_mgr=mgr,
    )
    # YAML patch
    assert len(mgr.updates) == 1
    patch = mgr.updates[0]["patch"]
    assert patch["lifecycle"] == "fetched"
    fail = patch["remote"]["failure"]
    assert fail["state"] == "FAILED"
    assert fail["exit_code"] == "1:0"
    assert "err line 79" in fail["err_tail"]  # last lines kept
    assert "out line 79" in fail["out_tail"]
    assert fail["captured_at"]
    # No staging entry: a job failure is run-record data, not a distilled
    # learning. It lives in remote.failure (asserted above), never in staging.
    assert mgr.entries == []


def test_capture_failure_handles_missing_log_files(tmp_path):
    run_dir = tmp_path / "rd"
    run_dir.mkdir()  # no .err / .out
    mgr = _RecordingMgr()
    poller.capture_failure(
        project_dir=str(tmp_path / "proj"),
        run_id="r2",
        tool="xtb",
        local_run_dir=run_dir,
        state="TIMEOUT",
        exit_code="0:0",
        project_mgr=mgr,
    )
    fail = mgr.updates[0]["patch"]["remote"]["failure"]
    assert fail["err_tail"] == ""
    assert fail["out_tail"] == ""
    assert fail["state"] == "TIMEOUT"


class _StubSshSlurm:
    def __init__(self):
        self.fetch_calls = []
    def fetch(self, *, job_id, project_dir):
        self.fetch_calls.append(job_id)
        return {"success": True, "files_fetched": 3}


def _record_running(scheduler="ssh-slurm", **extra):
    rec = {
        "run_id": "r1", "tool": "xtb", "lifecycle": "running",
        "remote": {
            "scheduler": scheduler, "cluster": "azzurra",
            "job_id": "777", "local_run_dir": "/some/local", "remote_run_dir": "/r/777",
        },
    }
    rec.update(extra)
    return rec


def test_dispatch_completed_calls_fetch_then_assess(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    # Remote assessment fails in this stub -> the old fetch+assess path runs.
    monkeypatch.setattr(poller, "_REMOTE_ASSESS",
                        lambda **kw: {"ok": False, "message": "stub"})
    assess_called = []
    def fake_assess(**kw):
        assess_called.append(kw)
        return {"overall": "pass", "metrics": {}, "quality_flags": []}
    monkeypatch.setattr(poller, "assess_and_record", fake_assess)

    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    poller.dispatch_terminal(rec, {"state": "COMPLETED", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "completed"},
                              project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert ssh.fetch_calls == ["777"]
    assert len(assess_called) == 1
    assert assess_called[0]["tool"] == "xtb"
    assert assess_called[0]["exit_code"] == 0


def test_dispatch_failed_calls_fetch_then_capture(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: pytest.fail("must not assess on failure"))
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    poller.dispatch_terminal(rec, {"state": "FAILED", "exit_code": "1:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert ssh.fetch_calls == ["777"]
    # capture_failure → run-record failure patch, no staging entry
    assert any(u["patch"].get("remote", {}).get("failure") for u in mgr.updates)
    assert mgr.entries == []


def test_dispatch_node_fail_no_fetch_flags_retry(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    rec = _record_running()
    poller.dispatch_terminal(rec, {"state": "NODE_FAIL", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert ssh.fetch_calls == []
    assert any(u["patch"].get("remote", {}).get("retry_recommended") is True
                for u in mgr.updates)


def test_dispatch_cancelled_no_fetch(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    rec = _record_running()
    poller.dispatch_terminal(rec, {"state": "CANCELLED", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "cancelled"},
                              project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert ssh.fetch_calls == []
    # Just a state-record update (lifecycle update was already made by check())
    # — no failure, no retry_recommended.
    assert not any(u["patch"].get("remote", {}).get("failure") for u in mgr.updates)


def test_dispatch_unknown_state_treated_as_science_failure(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    poller.dispatch_terminal(rec, {"state": "WEIRDNESS", "exit_code": "?",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert ssh.fetch_calls == ["777"]  # conservative: fetch + capture
    # captured as a run-record failure, not a staging "learning"
    assert any(u["patch"].get("remote", {}).get("failure") for u in mgr.updates)
    assert mgr.entries == []


# --- job notices (poller → magnolia-job-notify.ts toast bridge) -------------

def _drained(project_dir):
    from compchem_memory.job_notices import drain_job_notices
    return drain_job_notices(str(project_dir))


def test_dispatch_success_emits_job_notice(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: {"overall": "pass", "metrics": {},
                                      "quality_flags": []})
    pd = tmp_path / "proj"
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    poller.dispatch_terminal(rec, {"state": "COMPLETED", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "completed"},
                              project_dir=str(pd), project_mgr=mgr)
    notices = _drained(pd)
    assert len(notices) == 1
    assert notices[0]["category"] == "success"
    assert notices[0]["state"] == "COMPLETED"
    assert notices[0]["run_id"] == "r1"
    assert notices[0]["tool"] == "xtb"
    assert notices[0]["job_id"] == "777"


def test_dispatch_failures_emit_notices_deliberate_is_silent(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: pytest.fail("must not assess on failure"))
    pd = tmp_path / "proj"
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)

    poller.dispatch_terminal(rec, {"state": "FAILED", "exit_code": "1:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(pd), project_mgr=mgr)
    poller.dispatch_terminal(rec, {"state": "NODE_FAIL", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(pd), project_mgr=mgr)
    cats = [n["category"] for n in _drained(pd)]
    assert cats == ["science_failure", "infra_failure"]

    # A user-initiated cancel must NOT toast.
    poller.dispatch_terminal(rec, {"state": "CANCELLED", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "cancelled"},
                              project_dir=str(pd), project_mgr=mgr)
    assert _drained(pd) == []


# --- P2 bounded auto-retry ---------------------------------------------------

def _retry_rec(tmp_path, restart_count=0):
    import json
    rec = _record_running()
    run_dir = tmp_path / "run"
    manifest_dir = run_dir / ".magnolia"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    (manifest_dir / "manifest.json").write_text(
        json.dumps({"command": "echo hi", "run_id": "r1"}))
    rec["remote"]["local_run_dir"] = str(run_dir)
    rec["remote"]["restart_count"] = restart_count
    rec["resources"] = {"ncores": 8, "memory": "8GB", "time_limit": "2:00:00",
                         "account": "acc", "qos": "", "partition": "part"}
    return rec


def test_dispatch_infra_failure_auto_retries_once(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    monkeypatch.setattr(poller, "ssh_slurm", _StubSshSlurm())
    submits = []
    def fake_submit(**kw):
        submits.append(kw)
        return {"success": True, "run_id": kw["restart_of"], "job_id": "999"}
    monkeypatch.setattr(poller.ssh_slurm, "submit", fake_submit,
                        raising=False)
    pd = tmp_path / "proj"
    rec = _retry_rec(tmp_path)
    cat = poller.dispatch_terminal(rec, {"state": "NODE_FAIL", "exit_code": "0:0",
                                          "terminal": True, "lifecycle": "failed"},
                                    project_dir=str(pd), project_mgr=mgr)
    assert cat == "infra_failure"
    assert len(submits) == 1
    kw = submits[0]
    assert kw["restart_of"] == "r1"
    assert kw["command"] == "echo hi"
    assert kw["working_dir"] == str(tmp_path / "run")
    assert kw["ncores"] == 8 and kw["memory"] == "8GB"
    assert kw["time_limit"] == "2:00:00" and kw["partition"] == "part"
    assert kw["account"] == "acc"
    # No failure flag: the run is in-flight again, not failed.
    assert not any(u["patch"].get("remote", {}).get("retry_recommended")
                   for u in mgr.updates)
    # The user is told a retry was issued.
    notices = _drained(pd)
    assert [n["category"] for n in notices] == ["infra_retry"]


def test_dispatch_infra_failure_bounded_after_first_restart(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    monkeypatch.setattr(poller, "ssh_slurm", _StubSshSlurm())
    submits = []
    monkeypatch.setattr(poller.ssh_slurm, "submit",
                        lambda **kw: submits.append(kw) or {"success": True},
                        raising=False)
    pd = tmp_path / "proj"
    rec = _retry_rec(tmp_path, restart_count=1)
    poller.dispatch_terminal(rec, {"state": "NODE_FAIL", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(pd), project_mgr=mgr)
    assert submits == []  # bounded: no second chance without a human
    assert any(u["patch"].get("remote", {}).get("retry_recommended") is True
               for u in mgr.updates)


def test_dispatch_infra_failure_retry_fails_falls_back(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    monkeypatch.setattr(poller, "ssh_slurm", _StubSshSlurm())
    monkeypatch.setattr(poller.ssh_slurm, "submit",
                        lambda **kw: {"success": False, "error": "ssh down"},
                        raising=False)
    pd = tmp_path / "proj"
    rec = _retry_rec(tmp_path)
    poller.dispatch_terminal(rec, {"state": "NODE_FAIL", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(pd), project_mgr=mgr)
    assert any(u["patch"].get("remote", {}).get("retry_recommended") is True
               for u in mgr.updates)


def test_dispatch_infra_failure_kill_switch(tmp_path, monkeypatch):
    mgr = _RecordingMgr()
    monkeypatch.setattr(poller, "ssh_slurm", _StubSshSlurm())
    submits = []
    monkeypatch.setattr(poller.ssh_slurm, "submit",
                        lambda **kw: submits.append(kw) or {"success": True},
                        raising=False)
    monkeypatch.setenv("MAGNOLIA_AUTO_RETRY", "0")
    pd = tmp_path / "proj"
    rec = _retry_rec(tmp_path)
    poller.dispatch_terminal(rec, {"state": "NODE_FAIL", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "failed"},
                              project_dir=str(pd), project_mgr=mgr)
    assert submits == []
    assert any(u["patch"].get("remote", {}).get("retry_recommended") is True
               for u in mgr.updates)


# --- P2 health peek (local gromacs early-fatal flag) -------------------------

def test_health_peek_flags_local_gromacs_fatal_once(tmp_path):
    import json as _json
    mgr = _RecordingMgr()
    pd = tmp_path / "proj"
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "md.log").write_text(
        "GROMACS runs fine...\nFatal error: 2 water molecules not found\n",
        encoding="utf-8")
    rec = {"run_id": "r1", "tool": "gromacs", "lifecycle": "running",
           "remote": {"scheduler": "local", "job_id": "pid_4242",
                      "local_run_dir": str(run_dir)}}
    poller._health_peek(rec, str(pd), mgr)
    health = [u for u in mgr.updates
              if u["patch"].get("remote", {}).get("health", {}).get("status")]
    assert len(health) == 1
    assert health[0]["patch"]["remote"]["health"]["pattern"] == "Fatal error"
    notices = _drained(pd)
    assert [n["category"] for n in notices] == ["health_warning"]
    # Idempotent: once the flag is persisted in the record (the real
    # update_run patches the YAML the sweep re-reads), a second peek is
    # silent. Simulate the persistence the real manager performs.
    rec["remote"]["health"] = {"status": "error_seen",
                               "pattern": "Fatal error",
                               "file": "md.log"}
    poller._health_peek(rec, str(pd), mgr)
    assert len([u for u in mgr.updates
                if u["patch"].get("remote", {}).get("health", {}).get("status")]) == 1
    assert _drained(pd) == []


def test_health_peek_ignores_non_gromacs_and_ssh_runs(tmp_path):
    mgr = _RecordingMgr()
    pd = tmp_path / "proj"
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "md.log").write_text("Fatal error: nope\n", encoding="utf-8")
    xtb_local = {"run_id": "r1", "tool": "xtb", "lifecycle": "running",
                 "remote": {"scheduler": "local", "job_id": "pid_1",
                            "local_run_dir": str(run_dir)}}
    gmx_ssh = {"run_id": "r2", "tool": "gromacs", "lifecycle": "running",
               "remote": {"scheduler": "ssh-slurm", "job_id": "42",
                          "local_run_dir": str(run_dir)}}
    poller._health_peek(xtb_local, str(pd), mgr)
    poller._health_peek(gmx_ssh, str(pd), mgr)
    assert mgr.updates == []
    assert _drained(pd) == []


def test_poll_jobs_polls_each_active_run(tmp_path, monkeypatch):
    pd = tmp_path / "proj"
    runs = pd / ".magnolia" / "runs"
    _write_run(runs, "r1", lifecycle="submitted", job_id="11")
    _write_run(runs, "r2", lifecycle="running",   job_id="22")
    _write_run(runs, "r_done", lifecycle="fetched", job_id="33")  # excluded

    seen_checks: list[str] = []
    def fake_check(*, job_id, cluster="azzurra", project_dir=None):
        seen_checks.append(job_id)
        return {"success": True, "state": "RUNNING", "lifecycle": "running",
                "terminal": False}
    monkeypatch.setattr(poller.ssh_slurm, "check", fake_check)
    monkeypatch.setattr(poller, "_PROJECT_MANAGER", _RecordingMgr())

    summary = poller.poll_jobs(str(pd))
    assert sorted(seen_checks) == ["11", "22"]
    assert summary["polled"] == 2
    assert summary["transitioned"] == 0


def test_poll_jobs_dispatches_terminal_runs(tmp_path, monkeypatch):
    pd = tmp_path / "proj"
    runs = pd / ".magnolia" / "runs"
    _write_run(runs, "r1", lifecycle="running", job_id="11")
    monkeypatch.setattr(poller.ssh_slurm, "check",
        lambda *, job_id, cluster="azzurra", project_dir=None:
            {"success": True, "state": "COMPLETED", "lifecycle": "completed",
             "terminal": True, "exit_code": "0:0"})
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller.ssh_slurm, "fetch", ssh.fetch)
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: {"overall": "pass"})
    monkeypatch.setattr(poller, "_PROJECT_MANAGER", _RecordingMgr())
    summary = poller.poll_jobs(str(pd))
    assert summary["polled"] == 1
    assert summary["transitioned"] == 1
    assert summary["assessed"] == 1
    assert ssh.fetch_calls == ["11"]


def test_poll_jobs_skips_when_lock_held(tmp_path, monkeypatch):
    """If a sweep is already running, return skipped without doing work."""
    pd = tmp_path / "proj"
    (pd / ".magnolia" / "runs").mkdir(parents=True)
    monkeypatch.setattr(poller.ssh_slurm, "check",
                        lambda **kw: pytest.fail("should not be called"))
    with poller._SWEEP_LOCK:
        summary = poller.poll_jobs(str(pd))
    assert summary == {"skipped": "busy"}


def test_poll_jobs_one_bad_run_does_not_abort_sweep(tmp_path, monkeypatch):
    pd = tmp_path / "proj"
    runs = pd / ".magnolia" / "runs"
    _write_run(runs, "ok",  lifecycle="submitted", job_id="11")
    _write_run(runs, "bad", lifecycle="submitted", job_id="22")

    def fake_check(*, job_id, **kw):
        if job_id == "22":
            raise RuntimeError("simulated network")
        return {"success": True, "state": "RUNNING", "lifecycle": "running",
                "terminal": False}
    monkeypatch.setattr(poller.ssh_slurm, "check", fake_check)
    monkeypatch.setattr(poller, "_PROJECT_MANAGER", _RecordingMgr())
    summary = poller.poll_jobs(str(pd))
    # ok still polled; bad counted as an error but not raising
    assert summary["polled"] == 1
    assert summary["errors"] == 1


def test_resolve_poll_interval_default_when_unset(monkeypatch):
    monkeypatch.delenv("MAGNOLIA_POLL_INTERVAL_MIN", raising=False)
    assert poller._resolve_poll_interval_seconds() == 5 * 60


def test_resolve_poll_interval_uses_env(monkeypatch):
    monkeypatch.setenv("MAGNOLIA_POLL_INTERVAL_MIN", "12")
    assert poller._resolve_poll_interval_seconds() == 12 * 60


def test_resolve_poll_interval_bad_value_falls_back(monkeypatch):
    monkeypatch.setenv("MAGNOLIA_POLL_INTERVAL_MIN", "nonsense")
    assert poller._resolve_poll_interval_seconds() == 5 * 60
    monkeypatch.setenv("MAGNOLIA_POLL_INTERVAL_MIN", "0")
    assert poller._resolve_poll_interval_seconds() == 5 * 60
    monkeypatch.setenv("MAGNOLIA_POLL_INTERVAL_MIN", "-3")
    assert poller._resolve_poll_interval_seconds() == 5 * 60


def test_poll_tick_never_raises(monkeypatch):
    monkeypatch.setattr(poller, "poll_jobs",
                        lambda pd: (_ for _ in ()).throw(RuntimeError("kaboom")))
    poller._poll_tick("/no/where")  # must not raise


def test_run_poll_timer_does_startup_sweep_before_sleep(monkeypatch):
    """The worker must call _poll_tick BEFORE the first sleep, so a freshly
    re-opened opencode reconciles immediately instead of after one interval."""
    monkeypatch.setattr(poller, "_resolve_poll_interval_seconds", lambda: 0.01)
    monkeypatch.setattr(poller, "PROJECT_DIR_FOR_TIMER", "/p")
    calls: list[str] = []
    def fake_tick(pd):
        calls.append(pd)
        if len(calls) >= 2:
            raise SystemExit  # break the loop after two ticks
    monkeypatch.setattr(poller, "_poll_tick", fake_tick)
    try:
        poller._run_poll_timer_background_worker()
    except SystemExit:
        pass
    assert calls[0] == "/p"   # first tick is the startup sweep
    assert len(calls) >= 2


def test_dispatch_success_passes_run_id_explicitly(tmp_path, monkeypatch):
    """When the poller's success path assesses a finished run, the assessment
    must update the EXISTING run YAML (keyed on the magnolia run_id), not
    create an orphan keyed on basename(local_run_dir)."""
    mgr = _RecordingMgr()
    # _RecordingMgr doesn't implement record_run, so add a stub:
    mgr.records = []
    def record_run(project_dir, *, run_id, tool, status=None,
                    metrics=None, quality_flags=None, errors_solved=None,
                    lifecycle=None, remote=None):
        mgr.records.append({"run_id": run_id, "tool": tool, "status": status})
        return f"/fake/{run_id}.yaml"
    mgr.record_run = record_run

    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    captured_run_ids: list[str] = []
    def fake_assess(*, run_dir, tool, exit_code, project_dir, project_mgr, run_id=None):
        captured_run_ids.append(run_id)
        return {"overall": "pass"}
    monkeypatch.setattr(poller, "assess_and_record", fake_assess)

    rec = _record_running()
    rec["run_id"] = "xtb_20260530_003349"  # magnolia run_id
    rec["remote"]["local_run_dir"] = str(tmp_path / "work_arbitrary")
    poller.dispatch_terminal(rec, {"state": "COMPLETED", "exit_code": "0:0",
                                    "terminal": True, "lifecycle": "completed"},
                              project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    # The explicit run_id must be the magnolia-generated one, not basename(local_run_dir)
    assert captured_run_ids == ["xtb_20260530_003349"]


def _local_rec(sentinel=None, job_id="local_999999_ab"):
    return {"run_id": "L1", "tool": "haddock3", "lifecycle": "running",
            "remote": {"scheduler": "local", "job_id": job_id,
                       "local_run_dir": "/some/dir", "exit_sentinel": sentinel}}


def test_check_local_terminal_sentinel_zero(tmp_path):
    s = tmp_path / "local_exit_code"; s.write_text("0\n")
    out = poller._check_local_terminal(_local_rec(str(s)))
    assert out == {"success": True, "terminal": True, "state": "COMPLETED", "exit_code": 0}


def test_check_local_terminal_sentinel_nonzero(tmp_path):
    s = tmp_path / "local_exit_code"; s.write_text("5\n")
    out = poller._check_local_terminal(_local_rec(str(s)))
    assert out["terminal"] is True and out["state"] == "FAILED" and out["exit_code"] == 5


def test_check_local_terminal_no_sentinel_pid_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(poller.os, "kill", lambda pid, sig: None)  # alive
    out = poller._check_local_terminal(_local_rec(str(tmp_path / "nope")))
    assert out == {"success": True, "terminal": False}


def test_check_local_terminal_no_sentinel_pid_dead(tmp_path, monkeypatch):
    def _dead(pid, sig):
        raise ProcessLookupError()
    monkeypatch.setattr(poller.os, "kill", _dead)
    out = poller._check_local_terminal(_local_rec(str(tmp_path / "nope")))
    assert out["terminal"] is True and out["state"] == "CRASHED"


def test_check_local_terminal_garbled_sentinel(tmp_path):
    # Partial-write race: sentinel file exists but content isn't a full int
    # yet. Must be treated as "not terminal yet" (retry), not a crash.
    s = tmp_path / "local_exit_code"; s.write_text("notanumber")
    out = poller._check_local_terminal(_local_rec(str(s)))
    assert out == {"success": True, "terminal": False}


def _fail_if_called(*a, **k):
    raise AssertionError("ssh_slurm.fetch must NOT be called for a local run")


class _FakeMgr:
    """Records update_run patches so tests can assert the terminal lifecycle."""
    def __init__(self):
        self.patches = []
    def update_run(self, project_dir, run_id, patch):
        self.patches.append(patch)


def test_scan_active_includes_local_running(tmp_path):
    pd = tmp_path; runs = pd / ".magnolia" / "runs"; runs.mkdir(parents=True)
    _write_run(runs, "r_ssh", lifecycle="running", scheduler="ssh-slurm", job_id="100")
    _write_run(runs, "r_loc", lifecycle="running", scheduler="local", job_id="local_1_ab")
    ids = {r["run_id"] for r in poller._scan_active_runs(str(pd))}
    assert {"r_ssh", "r_loc"} <= ids


def test_scan_active_excludes_terminal_local(tmp_path):
    # A completed local run (lifecycle not in {submitted,running}) must NOT be
    # re-scanned — otherwise the poller re-assesses it every tick.
    pd = tmp_path; runs = pd / ".magnolia" / "runs"; runs.mkdir(parents=True)
    _write_run(runs, "r_done", lifecycle="completed", scheduler="local", job_id="local_1_ab")
    assert [r for r in poller._scan_active_runs(str(pd)) if r["run_id"] == "r_done"] == []


def test_dispatch_local_success_assess_sets_lifecycle_no_fetch(tmp_path, monkeypatch):
    ssh = type("S", (), {"fetch": staticmethod(lambda **k: _fail_if_called())})()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    calls = {}
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **k: calls.update(assessed=True))
    mgr = _FakeMgr()
    rec = {"run_id": "L1", "tool": "haddock3",
           "remote": {"scheduler": "local", "job_id": "local_1_ab",
                      "local_run_dir": str(tmp_path)}}
    cat = poller.dispatch_terminal(rec, {"state": "COMPLETED", "exit_code": 0,
                                         "terminal": True},
                                   project_dir=str(tmp_path), project_mgr=mgr)
    assert cat == "success"
    assert calls.get("assessed") is True
    # a terminal lifecycle was written so the run stops being re-scanned
    assert any(p.get("lifecycle") == "completed" for p in mgr.patches)


def test_dispatch_local_failure_capture_no_fetch(tmp_path, monkeypatch):
    ssh = type("S", (), {"fetch": staticmethod(lambda **k: _fail_if_called())})()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    calls = {}
    monkeypatch.setattr(poller, "capture_failure", lambda **k: calls.update(cap=True))
    rec = {"run_id": "L1", "tool": "haddock3",
           "remote": {"scheduler": "local", "job_id": "local_1_ab",
                      "local_run_dir": str(tmp_path)}}
    cat = poller.dispatch_terminal(rec, {"state": "FAILED", "exit_code": 5,
                                         "terminal": True},
                                   project_dir=str(tmp_path), project_mgr=_FakeMgr())
    assert cat == "science_failure" and calls.get("cap") is True


def test_poll_jobs_local_e2e_completes_and_does_not_reloop(tmp_path, monkeypatch):
    """Drives the whole local chain through poll_jobs() with no stubbed
    dispatch_terminal: scan -> local terminal check (sentinel) -> dispatch ->
    terminal-lifecycle write. Pins two guarantees end-to-end:
      1. a completed local run's on-disk YAML ends up lifecycle == "completed"
         (proving the chain wires together and check_run_status will trust it,
         per FIX 1), and
      2. a second poll_jobs() sweep does NOT re-invoke assess_and_record,
         because the now-completed run is excluded by _scan_active_runs — the
         no-re-loop guarantee FIX 2 protects, verified end-to-end rather than
         only at the dispatch_terminal unit level."""
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    run_dir = tmp_path / "rundir"
    run_dir.mkdir()
    sentinel = run_dir / "local_exit_code"
    sentinel.write_text("0")

    pm = ProjectManager(global_base=tmp_path / ".global")
    run_id = "haddock3_e2e_1"
    pm.record_run(
        project_dir=str(project_dir),
        run_id=run_id,
        tool="haddock3",
        status=None,
        lifecycle="running",
        remote={
            "scheduler": "local",
            "job_id": "local_999999_x",
            "local_run_dir": str(run_dir),
            "exit_sentinel": str(sentinel),
        },
    )

    monkeypatch.setattr(poller, "_PROJECT_MANAGER", pm)
    assess_calls: list[dict] = []
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: assess_calls.append(kw))

    summary = poller.poll_jobs(str(project_dir))
    assert summary["polled"] == 1
    assert summary["transitioned"] == 1
    assert len(assess_calls) == 1

    rec = pm.get_run(str(project_dir), run_id)
    assert rec["lifecycle"] == "completed"

    # Second sweep: the run is now terminal, so _scan_active_runs must
    # exclude it — no re-check, no re-dispatch, no re-assess.
    summary2 = poller.poll_jobs(str(project_dir))
    assert summary2["polled"] == 0
    assert len(assess_calls) == 1


def test_dispatch_completed_uses_remote_assessment(tmp_path, monkeypatch):
    """A remote assessment succeeds: no fetch, no local assess, source=remote."""
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: pytest.fail("must not assess locally"))
    calls = []
    def fake_remote(**kw):
        calls.append(kw)
        return {"ok": True, "assessment": {"overall": "pass",
                                            "metrics": {"cluster_count": 1},
                                            "quality_flags": []}}
    monkeypatch.setattr(poller, "_REMOTE_ASSESS", fake_remote)
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    category = poller.dispatch_terminal(
        rec, {"state": "COMPLETED", "exit_code": "0:0",
              "terminal": True, "lifecycle": "completed"},
        project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert category == "success"
    assert calls and calls[0]["cluster"] == "azzurra"
    assert ssh.fetch_calls == []
    assert any(u["patch"].get("remote", {}).get("assessment_source") == "remote"
               for u in mgr.updates)
    assert any(u["patch"].get("status") == "pass" for u in mgr.updates)


def test_dispatch_completed_ask_fetches_and_assesses_locally(tmp_path, monkeypatch):
    """assessment_mode=ask: nothing runs on the site; the results still come home."""
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    monkeypatch.setattr(poller.remote_assessment, "assessment_mode_for",
                        lambda cluster: "ask")
    monkeypatch.setattr(poller, "_REMOTE_ASSESS",
                        lambda **kw: pytest.fail("must not run on the site"))
    assessed = []
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: assessed.append(kw) or {"overall": "pass"})
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    category = poller.dispatch_terminal(
        rec, {"state": "COMPLETED", "exit_code": "0:0",
              "terminal": True, "lifecycle": "completed"},
        project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert category == "success"
    assert ssh.fetch_calls == ["777"]
    assert assessed
    assert any(u["patch"].get("remote", {}).get("assessment_source") == "local"
               for u in mgr.updates)
    assert not any(u["patch"].get("remote", {}).get("assessment_pending") == "human"
                   for u in mgr.updates)


def test_dispatch_remote_exception_falls_back_to_fetch(tmp_path, monkeypatch):
    """A remote assessment that raises must not escape dispatch_terminal."""
    mgr = _RecordingMgr()
    ssh = _StubSshSlurm()
    monkeypatch.setattr(poller, "ssh_slurm", ssh)
    def boom(**kw):
        raise RuntimeError("boom")
    monkeypatch.setattr(poller, "_REMOTE_ASSESS", boom)
    assessed = []
    monkeypatch.setattr(poller, "assess_and_record",
                        lambda **kw: assessed.append(kw) or {"overall": "pass"})
    rec = _record_running()
    rec["remote"]["local_run_dir"] = str(tmp_path)
    category = poller.dispatch_terminal(
        rec, {"state": "COMPLETED", "exit_code": "0:0",
              "terminal": True, "lifecycle": "completed"},
        project_dir=str(tmp_path / "proj"), project_mgr=mgr)
    assert category == "success"
    assert ssh.fetch_calls == ["777"]
    assert assessed
