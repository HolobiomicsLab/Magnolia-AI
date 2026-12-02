"""G5 (live): the pilot goal on the real lane.

Run with ``MAGNOLIA_LIVE=1``. G5-1 and G5-2 spend quota: they use the real
proposer, the real change executor and the OpenCode Go plan. G5-3 and G5-4
use a scripted proposer and a fake backend, so they spend nothing.

The live test takes the human's place at the approval door: it calls
``driver.approve`` and ``backend.approve_work_item`` with the pending nonce.
The runbook (``projects/xiulian/docs/goal-mode-g5-runbook-2026-12-02.md``)
runs the same loop with the real terminal door.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

import pytest

from tests.live.helpers import require_live

require_live()

from pilot.install import TEMPLATE, install  # noqa: E402
from router_runner.goal_backend import FrontChangeBackend  # noqa: E402
from router_runner.goal_driver import (  # noqa: E402
    Approval,
    Evaluation,
    GoalDriver,
    JobStatus,
    Proposal,
    Usage,
)
from router_runner.goal_propose import (  # noqa: E402
    GoalEvaluator,
    GoalProposer,
)
from router_runner.goal_schema import TERMINAL_PHASES  # noqa: E402

LANE = "goal-pilot"
PROJECT = install()
GOAL_FILE = PROJECT / "goal.json"

LANE_SOURCES = (
    "src/textstats.py",
    "tests/test_textstats.py",
    "tools/goal_score.py",
)


@pytest.fixture(autouse=True)
def _pristine_lane():
    """Reset the lane sources before each test; keep the goal stores."""

    for relative in LANE_SOURCES:
        source = TEMPLATE / relative
        target = PROJECT / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    yield


POLL_SECONDS = 5.0
DEADLINE_SECONDS = 30 * 60


def _goal_id(name: str) -> str:
    return f"{name}-{int(time.time())}"


def _store_root(goal_id: str) -> Path:
    return PROJECT / ".magnolia" / "goals" / goal_id


def _backend(goal_id: str) -> FrontChangeBackend:
    return FrontChangeBackend(
        PROJECT, lane=LANE, root=None, store_root=_store_root(goal_id)
    )


def _driver(goal_id, *, backend, proposer, evaluator=None, goal_file=GOAL_FILE):
    return GoalDriver.create(
        PROJECT,
        goal_id,
        goal_file,
        proposer=proposer,
        evaluator=evaluator,
        backend=backend,
    )


def _approve(driver, backend, phase: str) -> None:
    step = phase[len("waiting_") : -len("_approval")]
    nonce = driver.pending_nonce()
    assert nonce, phase
    work_item = (driver.store.load_state().get("pending_approval") or {}).get(
        "work_item"
    )
    backend.approve_work_item(work_item, nonce)
    driver.approve(step, nonce)


def _drive(driver, backend, *, approve_rollback: bool = True) -> str:
    deadline = time.monotonic() + DEADLINE_SECONDS
    while time.monotonic() < deadline:
        phase = driver.step()
        if phase in TERMINAL_PHASES:
            return phase
        if phase.startswith("waiting_") and phase.endswith("_approval"):
            if phase == "waiting_rollback_approval" and not approve_rollback:
                return phase
            _approve(driver, backend, phase)
        if phase.startswith("running_"):
            time.sleep(POLL_SECONDS)
    raise AssertionError("the pilot did not finish within 30 minutes")


def _clean_environment(monkeypatch) -> None:
    monkeypatch.delenv("MAGNOLIA_GOAL_ID", raising=False)
    monkeypatch.delenv("MAGNOLIA_GOAL_ROOT", raising=False)
    monkeypatch.delenv("MAGNOLIA_CHANGE_WORKER_FACTORY", raising=False)
    monkeypatch.delenv("MAGNOLIA_CHANGE_PACK", raising=False)
    monkeypatch.delenv("MAGNOLIA_TESTING", raising=False)


# G5-1


def test_pilot_reaches_the_goal_test_within_the_budget(tmp_path, monkeypatch):
    _clean_environment(monkeypatch)
    goal_id = _goal_id("pilot-run")
    backend = _backend(goal_id)
    proposer = GoalProposer(PROJECT, store_root=_store_root(goal_id))
    evaluator = GoalEvaluator(PROJECT)
    driver = _driver(goal_id, backend=backend, proposer=proposer, evaluator=evaluator)
    try:
        phase = _drive(driver, backend)
        state = driver.store.load_state()
        assert phase == "completed"
        assert state["goal_test"]["exit"] == 0
        budget = driver.goal.budget
        assert state["budget_used"]["jobs"] <= budget.max_jobs
        assert state["budget_used"]["tokens"] <= budget.max_tokens
        assert state["budget_used"]["cost_usd"] <= budget.max_cost_usd
        assert state["best_score"] == 0
        assert state["best_round"] == state["round"]
        record = driver.store.round_dir(state["round"]) / "record.json"
        assert record.is_file()
    finally:
        driver.close()


# G5-2


def test_pilot_stops_on_the_budget(tmp_path, monkeypatch):
    _clean_environment(monkeypatch)
    value = json.loads(GOAL_FILE.read_text(encoding="utf-8"))
    value["budget"]["max_jobs"] = 1
    small = tmp_path / "goal-small.json"
    small.write_text(json.dumps(value), encoding="utf-8")
    goal_id = _goal_id("pilot-budget")
    backend = _backend(goal_id)
    proposer = GoalProposer(PROJECT, store_root=_store_root(goal_id))
    driver = _driver(goal_id, backend=backend, proposer=proposer, goal_file=small)
    try:
        phase = _drive(driver, backend)
        state = driver.store.load_state()
        assert phase == "stopped"
        assert state["budget_used"]["jobs"] == 1
        assert state["round"] == 1
    finally:
        driver.close()


# G5-3


class _RepeatingProposer:
    def propose(self, goal, state, records):
        return Proposal(
            {
                "kind": "bounded_change",
                "request": {
                    "title": "same change",
                    "request": "the same change every round",
                    "targets": ["src/textstats.py"],
                    "read_only": ["tests/test_textstats.py", "tools/goal_score.py"],
                    "verify": [sys.executable, "-c", "pass"],
                    "budget": {
                        "max_tokens": 10_000,
                        "max_wall_minutes": 5,
                        "max_cost_usd": 0.1,
                    },
                },
            }
        )

    def evaluate(self, goal, state, result):
        return Evaluation(summary="no change")


class _FailingBackend:
    """Every make fails, so the repeated-failure counter fires."""

    def __init__(self):
        self.counter = 0

    def _new(self, step):
        self.counter += 1
        return Approval(
            f"wi_{step}_{self.counter}", f"n{self.counter}", f"h{self.counter}", step
        )

    def create_make(self, goal, proposal, round_no):
        return self._new("make")

    def create_apply(self, goal, make, patch_sha256, round_no):
        return self._new("apply")

    def create_rollback(self, goal, apply, round_no):
        return self._new("rollback")

    def approve_work_item(self, work_item, nonce=None):
        return None

    def start(self, work_item):
        return None

    def status(self, work_item):
        return JobStatus("failed", "failed", None, "the worker failed")

    def stop(self, work_item):
        return None

    def usage(self, work_item):
        return Usage()


def test_pilot_kill_on_repeated_failures(tmp_path):
    goal_id = _goal_id("pilot-kill")
    backend = _FailingBackend()
    driver = _driver(goal_id, backend=backend, proposer=_RepeatingProposer())
    try:
        phase = _drive(driver, backend)
        assert phase == "killed"
        ledger = [
            json.loads(line)
            for line in (driver.store.kill_path)
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        assert ledger[-1]["rule"] == "repeated_failures"
        assert driver.store.load_state()["round"] <= 2
    finally:
        driver.close()


# G5-4


class _RegressingBackend:
    """The apply breaks a passing test; the rollback restores the file."""

    def __init__(self):
        self.counter = 0
        self.original = (PROJECT / "src" / "textstats.py").read_text(encoding="utf-8")

    def _new(self, step):
        self.counter += 1
        return Approval(
            f"wi_{step}_{self.counter}", f"n{self.counter}", f"h{self.counter}", step
        )

    def create_make(self, goal, proposal, round_no):
        return self._new("make")

    def create_apply(self, goal, make, patch_sha256, round_no):
        return self._new("apply")

    def create_rollback(self, goal, apply, round_no):
        return self._new("rollback")

    def approve_work_item(self, work_item, nonce=None):
        return None

    def start(self, work_item):
        step = work_item.split("_")[1]
        path = PROJECT / "src" / "textstats.py"
        if step == "apply":
            path.write_text(
                self.original.replace(
                    "return len(text.split())", "return len(text.split()) + 1"
                ),
                encoding="utf-8",
            )
        elif step == "rollback":
            path.write_text(self.original, encoding="utf-8")

    def status(self, work_item):
        return JobStatus("completed", "completed", f"patch-{self.counter}", None)

    def stop(self, work_item):
        return None

    def usage(self, work_item):
        return Usage()


def test_pilot_rollback_on_regression(tmp_path):
    goal_id = _goal_id("pilot-rollback")
    backend = _RegressingBackend()
    driver = _driver(goal_id, backend=backend, proposer=_RepeatingProposer())
    try:
        phase = _drive(driver, backend)
        assert phase == "killed"
        state = driver.store.load_state()
        assert state["best_score"] == 3
        assert (PROJECT / "src" / "textstats.py").read_text(
            encoding="utf-8"
        ) == backend.original
    finally:
        driver.close()


class _NoProgressBackend:
    """Make and apply complete, but the file never changes."""

    def __init__(self):
        self.counter = 0

    def _new(self, step):
        self.counter += 1
        return Approval(
            f"wi_{step}_{self.counter}", f"n{self.counter}", f"h{self.counter}", step
        )

    def create_make(self, goal, proposal, round_no):
        return self._new("make")

    def create_apply(self, goal, make, patch_sha256, round_no):
        return self._new("apply")

    def create_rollback(self, goal, apply, round_no):
        return self._new("rollback")

    def approve_work_item(self, work_item, nonce=None):
        return None

    def start(self, work_item):
        return None

    def status(self, work_item):
        return JobStatus("completed", "completed", f"patch-{self.counter}", None)

    def stop(self, work_item):
        return None

    def usage(self, work_item):
        return Usage()


def test_pilot_kill_on_no_progress(tmp_path):
    goal_id = _goal_id("pilot-no-progress")
    backend = _NoProgressBackend()
    driver = _driver(goal_id, backend=backend, proposer=_RepeatingProposer())
    try:
        phase = _drive(driver, backend)
        assert phase == "killed"
        ledger = [
            json.loads(line)
            for line in driver.store.kill_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert ledger[-1]["rule"] == "no_progress_rounds"
    finally:
        driver.close()
