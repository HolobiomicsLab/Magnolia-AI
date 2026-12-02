"""G1: the deterministic goal driver."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from router_runner.goal_driver import (
    Approval,
    Evaluation,
    GoalDriver,
    JobStatus,
    Proposal,
    Usage,
)
from router_runner.goal_schema import GoalError, TERMINAL_PHASES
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


def _project(tmp_path, value=3, goal_test=None):
    return make_scratch_project(
        tmp_path,
        "pilot",
        {
            "src/app.py": f"VALUE = {value}\n",
            "tests/goal_test.py": goal_test or GOAL_TEST,
            "tools/goal_score.py": SCORE,
        },
    )


def _goal(**overrides):
    value = {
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
    for key, override in overrides.items():
        if isinstance(override, dict) and isinstance(value.get(key), dict):
            value[key] = {**value[key], **override}
        else:
            value[key] = override
    return value


def _request():
    return {
        "kind": "bounded_change",
        "request": {
            "title": "fix app",
            "request": "set VALUE to the next score",
            "targets": ["src/app.py"],
            "read_only": ["tests/goal_test.py", "tools/goal_score.py"],
            "verify": [sys.executable, "-m", "pytest", "-q"],
            "budget": {
                "max_tokens": 1000,
                "max_wall_minutes": 5,
                "max_cost_usd": 0.1,
            },
        },
    }


class FakeProposer:
    def __init__(self, request=None, *, fail=None, usage=None):
        self.request = request or _request()
        self.fail = fail
        self.usage = usage or Usage(tokens=1)
        self.calls = 0
        self.records = []
        self.evaluate_calls = 0

    def propose(self, goal, state, records):
        self.calls += 1
        self.records = list(records)
        if self.fail is not None:
            raise RuntimeError(self.fail)
        return Proposal(self.request, self.usage)

    def evaluate(self, goal, state, result):
        self.evaluate_calls += 1
        return Evaluation()


class ScriptedProposer:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0
        self.records = []

    def propose(self, goal, state, records):
        self.calls += 1
        self.records = list(records)
        result = self.results.pop(0) if self.results else _request()
        if isinstance(result, Exception):
            raise result
        return Proposal(result, Usage(tokens=1))

    def evaluate(self, goal, state, result):
        return Evaluation()


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeBackend:
    def __init__(self, project, *, apply_scores=None, auto_complete=True):
        self.project = Path(project)
        self.items = {}
        self.counter = 0
        self.apply_scores = list(apply_scores or [0])
        self.auto_complete = auto_complete
        self.rollback_fail_once = False

    def _new(self, step, payload):
        self.counter += 1
        work_item = f"wi_{step}_{self.counter}"
        self.items[work_item] = {
            "step": step,
            "state": "queued",
            "outcome": None,
            "patch_sha256": f"patch{self.counter}",
            "payload": payload,
            "before": None,
            "score": None,
            "usage": Usage(),
        }
        return Approval(work_item, f"nonce{self.counter}", f"hash{self.counter}", step)

    def create_make(self, goal, proposal, round_no):
        return self._new("make", proposal)

    def create_apply(self, goal, make, patch_sha256, round_no):
        approval = self._new("apply", make)
        self.items[approval.work_item]["patch_sha256"] = patch_sha256
        return approval

    def create_rollback(self, goal, apply, round_no):
        return self._new("rollback", apply)

    def start(self, work_item):
        item = self.items[work_item]
        item["state"] = "running"
        if item["step"] == "make":
            self._complete(work_item)
        elif item["step"] == "apply":
            item["before"] = self._read()
            item["score"] = (
                self.apply_scores.pop(0) if self.apply_scores else self._current()
            )
            if self.auto_complete:
                self._complete(work_item)
        elif item["step"] == "rollback":
            if self.auto_complete:
                self._complete(work_item)

    def complete(self, work_item):
        self._complete(work_item)

    def _complete(self, work_item):
        item = self.items[work_item]
        if item["step"] == "apply":
            self._write(item["score"])
        elif item["step"] == "rollback":
            source = self.items[item["payload"].work_item]
            if not self.rollback_fail_once:
                self._write_text(source["before"])
            self.rollback_fail_once = False
        item["state"] = "completed"
        item["outcome"] = "completed"

    def status(self, work_item):
        item = self.items[work_item]
        return JobStatus(item["state"], item["outcome"], item["patch_sha256"], None)

    def stop(self, work_item):
        self.items[work_item]["state"] = "failed"
        self.items[work_item]["outcome"] = "stopped"

    def usage(self, work_item):
        return self.items[work_item]["usage"]

    def _read(self):
        return (self.project / "src" / "app.py").read_text(encoding="utf-8")

    def _write_text(self, text):
        (self.project / "src" / "app.py").write_text(text, encoding="utf-8")

    def _write(self, score):
        self._write_text(f"VALUE = {score}\n")

    def _current(self):
        text = self._read()
        return float(text.split("=", 1)[1].strip())


def _create(
    tmp_path,
    *,
    apply_scores=None,
    request=None,
    goal_overrides=None,
    proposer=None,
    backend=None,
    auto_complete=True,
    value=3,
    goal_test=None,
    clock=None,
    goal_dict=None,
):
    project = _project(tmp_path, value=value, goal_test=goal_test)
    goal_file = project / "goal.json"
    goal_file.write_text(
        json.dumps(goal_dict or _goal(**(goal_overrides or {}))), encoding="utf-8"
    )
    backend = backend or FakeBackend(
        project, apply_scores=apply_scores, auto_complete=auto_complete
    )
    proposer = proposer or FakeProposer(request)
    driver = GoalDriver.create(
        project,
        "pilot",
        goal_file,
        proposer=proposer,
        backend=backend,
        clock=clock or time.monotonic,
    )
    return driver, backend, proposer, project


def _drive(driver, *, reject_rollback=False, max_steps=40):
    phases = []
    for _ in range(max_steps):
        phase = driver.step()
        phases.append(phase)
        if phase in TERMINAL_PHASES:
            break
        if phase == "waiting_make_approval":
            driver.approve("make", driver.pending_nonce())
        elif phase == "waiting_apply_approval":
            driver.approve("apply", driver.pending_nonce())
        elif phase == "waiting_rollback_approval":
            if reject_rollback:
                driver.reject("rollback", "test reject")
            else:
                driver.approve("rollback", driver.pending_nonce())
    return phases


def test_step_advances_one_transition(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        assert driver.step() == "baseline"
        assert driver.store.load_state()["phase"] == "baseline"
        assert driver.step() == "proposing"
        assert driver.step() == "proposed"
        assert driver.step() == "waiting_make_approval"
        assert driver.step() == "waiting_make_approval"
    finally:
        driver.close()


def test_once_stops_at_the_first_wait(tmp_path):
    driver, _backend, _proposer, project = _create(tmp_path)
    assert driver.run(once=True) == 0
    state = store_state(project)
    assert state["phase"] == "waiting_make_approval"


def test_no_make_runs_before_the_make_approval(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            phase = driver.step()
        assert phase == "waiting_make_approval"
        make = [item for item in backend.items.values() if item["step"] == "make"]
        assert len(make) == 1
        assert make[0]["state"] == "queued"
        assert not [item for item in backend.items.values() if item["step"] == "apply"]
    finally:
        driver.close()


def test_no_apply_runs_before_the_apply_approval(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        assert phase == "waiting_apply_approval"
        apply = [item for item in backend.items.values() if item["step"] == "apply"]
        assert len(apply) == 1
        assert apply[0]["state"] == "queued"
    finally:
        driver.close()


def test_driver_cannot_approve_its_own_round(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        with pytest.raises(GoalError):
            driver.approve("make", "wrong")
        for _ in range(4):
            driver.step()
        with pytest.raises(GoalError):
            driver.approve("make", "wrong")
    finally:
        driver.close()


def test_goal_test_pass_completes(tmp_path):
    driver, _backend, proposer, _project_dir = _create(tmp_path, apply_scores=[0])
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "completed"
        assert "apply_done" in phases
        assert proposer.evaluate_calls == 0
        state = driver.store.load_state()
        assert state["phase"] == "completed"
        assert state["best_score"] == 0
        assert state["best_round"] == state["round"]
        decisions = [
            json.loads(line)
            for line in driver.store.decisions_path.read_text(
                encoding="utf-8"
            ).splitlines()
            if line.strip()
        ]
        assert decisions[-1]["decision"] == "complete"
    finally:
        driver.close()


def test_a_passing_baseline_sets_best_score_and_complete(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(tmp_path, value=0)
    driver.run(once=True)
    state = driver.store.load_state()
    assert state["phase"] == "completed"
    assert state["best_score"] == 0
    assert state["best_round"] == 0
    assert state["files_at_best"] is True
    decisions = [
        json.loads(line)
        for line in driver.store.decisions_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert decisions[-1]["decision"] == "complete"


def test_goal_test_fail_continues(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(tmp_path, apply_scores=[2])
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] != "completed"
        state = driver.store.load_state()
        assert state["best_score"] == 2
        assert state["round"] >= 2
        assert driver.store.records()
    finally:
        driver.close()


def test_round_0_baseline(tmp_path):
    driver, _backend, _proposer, project = _create(tmp_path)
    driver.open()
    try:
        driver.step()
        assert driver.step() == "proposing"
        state = driver.store.load_state()
        assert state["round"] == 1
        assert state["best_round"] == 0
        assert state["best_score"] == 3
        record = json.loads(
            (
                project
                / ".magnolia"
                / "goals"
                / "pilot"
                / "rounds"
                / "0"
                / "goal-test.json"
            ).read_text()
        )
        assert record["exit"] == 1
        assert record["metric"]["value"] == 3
    finally:
        driver.close()


def test_pending_approval_stores_the_nonce(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        state = driver.store.load_state()
        pending = state["pending_approval"]
        assert pending["step"] == "make"
        assert pending["round"] == state["round"]
        assert pending["nonce"] == driver.pending_nonce()
        assert pending["work_item"].startswith("wi_make")
        assert pending["content_hash"]
    finally:
        driver.close()


def test_stop_sentinel_stops_without_a_deadlock(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.stop()
        assert driver.step() == "stopped"
        make = [item for item in backend.items.values() if item["step"] == "make"]
        assert make[0]["state"] == "queued"
    finally:
        driver.close()


def test_budget_round_cap_stops_the_loop(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[2],
        goal_overrides={
            "budget": {"max_rounds": 1},
            "kill": {"no_progress_rounds": 100},
        },
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "stopped"
        assert driver.store.load_state()["phase"] == "stopped"
    finally:
        driver.close()


def test_no_progress_kill(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[3, 3, 3],
        goal_overrides={"kill": {"no_progress_rounds": 2}},
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "killed"
        state = driver.store.load_state()
        assert state["phase"] == "killed"
        ledger = (
            _project_dir / ".magnolia" / "goals" / "pilot" / "kill-ledger.jsonl"
        ).read_text()
        assert "no_progress_rounds" in ledger
    finally:
        driver.close()


def test_changed_goal_test_file_kills_the_goal(tmp_path):
    driver, _backend, _proposer, project = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        driver.approve("apply", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "running_apply":
                break
        (project / "tests" / "goal_test.py").write_text("raise SystemExit(0)\n")
        for _ in range(4):
            phase = driver.step()
            if phase == "killed":
                break
        assert phase == "killed"
    finally:
        driver.close()


def test_added_goal_test_file_kills_the_goal(tmp_path):
    driver, _backend, _proposer, project = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        driver.approve("apply", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "running_apply":
                break
        (project / "tests" / "extra.py").write_text("x = 1\n")
        for _ in range(4):
            phase = driver.step()
            if phase == "killed":
                break
        assert phase == "killed"
    finally:
        driver.close()


def store_state(project):
    path = Path(project) / ".magnolia" / "goals" / "pilot" / "state.json"
    return json.loads(path.read_text())


def test_malformed_proposal_fails_the_round_without_a_job(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path, proposer=FakeProposer(fail="bad json")
    )
    driver.open()
    try:
        driver.step()
        driver.step()
        assert driver.step() == "proposing"
        state = driver.store.load_state()
        assert state["counters"]["repeated_failures"] == 1
        assert not [item for item in backend.items.values() if item["step"] == "make"]
    finally:
        driver.close()


def test_unsafe_target_is_refused_before_submission(tmp_path):
    request = _request()
    request["request"]["targets"] = ["tests/goal_test.py"]
    driver, backend, _proposer, _project_dir = _create(
        tmp_path, proposer=FakeProposer(request=request)
    )
    driver.open()
    try:
        driver.step()
        driver.step()
        assert driver.step() == "proposing"
        assert not backend.items
    finally:
        driver.close()


def test_repeated_failure_kill_uses_the_round_history(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        proposer=FakeProposer(fail="bad json"),
        goal_overrides={"kill": {"repeated_failures": 2}},
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "killed"
        assert (
            "repeated_failures"
            in (
                _project_dir / ".magnolia" / "goals" / "pilot" / "kill-ledger.jsonl"
            ).read_text()
        )
    finally:
        driver.close()


def test_regression_proposes_a_rollback(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5],
        goal_overrides={"kill": {"no_progress_rounds": 100}},
    )
    driver.open()
    try:
        _drive(driver, max_steps=30)
        rollback = [
            item for item in backend.items.values() if item["step"] == "rollback"
        ]
        assert rollback
        state = driver.store.load_state()
        assert state["files_at_best"] is True
    finally:
        driver.close()


def test_rejected_rollback_invalidates_best_score(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5, 3],
        goal_overrides={"kill": {"no_progress_rounds": 100}},
    )
    driver.open()
    try:
        _drive(driver, reject_rollback=True, max_steps=30)
        state = driver.store.load_state()
        assert state["best_score"] == 3
        assert state["files_at_best"] is True
        rejection = [
            item for item in backend.items.values() if item["step"] == "rollback"
        ]
        assert rejection
    finally:
        driver.close()


def test_reject_apply_runs_no_apply_job(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        driver.reject("apply", "bad patch")
        assert driver.step() == "proposing"
        apply = [item for item in backend.items.values() if item["step"] == "apply"]
        assert apply[0]["state"] == "queued"
    finally:
        driver.close()


def test_decision_records_reach_the_next_proposal(tmp_path):
    driver, _backend, proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[2, 0],
        goal_overrides={"kill": {"no_progress_rounds": 100}},
    )
    driver.open()
    try:
        _drive(driver, max_steps=20)
        assert proposer.records
        assert any(record["round"] == 1 for record in proposer.records)
    finally:
        driver.close()


def test_two_drivers_on_one_goal_do_not_run_together(tmp_path):
    driver, backend, proposer, project = _create(tmp_path)
    driver.open()
    try:
        second = GoalDriver(project, "pilot", proposer=proposer, backend=backend)
        with pytest.raises(GoalError):
            second.open()
    finally:
        driver.close()


def test_two_goals_on_one_project_do_not_run_together(tmp_path):
    driver, backend, proposer, project = _create(tmp_path)
    driver.open()
    try:
        second = GoalDriver.create(
            project,
            "other",
            project / "goal.json",
            proposer=proposer,
            backend=backend,
        )
        with pytest.raises(GoalError):
            second.open()
    finally:
        driver.close()


def test_budget_token_cap_stops_the_loop(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path,
        proposer=FakeProposer(usage=Usage(tokens=10)),
        goal_overrides={"budget": {"max_tokens": 1}},
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "stopped"
        assert not [item for item in backend.items.values() if item["step"] == "make"]
    finally:
        driver.close()


def test_budget_cost_cap_stops_the_loop(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        proposer=FakeProposer(usage=Usage(cost_usd=1.0)),
        goal_overrides={"budget": {"max_cost_usd": 0.1}},
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "stopped"
    finally:
        driver.close()


def test_budget_job_cap_stops_the_loop(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path,
        goal_overrides={"budget": {"max_jobs": 1}},
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "stopped"
        assert not [item for item in backend.items.values() if item["step"] == "apply"]
    finally:
        driver.close()


def test_stop_file_at_the_waiting_phase(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.store.stop_path.write_text("stop\n")
        assert driver.step() == "stopped"
        make = [item for item in backend.items.values() if item["step"] == "make"]
        assert make[0]["state"] == "queued"
    finally:
        driver.close()


def test_goal_test_timeout_retries_once_and_has_a_separate_kill(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        goal_test="import time\ntime.sleep(2)\n",
        goal_overrides={"goal_test": {"timeout_seconds": 1}},
    )
    driver.open()
    try:
        phases = _drive(driver, max_steps=30)
        assert phases[-1] == "killed"
        assert (
            "goal_test_failures"
            in (
                _project_dir / ".magnolia" / "goals" / "pilot" / "kill-ledger.jsonl"
            ).read_text()
        )
    finally:
        driver.close()


def test_rollback_verification_retries_on_a_mismatch(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5],
        goal_overrides={"kill": {"no_progress_rounds": 100, "repeated_failures": 100}},
    )
    backend.rollback_fail_once = True
    driver.open()
    try:
        for _ in range(30):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "waiting_apply_approval":
                driver.approve("apply", driver.pending_nonce())
            elif phase == "waiting_rollback_approval":
                driver.approve("rollback", driver.pending_nonce())
            elif phase == "killed":
                break
        rollback = [
            item for item in backend.items.values() if item["step"] == "rollback"
        ]
        assert len(rollback) >= 2
    finally:
        driver.close()


def test_stale_rollback_approval_does_not_approve_a_retry(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5],
        goal_overrides={"kill": {"no_progress_rounds": 100, "repeated_failures": 100}},
    )
    backend.rollback_fail_once = True
    driver.open()
    try:
        for _ in range(30):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "waiting_apply_approval":
                driver.approve("apply", driver.pending_nonce())
            elif phase == "waiting_rollback_approval":
                first_nonce = driver.pending_nonce()
                driver.approve("rollback", first_nonce)
                break
        for _ in range(30):
            if driver.step() == "waiting_rollback_approval":
                break
        state = driver.store.load_state()
        assert state["phase"] == "waiting_rollback_approval"
        assert state["pending_approval"]["nonce"] != first_nonce
        assert not driver.store.decision_path(state["round"], "rollback").is_file()
        assert driver.step() == "waiting_rollback_approval"
        rollbacks = [
            item for item in backend.items.values() if item["step"] == "rollback"
        ]
        assert len(rollbacks) == 2
        assert rollbacks[-1]["state"] == "queued"
    finally:
        driver.close()


def test_stale_approved_decision_with_another_nonce_is_ignored(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path, apply_scores=[5])
    driver.open()
    try:
        for _ in range(20):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "waiting_apply_approval":
                driver.approve("apply", driver.pending_nonce())
            elif phase == "waiting_rollback_approval":
                break
        state = driver.store.load_state()
        assert state["phase"] == "waiting_rollback_approval"
        driver.store.write_decision(
            state["round"], "rollback", "approved", nonce="stale-nonce"
        )
        assert driver.step() == "waiting_rollback_approval"
        rollbacks = [
            item for item in backend.items.values() if item["step"] == "rollback"
        ]
        assert len(rollbacks) == 1
        assert rollbacks[0]["state"] == "queued"
        driver.approve("rollback", driver.pending_nonce())
        assert driver.step() == "approved_rollback"
    finally:
        driver.close()


def test_float_scores_compare_correctly(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        value=-9.4,
        apply_scores=[-9.5],
        goal_overrides={
            "goal_test": {
                "metric": {"name": "score", "direction": "min", "target": -10}
            },
            "kill": {"no_progress_rounds": 100},
        },
    )
    driver.open()
    try:
        _drive(driver, max_steps=20)
        state = driver.store.load_state()
        assert state["best_score"] == -9.5
    finally:
        driver.close()


def test_driver_resumes_after_a_crash(tmp_path):
    driver, backend, proposer, project = _create(
        tmp_path, apply_scores=[0], auto_complete=False
    )
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        driver.approve("apply", driver.pending_nonce())
        for _ in range(4):
            phase = driver.step()
            if phase == "running_apply":
                break
        assert phase == "running_apply"
    finally:
        driver.close()

    work_item = [key for key, item in backend.items.items() if item["step"] == "apply"][
        0
    ]
    second = GoalDriver(project, "pilot", proposer=proposer, backend=backend)
    second.open()
    try:
        backend.complete(work_item)
        phases = _drive(second)
        assert phases[-1] == "completed"
    finally:
        second.close()


def test_the_loop_runs_no_other_command(tmp_path, monkeypatch):
    import router_runner.goal_driver as goal_driver

    calls = []

    class Result:
        returncode = 0
        stdout = "0"
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return Result()

    monkeypatch.setattr(goal_driver.subprocess, "run", fake_run)
    driver, _backend, _proposer, _project_dir = _create(tmp_path, apply_scores=[0])
    driver.open()
    try:
        _drive(driver)
    finally:
        driver.close()
    allowed = {
        (sys.executable, "tests/goal_test.py"),
        (sys.executable, "tools/goal_score.py"),
    }
    assert calls
    assert all(tuple(call) in allowed for call in calls)


def test_progress_is_measured_against_best_score(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5, 2],
        goal_overrides={"kill": {"no_progress_rounds": 100, "repeated_failures": 100}},
    )
    driver.open()
    try:
        _drive(driver, max_steps=30)
        assert driver.store.load_state()["best_score"] == 2
    finally:
        driver.close()


def test_budget_wall_cap_counts_active_time_only(tmp_path):
    clock = Clock()
    driver, _backend, _proposer, _project_dir = _create(tmp_path, clock=clock)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        before = driver.store.load_state()["budget_used"]["wall_minutes"]
        clock.advance(600)
        assert driver.step() == "waiting_make_approval"
        after = driver.store.load_state()["budget_used"]["wall_minutes"]
        assert after == before
    finally:
        driver.close()


def test_improving_nonzero_rounds_reset_the_failure_counters(tmp_path):
    proposer = ScriptedProposer([RuntimeError("bad"), _request(), _request()])
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[2, 0],
        proposer=proposer,
        goal_overrides={"kill": {"repeated_failures": 2, "no_progress_rounds": 100}},
    )
    driver.open()
    try:
        _drive(driver, max_steps=30)
        state = driver.store.load_state()
        assert state["phase"] == "completed"
        assert state["counters"]["repeated_failures"] == 0
    finally:
        driver.close()


def test_reject_make_runs_no_make_job(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.reject("make", "bad plan")
        assert driver.step() == "proposing"
        make = [item for item in backend.items.values() if item["step"] == "make"]
        assert make[0]["state"] == "queued"
    finally:
        driver.close()


# --------------------------------------------------------------------------
# Review-driven G1 hardening


class StepClock:
    def __init__(self, step_seconds=1.0):
        self.step_seconds = step_seconds
        self.value = 0.0

    def __call__(self):
        self.value += self.step_seconds
        return self.value


def test_decision_file_survives_a_fresh_driver(tmp_path):
    driver, backend, proposer, project = _create(tmp_path, apply_scores=[0])
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
    finally:
        driver.close()

    second = GoalDriver(project, "pilot", proposer=proposer, backend=backend)
    second.open()
    try:
        assert second.step() == "approved_make"
    finally:
        second.close()


def test_resume_at_proposed_loads_the_proposal(tmp_path):
    driver, backend, proposer, project = _create(tmp_path)
    driver.open()
    try:
        for _ in range(3):
            driver.step()
        assert driver.store.load_state()["phase"] == "proposed"
    finally:
        driver.close()

    second = GoalDriver(project, "pilot", proposer=proposer, backend=backend)
    second.open()
    try:
        assert second.step() == "waiting_make_approval"
    finally:
        second.close()


def test_recover_records_a_failed_job(tmp_path):
    driver, backend, proposer, project = _create(
        tmp_path, apply_scores=[0], auto_complete=False
    )
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(4):
            phase = driver.step()
            if phase == "running_make":
                break
        assert phase == "running_make"
    finally:
        driver.close()

    work_item = [key for key, item in backend.items.items() if item["step"] == "make"][
        0
    ]
    backend.stop(work_item)
    second = GoalDriver(project, "pilot", proposer=proposer, backend=backend)
    second.open()
    try:
        assert second.step() == "proposing"
        state = second.store.load_state()
        assert state["counters"]["repeated_failures"] == 1
        assert "make failed" in (second.store.root / "decisions.jsonl").read_text()
    finally:
        second.close()


def test_backend_stop_is_called_for_a_running_job(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path, apply_scores=[0], auto_complete=False
    )
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(4):
            phase = driver.step()
            if phase == "running_make":
                break
        driver.stop()
        make = [item for item in backend.items.values() if item["step"] == "make"]
        assert make[0]["state"] == "failed"
        assert driver.step() == "stopped"
    finally:
        driver.close()


def test_approve_under_stop_is_refused(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.store.stop_path.write_text("stop\n")
        with pytest.raises(GoalError):
            driver.approve("make", driver.pending_nonce())
    finally:
        driver.close()


def test_exit_code_only_goal_does_not_crash(tmp_path):
    goal = _goal()
    del goal["goal_test"]["score_argv"]
    del goal["goal_test"]["metric"]
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path, apply_scores=[0], goal_dict=goal
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "completed"
    finally:
        driver.close()


def test_passing_round_0_completes(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path, goal_test="raise SystemExit(0)\n"
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "completed"
        assert driver.store.load_state()["round"] == 0
        assert not backend.items
    finally:
        driver.close()


def test_removed_goal_test_file_kills_the_goal(tmp_path):
    driver, _backend, _proposer, project = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        driver.approve("apply", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "running_apply":
                break
        (project / "tests" / "goal_test.py").unlink()
        for _ in range(4):
            phase = driver.step()
            if phase == "killed":
                break
        assert phase == "killed"
    finally:
        driver.close()


def test_wall_time_counts_active_steps_only(tmp_path):
    clock = StepClock()
    driver, _backend, _proposer, _project_dir = _create(tmp_path, clock=clock)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        before = driver.store.load_state()["budget_used"]["wall_minutes"]
        driver.step()
        assert driver.store.load_state()["budget_used"]["wall_minutes"] == before
        driver.approve("make", driver.pending_nonce())
        driver.step()
        assert driver.store.load_state()["budget_used"]["wall_minutes"] == before
        driver.step()
        assert driver.store.load_state()["budget_used"]["wall_minutes"] > before
    finally:
        driver.close()


def test_wall_cap_stops_the_loop(tmp_path):
    clock = StepClock(120.0)
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        clock=clock,
        apply_scores=[0],
        goal_overrides={"budget": {"max_wall_minutes": 1}},
    )
    driver.open()
    try:
        phases = _drive(driver)
        assert phases[-1] == "stopped"
    finally:
        driver.close()


def test_rejected_rollback_sets_best_to_current_score(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5],
        goal_overrides={"kill": {"no_progress_rounds": 100, "repeated_failures": 100}},
    )
    driver.open()
    try:
        for _ in range(30):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "waiting_apply_approval":
                driver.approve("apply", driver.pending_nonce())
            elif phase == "waiting_rollback_approval":
                driver.reject("rollback", "bad")
            elif phase == "recorded":
                break
        state = driver.store.load_state()
        recorded_round = state["round"]
        assert state["best_score"] == 5
        assert state["files_at_best"] is True
        driver.step()
        record = json.loads(
            (
                _project_dir
                / ".magnolia"
                / "goals"
                / "pilot"
                / "rounds"
                / str(recorded_round)
                / "record.json"
            ).read_text()
        )
        assert record["decision"] == "rejected"
    finally:
        driver.close()


def test_the_loop_reaches_round_1_with_only_the_goal_commands(tmp_path, monkeypatch):
    import router_runner.goal_driver as goal_driver

    calls = []

    class Result:
        def __init__(self, code, out):
            self.returncode = code
            self.stdout = out
            self.stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if "tests/goal_test.py" in argv:
            return Result(1, "1 failed")
        return Result(0, "3")

    monkeypatch.setattr(goal_driver.subprocess, "run", fake_run)
    driver, _backend, _proposer, _project_dir = _create(tmp_path, apply_scores=[0])
    driver.open()
    try:
        _drive(driver, max_steps=20)
    finally:
        driver.close()
    allowed = {
        (sys.executable, "tests/goal_test.py"),
        (sys.executable, "tools/goal_score.py"),
    }
    assert len(calls) > 2
    assert all(tuple(call) in allowed for call in calls)


def test_evaluator_is_called_on_a_nonzero_goal_test(tmp_path):
    driver, _backend, proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[2],
        goal_overrides={"kill": {"no_progress_rounds": 100}},
    )
    driver.open()
    try:
        _drive(driver, max_steps=20)
        assert proposer.evaluate_calls >= 1
    finally:
        driver.close()


def test_record_contains_make_apply_and_kill(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[3, 3, 3],
        goal_overrides={"kill": {"no_progress_rounds": 2}},
    )
    driver.open()
    try:
        _drive(driver, max_steps=30)
    finally:
        driver.close()
    rounds = _project_dir / ".magnolia" / "goals" / "pilot" / "rounds"
    records = [json.loads(path.read_text()) for path in rounds.glob("*/record.json")]
    kill_records = [record for record in records if record["kill"] is not None]
    assert kill_records
    last = kill_records[-1]
    assert last["make"] is not None
    assert last["apply"] is not None
    assert last["kill"]["rule"] == "no_progress_rounds"


def test_baseline_retries_and_resets_goal_test_failures(tmp_path):
    script = (
        "import pathlib, time\n"
        "p = pathlib.Path(__file__).resolve().parent.parent / 'count.txt'\n"
        "n = int(p.read_text()) if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        "if n < 2:\n"
        "    time.sleep(2)\n"
        "raise SystemExit(1)\n"
    )
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        goal_test=script,
        goal_overrides={"goal_test": {"timeout_seconds": 1}},
    )
    driver.open()
    try:
        driver.step()
        assert driver.step() == "baseline"
        state = driver.store.load_state()
        assert state["counters"]["goal_test_failures"] == 1
        assert driver.step() == "proposing"
        assert driver.store.load_state()["counters"]["goal_test_failures"] == 0
    finally:
        driver.close()


def test_make_patch_is_passed_to_apply(tmp_path):
    driver, backend, _proposer, _project_dir = _create(tmp_path)
    driver.open()
    try:
        for _ in range(4):
            driver.step()
        driver.approve("make", driver.pending_nonce())
        for _ in range(6):
            phase = driver.step()
            if phase == "waiting_apply_approval":
                break
        make = [item for item in backend.items.values() if item["step"] == "make"][0]
        apply = [item for item in backend.items.values() if item["step"] == "apply"][0]
        assert apply["patch_sha256"] == make["patch_sha256"]
    finally:
        driver.close()


def test_stop_from_sentinel_halts_the_running_job(tmp_path):
    driver, backend, _proposer, _project_dir = _create(
        tmp_path, apply_scores=[0], auto_complete=False
    )
    driver.open()
    try:
        for _ in range(20):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "running_make":
                break
        assert phase == "running_make"
        work_item = driver._active_work_item
        assert work_item is not None
        driver.store.stop_path.write_text("stop\n", encoding="utf-8")
        assert driver.step() == "stopped"
        assert backend.items[work_item]["state"] == "failed"
        assert backend.items[work_item]["outcome"] == "stopped"
    finally:
        driver.close()


def test_a_rejected_rollback_survives_a_fresh_driver(tmp_path):
    driver, backend, proposer, project = _create(
        tmp_path,
        apply_scores=[5],
        goal_overrides={"kill": {"no_progress_rounds": 100}},
    )
    driver.open()
    try:
        for _ in range(30):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "waiting_apply_approval":
                driver.approve("apply", driver.pending_nonce())
            elif phase == "waiting_rollback_approval":
                driver.reject("rollback", "keep the score")
                break
        assert driver.step() == "recorded"
    finally:
        driver.close()

    fresh = GoalDriver(project, "pilot", proposer=proposer, backend=backend)
    fresh.open()
    try:
        assert fresh.step() == "proposing"
        record = json.loads(
            (fresh.store.round_dir(1) / "record.json").read_text(encoding="utf-8")
        )
        assert record["decision"] == "rejected"
    finally:
        fresh.close()


def test_a_later_round_is_not_marked_rejected(tmp_path):
    driver, _backend, _proposer, _project_dir = _create(
        tmp_path,
        apply_scores=[5, 5],
        goal_overrides={"kill": {"no_progress_rounds": 100, "repeated_failures": 100}},
    )
    driver.open()
    try:
        for _ in range(60):
            phase = driver.step()
            if phase == "waiting_make_approval":
                driver.approve("make", driver.pending_nonce())
            elif phase == "waiting_apply_approval":
                driver.approve("apply", driver.pending_nonce())
            elif phase == "waiting_rollback_approval":
                driver.reject("rollback", "keep the score")
            if (driver.store.round_dir(2) / "record.json").is_file():
                break
        first = json.loads(
            (driver.store.round_dir(1) / "record.json").read_text(encoding="utf-8")
        )
        second = json.loads(
            (driver.store.round_dir(2) / "record.json").read_text(encoding="utf-8")
        )
        assert first["decision"] == "rejected"
        assert second["decision"] == "continue"
        assert driver.store.load_state()["last_decision"] == "continue"
    finally:
        driver.close()
