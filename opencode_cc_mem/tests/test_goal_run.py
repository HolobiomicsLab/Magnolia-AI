"""G3: the goal backend over the front change path."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from router_runner.goal_backend import (
    BackendError,
    FrontChangeBackend,
    _receipt_error,
    _usage_from_receipt,
)
from router_runner.goal_driver import Approval, GoalDriver, Proposal, Usage
from router_runner.goal_schema import load_goal
from router_runner.testing.scratch_project import make_scratch_project

GOAL_TEST = """\
import importlib.util
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "src" / "app.py"
spec = importlib.util.spec_from_file_location("app", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
raise SystemExit(0 if module.VALUE == 0 else 1)
"""

SCORE = """\
import importlib.util
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "src" / "app.py"
spec = importlib.util.spec_from_file_location("app", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(module.VALUE)
"""


def _project(tmp_path, value=3):
    return make_scratch_project(
        tmp_path,
        "pilot",
        {
            "src/app.py": f"VALUE = {value}\n",
            "other.py": "OTHER = 1\n",
            "tests/goal_test.py": GOAL_TEST,
            "tools/goal_score.py": SCORE,
        },
    )


def _goal():
    return {
        "schema": 1,
        "goal": "drive the score to zero",
        "allowed": {
            "targets": ["src/app.py"],
            "read_only": ["tests/**", "tools/**"],
            "forbid": [
                "agent.json",
                "opencode.json",
                "GOAL.md",
                ".magnolia/**",
                "inbox/**",
                "tests/**",
                "tools/**",
            ],
        },
        "goal_test": {
            "argv": [sys.executable, "tests/goal_test.py"],
            "timeout_seconds": 30,
            "score_argv": [sys.executable, "tools/goal_score.py"],
            "metric": {"name": "score", "direction": "min", "target": 0},
        },
        "goal_test_files": ["tests/**", "tools/goal_score.py"],
        "budget": {
            "max_rounds": 6,
            "max_tokens": 200_000,
            "max_cost_usd": 0.5,
            "max_wall_minutes": 120,
            "max_jobs": 18,
        },
        "proposer": {
            "model": "opencode-go/deepseek-v4.1-flash",
            "agent": "project-reader",
        },
        "evaluator": {
            "model": "opencode-go/deepseek-v4.1-flash",
            "agent": "project-reader",
        },
        "approval": "per_round",
        "kill": {
            "no_progress_rounds": 3,
            "repeated_failures": 2,
            "goal_test_failures": 2,
        },
    }


def _proposal():
    return {
        "kind": "bounded_change",
        "request": {
            "title": "fix app",
            "request": "set VALUE to 0",
            "targets": ["src/app.py"],
            "read_only": ["tests/goal_test.py", "tools/goal_score.py"],
            "verify": [sys.executable, "-m", "pytest", "-q"],
            "budget": {
                "max_tokens": 50_000,
                "max_wall_minutes": 20,
                "max_cost_usd": 0.2,
            },
        },
    }


class FakeProposer:
    def propose(self, goal, state, records):
        return Proposal(_proposal())

    def evaluate(self, goal, state, result):
        from router_runner.goal_driver import Evaluation

        return Evaluation(summary="no change yet")


class FakeGateway:
    """In-memory stand-in for the front. Records every call it receives."""

    def __init__(self):
        self.items: dict[str, dict] = {}
        self.by_event: dict[str, dict] = {}
        self.nonces: dict[str, str] = {}
        self.log: list[tuple] = []
        self.counter = 0

    def _new(self, kind, of=None):
        self.counter += 1
        work_item = f"wi_{kind}_{self.counter}"
        nonce = f"nonce{self.counter}"
        self.items[work_item] = {
            "kind": kind,
            "of": of,
            "state": "candidate",
            "receipt": None,
            "error": None,
        }
        self.nonces[work_item] = nonce
        return {
            "work_item": work_item,
            "nonce": nonce,
            "content_hash": f"hash{self.counter}",
        }

    def submit(self, lane, request_file, *, source_event_id, root):
        self.log.append(("submit", source_event_id))
        if source_event_id not in self.by_event:
            self.by_event[source_event_id] = self._new("make")
        return self.by_event[source_event_id]

    def apply(self, lane, change_work_item, *, root):
        self.log.append(("apply", change_work_item))
        answer = self._new("apply", of=change_work_item)
        receipt = self.items[change_work_item].get("receipt") or {}
        answer["patch_sha256"] = receipt.get("patch_sha256")
        return answer

    def rollback(self, lane, apply_work_item, *, root):
        self.log.append(("rollback", apply_work_item))
        return self._new("rollback", of=apply_work_item)

    def approve(self, lane, work_item, nonce, *, root):
        self.log.append(("approve", work_item, nonce))
        self.items[work_item]["state"] = "queued"
        return {"state": "queued"}

    def run(self, lane, work_item, *, root):
        self.log.append(("run", work_item))
        self.items[work_item]["state"] = "running"
        return {"started": True}

    def status(self, lane, work_item, *, root):
        item = self.items.get(work_item)
        if item is None:
            raise BackendError(f"unknown Work Item: {work_item}")
        receipt = item["receipt"]
        return {
            "state": item["state"],
            "receipt": receipt,
            "error": _receipt_error(receipt) if receipt else None,
            "wall_minutes": item.get("wall_minutes", 0.0),
        }

    def stop(self, lane, work_item, *, root):
        self.log.append(("stop", work_item))
        self.items[work_item]["state"] = "stopped"
        return {"state": "stopped"}

    def pending_nonce(self, lane, work_item, *, root):
        return self.nonces.get(work_item)

    # test helpers
    def complete(self, work_item, *, usage=None, patch="patch-1"):
        self.items[work_item]["state"] = "completed"
        self.items[work_item]["receipt"] = {
            "usage": usage or {},
            "patch_sha256": patch,
        }

    def calls(self, verb):
        return [entry for entry in self.log if entry[0] == verb]


def _backend(project, gateway=None):
    gateway = gateway or FakeGateway()
    backend = FrontChangeBackend(
        project,
        gateway=gateway,
        store_root=Path(project) / ".magnolia" / "goals" / "pilot",
    )
    return backend, gateway


def _driver(project, backend):
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    return GoalDriver.create(
        project, "pilot", goal_file, proposer=FakeProposer(), backend=backend
    )


def _approve_work(driver, backend):
    """The human door: approve the engine Work Item of the pending step."""

    pending = driver.store.load_state().get("pending_approval") or {}
    work_item = pending.get("work_item")
    if work_item:
        backend.approve_work_item(work_item)


def _to(driver, until):
    for _ in range(40):
        phase = driver.step()
        if phase == until:
            return phase
    raise AssertionError(f"the driver did not reach {until}")


# G3-1


def test_the_approved_make_runs_through_the_change_executor(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    driver = _driver(project, backend)
    driver.open()
    try:
        assert _to(driver, "waiting_make_approval") == "waiting_make_approval"
        driver.approve("make", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_make"
        assert driver.step() == "running_make"
        runs = gateway.calls("run")
        assert len(runs) == 1
        started = runs[0][1]
        approves = gateway.calls("approve")
        assert approves[0][1] == started
        assert gateway.items[started]["kind"] == "make"
    finally:
        driver.close()


# G3-2


def test_the_approved_apply_runs_after_the_make(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    driver = _driver(project, backend)
    driver.open()
    try:
        assert _to(driver, "waiting_make_approval") == "waiting_make_approval"
        driver.approve("make", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_make"
        assert driver.step() == "running_make"
        make_wi = gateway.calls("run")[-1][1]
        gateway.complete(make_wi, patch="patch-abc")
        assert driver.step() == "make_done"
        assert driver.step() == "waiting_apply_approval"
        assert gateway.calls("apply")[-1][1] == make_wi
        apply_items = [
            work_item
            for work_item, item in gateway.items.items()
            if item["kind"] == "apply"
        ]
        assert len(apply_items) == 1
        assert gateway.items[apply_items[0]]["of"] == make_wi
        assert driver._make_patch == "patch-abc"
    finally:
        driver.close()


# G3-11


def test_resume_during_a_job_does_not_duplicate_it(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    driver = _driver(project, backend)
    driver.open()
    try:
        assert _to(driver, "waiting_make_approval") == "waiting_make_approval"
        driver.approve("make", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_make"
        assert driver.step() == "running_make"
    finally:
        driver.close()
    fresh = GoalDriver(project, "pilot", proposer=FakeProposer(), backend=backend)
    fresh.open()
    try:
        assert fresh.step() == "running_make"
        assert len(gateway.calls("submit")) == 1
        assert len(gateway.calls("run")) == 1
        assert len(gateway.calls("approve")) == 1
    finally:
        fresh.close()


# G3-14


def test_stop_writes_a_stop_record_and_cancels_the_job(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    driver = _driver(project, backend)
    driver.open()
    try:
        assert _to(driver, "waiting_make_approval") == "waiting_make_approval"
        driver.approve("make", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_make"
        assert driver.step() == "running_make"
        running = gateway.calls("run")[-1][1]
        driver.store.stop_path.write_text("stop\n", encoding="utf-8")
        assert driver.step() == "stopped"
        assert gateway.calls("stop")[-1][1] == running
        record = json.loads(
            (driver.store.round_dir(1) / "record.json").read_text(encoding="utf-8")
        )
        assert record["decision"] == "stop"
    finally:
        driver.close()


# Backend unit tests


def test_backend_maps_the_engine_states(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    goal = load_goal(goal_file, project)
    approval = backend.create_make(goal, _proposal(), 1)
    for engine_state, expected in (
        ("candidate", "queued"),
        ("queued", "queued"),
        ("running", "running"),
        ("waiting_job", "running"),
        ("completed", "completed"),
        ("failed", "failed"),
        ("stopped", "failed"),
    ):
        gateway.items[approval.work_item]["state"] = engine_state
        assert backend.status(approval.work_item).state == expected


def test_backend_reads_usage_from_the_receipt(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    usage = _usage_from_receipt(
        {
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "reasoning_tokens": 1,
                "cache_read_tokens": 2,
                "cache_write_tokens": 1,
                "cost_usd": 0.004,
            }
        }
    )
    assert usage.tokens == 19
    assert usage.cost_usd == 0.004
    assert _usage_from_receipt(None) == Usage()


def test_backend_reuses_the_work_item_after_a_restart(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    goal = load_goal(goal_file, project)
    first = backend.create_make(goal, _proposal(), 1)
    fresh = FrontChangeBackend(
        project,
        gateway=gateway,
        store_root=Path(project) / ".magnolia" / "goals" / "pilot",
    )
    second = fresh.create_make(goal, _proposal(), 1)
    assert second.work_item == first.work_item
    assert second.nonce == first.nonce
    assert len(gateway.calls("submit")) == 1


def test_backend_fails_when_the_gateway_returns_no_nonce(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    goal = load_goal(goal_file, project)
    original = gateway.submit

    def no_nonce(lane, request_file, *, source_event_id, root):
        answer = original(
            lane, request_file, source_event_id=source_event_id, root=root
        )
        return {**answer, "nonce": None}

    gateway.submit = no_nonce
    with pytest.raises(BackendError, match="nonce"):
        backend.create_make(goal, _proposal(), 1)


def test_the_round_records_the_goal_test_and_the_receipt_usage(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    driver = _driver(project, backend)
    driver.open()
    try:
        assert _to(driver, "waiting_make_approval") == "waiting_make_approval"
        driver.approve("make", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_make"
        assert driver.step() == "running_make"
        make_wi = gateway.calls("run")[-1][1]
        gateway.complete(
            make_wi,
            usage={"input_tokens": 100, "output_tokens": 50, "cost_usd": 0.01},
        )
        assert driver.step() == "make_done"
        assert driver.step() == "waiting_apply_approval"
        driver.approve("apply", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_apply"
        assert driver.step() == "running_apply"
        Path(project, "src", "app.py").write_text("VALUE = 0\n", encoding="utf-8")
        apply_wi = [
            work_item
            for work_item, item in gateway.items.items()
            if item["kind"] == "apply"
        ][0]
        gateway.complete(
            apply_wi,
            usage={"input_tokens": 10, "output_tokens": 5, "cost_usd": 0.002},
        )
        assert driver.step() == "apply_done"
        assert driver.step() == "evaluating"
        assert driver.step() == "completed"
        state = driver.store.load_state()
        assert state["budget_used"]["tokens"] == 165
        assert round(state["budget_used"]["cost_usd"], 6) == 0.012
        goal_test = json.loads(
            (driver.store.round_dir(1) / "goal-test.json").read_text(encoding="utf-8")
        )
        assert goal_test["exit"] == 0
        record = json.loads(
            (driver.store.round_dir(1) / "record.json").read_text(encoding="utf-8")
        )
        assert record["decision"] == "complete"
        assert record["make"]["work_item"] == make_wi
        assert record["apply"]["work_item"] == apply_wi
        assert record["proposal_sha256"]
    finally:
        driver.close()


GOAL_TEST_X = """\
from pathlib import Path

text = Path("analysis/x.py").read_text(encoding="utf-8")
raise SystemExit(0 if "return 'right'" in text else 1)
"""

SCORE_X = """\
print(3)
"""


def _goal_x():
    return {
        "schema": 1,
        "goal": "make status return right",
        "allowed": {
            "targets": ["analysis/x.py"],
            "read_only": ["tests/**", "tools/**"],
            "forbid": [
                "agent.json",
                "opencode.json",
                "GOAL.md",
                ".magnolia/**",
                "inbox/**",
                "tests/**",
                "tools/**",
            ],
        },
        "goal_test": {
            "argv": [sys.executable, "tests/goal_test_x.py"],
            "timeout_seconds": 30,
            "score_argv": [sys.executable, "tools/goal_score.py"],
            "metric": {"name": "score", "direction": "min", "target": 0},
        },
        "goal_test_files": ["tests/**", "tools/goal_score.py"],
        "budget": {
            "max_rounds": 6,
            "max_tokens": 200_000,
            "max_cost_usd": 0.5,
            "max_wall_minutes": 120,
            "max_jobs": 18,
        },
        "proposer": {
            "model": "opencode-go/deepseek-v4.1-flash",
            "agent": "project-reader",
        },
        "evaluator": {
            "model": "opencode-go/deepseek-v4.1-flash",
            "agent": "project-reader",
        },
        "approval": "per_round",
        "kill": {
            "no_progress_rounds": 3,
            "repeated_failures": 2,
            "goal_test_failures": 2,
        },
    }


class ProposerX:
    def propose(self, goal, state, records):
        return Proposal(
            {
                "kind": "bounded_change",
                "request": {
                    "title": "make status right",
                    "request": "change the return value",
                    "targets": ["analysis/x.py"],
                    "read_only": ["tests/goal_test_x.py", "tools/goal_score.py"],
                    "verify": [sys.executable, "-c", "pass"],
                    "budget": {
                        "max_tokens": 50_000,
                        "max_wall_minutes": 20,
                        "max_cost_usd": 0.2,
                    },
                },
            }
        )

    def evaluate(self, goal, state, result):
        from router_runner.goal_driver import Evaluation

        return Evaluation()


def test_the_backend_runs_a_real_make_through_the_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv(
        "MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only"
    )
    monkeypatch.setenv("MAGNOLIA_CHANGE_WORKER_FACTORY", "tests.change_worker:patch")
    monkeypatch.delenv("MAGNOLIA_CHANGE_PACK", raising=False)
    monkeypatch.delenv("MAGNOLIA_OPENCODE_SERVER", raising=False)

    project = make_scratch_project(
        tmp_path,
        "pilot",
        {
            "analysis/x.py": "def status():\n    return 'wrong'\n",
            "tests/goal_test_x.py": GOAL_TEST_X,
            "tools/goal_score.py": SCORE_X,
        },
    )
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal_x()), encoding="utf-8")
    backend = FrontChangeBackend(
        project,
        root=tmp_path,
        store_root=Path(project) / ".magnolia" / "goals" / "pilot",
    )
    driver = GoalDriver.create(
        project, "pilot", goal_file, proposer=ProposerX(), backend=backend
    )
    driver.open()
    try:
        assert _to(driver, "waiting_make_approval") == "waiting_make_approval"
        driver.approve("make", driver.pending_nonce())
        _approve_work(driver, backend)
        assert driver.step() == "approved_make"
        assert driver.step() == "running_make"

        deadline = time.monotonic() + 90
        phase = "running_make"
        while time.monotonic() < deadline and phase == "running_make":
            time.sleep(0.2)
            phase = driver.step()
        assert phase == "make_done", phase

        state = driver.store.load_state()
        assert state["budget_used"]["jobs"] == 1
        work_items = json.loads(
            (
                Path(project)
                / ".magnolia"
                / "goals"
                / "pilot"
                / "backend"
                / "work-items.json"
            ).read_text(encoding="utf-8")
        )
        assert "1:make" in work_items
        usage = backend.usage(work_items["1:make"]["work_item"])
        assert usage.wall_minutes > 0
        # The make ran on the campaign copy, not the real file.
        assert (Path(project) / "analysis" / "x.py").read_text(
            encoding="utf-8"
        ) == "def status():\n    return 'wrong'\n"
    finally:
        driver.close()


def _goal_object(project):
    goal_file = Path(project) / "goal.json"
    goal_file.write_text(json.dumps(_goal()), encoding="utf-8")
    return load_goal(goal_file, project)


def test_start_refuses_a_candidate_and_is_idempotent_when_running(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal = _goal_object(project)
    approval = backend.create_make(goal, _proposal(), 1)
    with pytest.raises(BackendError, match="approve it first"):
        backend.start(approval.work_item)
    assert gateway.calls("run") == []
    backend.approve_work_item(approval.work_item)
    backend.start(approval.work_item)
    assert len(gateway.calls("run")) == 1
    backend.start(approval.work_item)
    assert len(gateway.calls("run")) == 1


def test_rollback_retry_creates_a_fresh_work_item(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal = _goal_object(project)
    apply = Approval("wi_apply", "nonce-apply", "hash-apply", "apply")
    first = backend.create_rollback(goal, apply, 1)
    gateway.complete(first.work_item)
    second = backend.create_rollback(goal, apply, 1)
    assert second.work_item != first.work_item
    assert len(gateway.calls("rollback")) == 2


def test_create_apply_refuses_a_different_patch(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal = _goal_object(project)
    make = backend.create_make(goal, _proposal(), 1)
    gateway.complete(make.work_item, patch="patch-real")
    with pytest.raises(BackendError, match="different patch"):
        backend.create_apply(goal, make, "patch-other", 1)


def test_status_reports_the_receipt_reason_and_unknown_items(tmp_path):
    project = _project(tmp_path)
    backend, gateway = _backend(project)
    goal = _goal_object(project)
    approval = backend.create_make(goal, _proposal(), 1)
    gateway.items[approval.work_item]["state"] = "failed"
    gateway.items[approval.work_item]["receipt"] = {
        "status": "failed",
        "reason": "the gate refused the patch",
        "errors": ["bad hunk"],
    }
    status = backend.status(approval.work_item)
    assert status.state == "failed"
    assert status.error == "the gate refused the patch"
    assert _receipt_error({"errors": ["a", "b"]}) == "a; b"
    assert _receipt_error(None) is None
    with pytest.raises(BackendError, match="unknown"):
        backend.status("wi_missing")
