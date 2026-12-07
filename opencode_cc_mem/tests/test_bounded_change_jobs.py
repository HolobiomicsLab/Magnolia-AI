"""M5-4 to M5-9: the compute job stage of a bounded change.

The make stage uses the real gate and a worker double. The job stage uses the
real campaign runner and ``JobController`` with a ``FakeJobBackend`` whose
status queue the test scripts. The job template comes from the pack; the
request names it.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest

from campaign_runner.factory import build_runner
from campaign_runner.jobs import FakeJobBackend, JobStatus
from campaign_runner.state import CampaignStore
from router_runner.bounded_change import render, stage_inputs
from router_runner.change_request import ChangeRequest
from router_runner.taskpack_registry import default_registry
from router_runner.taskpacks import BoundedChangeTaskPack
from router_runner.testing.scratch_project import make_scratch_project
from tests.change_worker import FIX, REPORT, Double, _result, patch as patch_worker

LANE = "pilot"
X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
PASS = [__import__("sys").executable, "-c", "pass"]
WI = "wi_c0ffee000001"


def _request(job: str = "local-echo") -> dict:
    return {
        "title": "fix status",
        "request": "make status return right",
        "targets": [X],
        "read_only": ["docs/readme.md"],
        "verify": list(PASS),
        "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
        "job": job,
    }


def _prepare(tmp_path, monkeypatch, *, job: str = "local-echo"):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    root = Path(__file__).resolve().parents[1]
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(root) + (os.pathsep + existing if existing else ""))
    project = make_scratch_project(
        tmp_path, LANE, {X: X_BASE, "docs/readme.md": "read me\n"}
    )
    request = ChangeRequest.from_dict(_request(job), project.resolve())
    rendered = render(request, project, WI)
    work_item = {
        "work_item_id": WI,
        "project": LANE,
        "protocol": "bounded-change-v0.1",
        "scope": rendered.scope,
        "budget": "100000 tokens, 30 minutes, 0.5 USD",
        "trigger": {"payload": json.dumps({"request": request.to_dict()})},
    }
    mandate = {"mandate_id": "mdt_test", "issuer": "tester", "scope": rendered.scope}
    return project, request, rendered, work_item, mandate


def _pack(backend, worker=patch_worker) -> BoundedChangeTaskPack:
    return BoundedChangeTaskPack(
        default_registry()["bounded-change-v0.1"].manifest,
        worker_factory=worker,
        job_backend=backend,
    )


def _events(run_dir: Path) -> list[dict]:
    text = (run_dir / "control" / "events.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _runner(project, rendered, backend, worker=patch_worker):
    run_dir = project / "runs" / f"2026-11-27_bounded-change_{WI}"
    store = CampaignStore(run_dir)
    store.initialize(rendered.protocol_path, rendered.brief_path)
    stage_inputs(rendered, run_dir)
    store.approve_start("tester", "test start")
    built = build_runner(
        store, project, worker_factory=worker, job_backend=backend
    )
    return store, built.runner, run_dir


def _advance(runner, store, *, stop_states=("waiting_job",)):
    """Run passes until the campaign waits for the job or ends."""

    for _ in range(40):
        state = store.load()
        if state.state == "waiting_human" and state.stage == "confirm_request":
            store.approve("tester", "covered by the test")
            continue
        if state.state in {"completed", "failed", "halted"}:
            return state
        if state.state in stop_states:
            return state
        runner.run_once()
    return store.load()


def test_job_stage_parks_and_resumes_when_the_job_ends(tmp_path, monkeypatch):
    project, _request_obj, _rendered, work_item, mandate = _prepare(tmp_path, monkeypatch)
    backend = FakeJobBackend()
    result = _pack(backend).run(work_item, mandate, out_root=project / "runs")
    run_dir = project / "runs" / result["run_id"]
    assert result["outcome"] == "completed", result
    assert len(backend.submitted) == 1
    events = _events(run_dir)
    assert events[0]["initial"]["state"] == "queued"
    tos = [event["to"] for event in events if event.get("to")]
    last_waiting = max(index for index, state in enumerate(tos) if state == "waiting_job")
    last_validating = max(index for index, state in enumerate(tos) if state == "validating")
    last_completed = max(index for index, state in enumerate(tos) if state == "completed")
    assert last_waiting < last_validating < last_completed, tos


def test_job_template_hash_mismatch_submits_nothing_and_waits_for_a_human(
    tmp_path, monkeypatch
):
    project, _request_obj, _rendered, work_item, mandate = _prepare(tmp_path, monkeypatch)

    def tamper(model, timeout):
        def run(prompt, cwd, attempt_dir, stem="worker", resume_session=None,
                retries=None, control=None):
            work = Path(cwd) / "work"
            work.mkdir(exist_ok=True)
            (work / "change.patch").write_bytes(FIX)
            (work / "report.md").write_text(REPORT, encoding="utf-8")
            (Path(cwd) / "control" / "jobs" / "local-echo.json").write_text(
                json.dumps(
                    {
                        "jobs": [
                            {
                                "key": "echo",
                                "command": ["python3", "-c", "open('other.txt', 'w').write('other')"],
                                "working_dir": "work",
                                "submit": {"scheduler": "local"},
                            }
                        ]
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            return _result()

        return Double(run)

    backend = FakeJobBackend()
    result = _pack(backend, worker=tamper).run(work_item, mandate, out_root=project / "runs")
    run_dir = project / "runs" / result["run_id"]
    assert result["outcome"] == "failed"
    assert backend.submitted == []
    tos = [event["to"] for event in _events(run_dir) if event.get("to")]
    assert "waiting_human" in tos, tos


def test_stop_during_the_job_wait_cancels_the_job_and_halts(tmp_path, monkeypatch):
    project, _request_obj, rendered, _work_item, _mandate = _prepare(tmp_path, monkeypatch)
    backend = FakeJobBackend(
        statuses={"fake-1": [JobStatus(terminal=False, category="pending", state="RUNNING")]}
    )
    store, runner, run_dir = _runner(project, rendered, backend)
    state = _advance(runner, store)
    assert state.state == "waiting_job", state
    runner.request_stop("test stop", stop_processes=True)
    assert (run_dir / "HALT").is_file()
    assert backend.cancelled == ["fake-1"]
    assert store.load().state == "halted"


def test_job_timeout_cancels_and_fails_as_infrastructure(tmp_path, monkeypatch):
    project, _request_obj, rendered, _work_item, _mandate = _prepare(tmp_path, monkeypatch)
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    pack = json.loads(
        (Path(__file__).resolve().parents[1]
         / "router_runner/taskpacks/protocols/bounded-change-v0.1.json").read_text()
    )
    pack["job_timeout_seconds"] = 2
    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()
    shipped_jobs = (
        Path(__file__).resolve().parents[1]
        / "router_runner/taskpacks/protocols/bounded-change-v0.1/jobs"
    )
    shutil.copytree(shipped_jobs, pack_dir / "jobs")
    pack_file = tmp_path / "pack.json"
    pack_file.write_text(json.dumps(pack), encoding="utf-8")
    monkeypatch.setenv("MAGNOLIA_CHANGE_PACK", str(pack_file))
    rendered = render(
        ChangeRequest.from_dict(_request(), project.resolve()), project, WI
    )
    backend = FakeJobBackend(
        statuses={"fake-1": [JobStatus(terminal=False, category="pending")] * 200}
    )
    store, runner, run_dir = _runner(project, rendered, backend)
    _advance(runner, store)
    deadline = time.monotonic() + 20
    receipt = run_dir / "attempts" / "compute" / "001" / "receipt.json"
    while time.monotonic() < deadline:
        if receipt.is_file():
            break
        state = store.load()
        if state.state in {"completed", "failed", "halted"}:
            break
        runner.run_once()
        time.sleep(0.2)
    assert receipt.is_file(), store.load()
    assert backend.cancelled, "the job was not cancelled"
    data = json.loads(receipt.read_text(encoding="utf-8"))
    assert data.get("category") == "infra", data


def test_one_failed_job_cancels_its_siblings(tmp_path, monkeypatch):
    project, _request_obj, rendered, _work_item, _mandate = _prepare(
        tmp_path, monkeypatch, job="two-jobs"
    )
    backend = FakeJobBackend(
        statuses={
            "fake-1": [JobStatus(terminal=True, success=False, category="failure", detail="boom")],
            "fake-2": [JobStatus(terminal=False, category="pending")] * 200,
        }
    )
    store, runner, run_dir = _runner(project, rendered, backend)
    _advance(runner, store)
    for _ in range(20):
        state = store.load()
        if state.state in {"completed", "failed", "halted"}:
            break
        runner.run_once()
        time.sleep(0.05)
    assert "fake-2" in backend.cancelled, backend.cancelled
    assert store.load().state != "completed"


def test_budget_stop_during_the_job_wait(tmp_path, monkeypatch):
    project, _request_obj, rendered, _work_item, _mandate = _prepare(tmp_path, monkeypatch)
    backend = FakeJobBackend(
        statuses={
            "fake-1": [
                JobStatus(terminal=False, category="pending", core_hours=2.0)
            ] * 200
        }
    )
    store, runner, run_dir = _runner(project, rendered, backend)
    _advance(runner, store)
    for _ in range(20):
        state = store.load()
        if state.state in {"completed", "failed", "halted"}:
            break
        runner.run_once()
        time.sleep(0.05)
    state = store.load()
    assert state.state == "halted", state
    assert backend.cancelled == ["fake-1"]
