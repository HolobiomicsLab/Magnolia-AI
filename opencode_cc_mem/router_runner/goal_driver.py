"""Goal-mode driver: one deterministic state machine per goal (plan G1).

The driver owns the goal store, the state machine, the counters, the locks,
the STOP sentinel, the budget and the kill ledger. It never runs a job itself:
a ``GoalBackend`` creates the make/apply/rollback Work Items and starts them.
G1 ships a fake backend for the deterministic tests; G3 wires the real change
executor.

``step()`` advances at most one transition and never blocks on an approval or
a job. The outer loop sleeps ``--interval`` between calls; ``--once`` stops at
the next wait (an approval, a running job, or a terminal phase).
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib
import json
import math
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from campaign_runner.child_env import script_env

from router_runner.change_request import ChangeRequest, ChangeRequestError
from router_runner.goal_schema import (
    Goal,
    GoalError,
    TERMINAL_PHASES,
    load_goal,
    snapshot_goal_test_files,
    validate_record,
    validate_state,
)

WAITING_PREFIX = "waiting_"
RUNNING_PREFIX = "running_"
DEFAULT_INTERVAL = 2.0
SCHEMA = 1


# --------------------------------------------------------------------------
# Backend and adapter interfaces


@dataclass(frozen=True)
class Usage:
    tokens: int = 0
    cost_usd: float = 0.0
    wall_minutes: float = 0.0
    jobs: int = 0


@dataclass(frozen=True)
class Approval:
    work_item: str
    nonce: str
    content_hash: str
    step: str


@dataclass(frozen=True)
class JobStatus:
    state: str  # queued | running | completed | failed
    outcome: str | None = None
    patch_sha256: str | None = None
    error: str | None = None


class GoalBackend(Protocol):
    """The change pipeline the driver talks to (fake in G1, real in G3).

    ``create_make``, ``create_apply`` and ``create_rollback`` must be
    idempotent per ``(goal_id, round_no, step)``: a crash between the call and
    ``save_state`` must not create a second Work Item. The front writes the
    durable human decision to ``rounds/<n>/<step>-decision.json``; the driver
    reads that file, so an approval survives a fresh ``--once`` process.
    """

    def create_make(
        self, goal: Goal, proposal: Mapping[str, Any], round_no: int
    ) -> Approval: ...

    def create_apply(
        self,
        goal: Goal,
        make: Approval,
        patch_sha256: str | None,
        round_no: int,
    ) -> Approval: ...

    def create_rollback(
        self, goal: Goal, apply: Approval, round_no: int
    ) -> Approval: ...

    def start(self, work_item: str) -> None: ...

    def status(self, work_item: str) -> JobStatus: ...

    def stop(self, work_item: str) -> None: ...

    def usage(self, work_item: str) -> Usage: ...


@dataclass(frozen=True)
class Proposal:
    request: Mapping[str, Any]
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class Evaluation:
    summary: str = ""
    usage: Usage = field(default_factory=Usage)


class ProposalAdapter(Protocol):
    def propose(
        self,
        goal: Goal,
        state: Mapping[str, Any],
        records: list[Mapping[str, Any]],
    ) -> Proposal: ...

    def evaluate(
        self,
        goal: Goal,
        state: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> Evaluation: ...


# --------------------------------------------------------------------------
# The goal store


class GoalStore:
    """The files of one goal under ``<project>/.magnolia/goals/<goal_id>/``."""

    def __init__(self, project: str | Path, goal_id: str):
        self.project = Path(project).resolve()
        self.goal_id = goal_id
        self.root = self.project / ".magnolia" / "goals" / goal_id
        self.goal_path = self.root / "goal.json"
        self.state_path = self.root / "state.json"
        self.snapshot_path = self.root / "snapshot.json"
        self.decisions_path = self.root / "decisions.jsonl"
        self.kill_path = self.root / "kill-ledger.jsonl"
        self.stop_path = self.root / "STOP"
        self.lock_path = self.root / "lock"
        self.active_path = self.root.parent / "active.lock"
        self.rounds = self.root / "rounds"

    def exists(self) -> bool:
        return self.goal_path.is_file() and self.state_path.is_file()

    def create(self, goal_file: str | Path) -> Goal:
        goal = load_goal(goal_file, self.project)
        self.root.mkdir(parents=True, exist_ok=True)
        self.rounds.mkdir(parents=True, exist_ok=True)
        self.goal_path.write_text(
            json.dumps(goal.to_dict(), indent=2) + "\n", encoding="utf-8"
        )
        self.snapshot_path.write_text(
            json.dumps(
                snapshot_goal_test_files(self.project, goal.goal_test_files), indent=2
            )
            + "\n",
            encoding="utf-8",
        )
        self.save_state(initial_state())
        for name in ("decisions.jsonl", "kill-ledger.jsonl"):
            (self.root / name).touch()
        return goal

    def load_goal(self) -> Goal:
        return load_goal(self.goal_path, self.project)

    def snapshot(self) -> dict[str, str]:
        return json.loads(self.snapshot_path.read_text(encoding="utf-8"))

    def decision_path(self, round_no: int, step: str) -> Path:
        return self.round_dir(round_no) / f"{step}-decision.json"

    def write_decision(
        self,
        round_no: int,
        step: str,
        verdict: str,
        *,
        reason: str = "",
        nonce: str = "",
    ) -> None:
        path = self.decision_path(round_no, step)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "step": step,
            "verdict": verdict,
            "nonce": nonce,
            "reason": reason,
        }
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(path)

    def read_decision(self, round_no: int, step: str) -> dict[str, Any] | None:
        path = self.decision_path(round_no, step)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def clear_decision(self, round_no: int, step: str) -> None:
        """Drop a decision file so a new Work Item needs a new approval."""
        self.decision_path(round_no, step).unlink(missing_ok=True)

    def load_state(self) -> dict[str, Any]:
        value = json.loads(self.state_path.read_text(encoding="utf-8"))
        return validate_state(value)

    def save_state(self, state: Mapping[str, Any]) -> None:
        validate_state(state)
        temporary = self.state_path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(self.state_path)

    def append_decision(self, value: Mapping[str, Any]) -> None:
        with self.decisions_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(value, sort_keys=True) + "\n")

    def append_kill(self, value: Mapping[str, Any]) -> None:
        with self.kill_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(value, sort_keys=True) + "\n")

    def records(self) -> list[dict[str, Any]]:
        if not self.decisions_path.is_file():
            return []
        values: list[dict[str, Any]] = []
        for line in self.decisions_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                values.append(json.loads(line))
        return values

    def round_dir(self, round_no: int) -> Path:
        return self.rounds / str(round_no)


def initial_state() -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "phase": "queued",
        "round": 0,
        "budget_used": {
            "tokens": 0,
            "cost_usd": 0.0,
            "wall_minutes": 0.0,
            "jobs": 0,
        },
        "counters": {
            "no_progress_rounds": 0,
            "repeated_failures": 0,
            "goal_test_failures": 0,
        },
        "pending_approval": None,
        "best_score": None,
        "best_round": None,
        "files_at_best": True,
        "last_decision": None,
        "goal_test": None,
    }


# --------------------------------------------------------------------------
# The driver


class IntegrityBreach(GoalError):
    """A goal-test file changed, was added or was removed."""


class ScoreError(GoalError):
    """The score command's output is not a usable number."""


class AdapterError(GoalError):
    """An adapter failure that may still have spent tokens.

    The usage is charged to the goal budget even when the round fails.
    """

    def __init__(self, message: str, usage: "Usage | None" = None):
        super().__init__(message)
        self.usage = usage


class GoalDriver:
    def __init__(
        self,
        project: str | Path,
        goal_id: str,
        *,
        proposer: ProposalAdapter,
        evaluator: ProposalAdapter | None = None,
        backend: GoalBackend,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.project = Path(project).resolve()
        self.goal_id = goal_id
        self.store = GoalStore(self.project, goal_id)
        self.goal = self.store.load_goal()
        self.proposer = proposer
        self.evaluator = evaluator or proposer
        self.backend = backend
        self.clock = clock
        self._goal_lock: Any = None
        self._active_lock: Any = None
        self._decision: tuple[str, str, str] | None = None
        self._active_work_item: str | None = None
        self._proposal: dict[str, Any] | None = None
        self._proposal_sha256: str | None = None
        self._make: Approval | None = None
        self._make_patch: str | None = None
        self._apply: Approval | None = None
        self._rollback: Approval | None = None

    @classmethod
    def create(
        cls,
        project: str | Path,
        goal_id: str,
        goal_file: str | Path,
        *,
        proposer: ProposalAdapter,
        evaluator: ProposalAdapter | None = None,
        backend: GoalBackend,
        clock: Callable[[], float] = time.monotonic,
    ) -> "GoalDriver":
        store = GoalStore(project, goal_id)
        if store.exists():
            raise GoalError(f"goal store already exists: {store.root}")
        store.create(goal_file)
        return cls(
            project,
            goal_id,
            proposer=proposer,
            evaluator=evaluator,
            backend=backend,
            clock=clock,
        )

    # -- locks ---------------------------------------------------------

    def open(self) -> "GoalDriver":
        self.store.root.mkdir(parents=True, exist_ok=True)
        self._goal_lock = _flock(self.store.lock_path)
        if self._goal_lock is None:
            raise GoalError(f"another driver holds the goal lock: {self.goal_id}")
        self._active_lock = _flock(self.store.active_path)
        if self._active_lock is None:
            _unflock(self._goal_lock)
            self._goal_lock = None
            raise GoalError("another goal is active in this project")
        self._active_lock.seek(0)
        self._active_lock.truncate()
        self._active_lock.write(self.goal_id + "\n")
        self._active_lock.flush()
        self._recover()
        return self

    def close(self) -> None:
        if self._active_lock is not None:
            _unflock(self._active_lock)
            self._active_lock = None
        if self._goal_lock is not None:
            _unflock(self._goal_lock)
            self._goal_lock = None

    def __enter__(self) -> "GoalDriver":
        return self.open()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- public controls ----------------------------------------------

    def pending_nonce(self) -> str | None:
        pending = self.store.load_state().get("pending_approval")
        return None if pending is None else pending["nonce"]

    def approve(self, step: str, nonce: str) -> None:
        if self.store.stop_path.exists():
            raise GoalError("the goal is stopped; approval is refused")
        state = self.store.load_state()
        expected = f"waiting_{step}_approval"
        if state["phase"] != expected:
            raise GoalError(f"goal is {state['phase']}, not {expected}")
        pending = state.get("pending_approval")
        if pending is None or pending["step"] != step or pending["nonce"] != nonce:
            raise GoalError("the nonce does not match the pending approval")
        self.store.write_decision(state["round"], step, "approved", nonce=nonce)
        self._decision = (step, "approved", "")

    def reject(self, step: str, reason: str) -> None:
        state = self.store.load_state()
        expected = f"waiting_{step}_approval"
        if state["phase"] != expected:
            raise GoalError(f"goal is {state['phase']}, not {expected}")
        self.store.write_decision(state["round"], step, "rejected", reason=reason)
        self._decision = (step, "rejected", reason)

    def stop(self) -> None:
        temporary = self.store.stop_path.with_suffix(".tmp")
        temporary.write_text("stop\n", encoding="utf-8")
        temporary.replace(self.store.stop_path)
        if self._active_work_item is not None:
            self.backend.stop(self._active_work_item)

    # -- the state machine --------------------------------------------

    def _stop_from_sentinel(self, state: dict[str, Any]) -> str:
        # A file-only STOP must also halt a job started by this driver.
        if self._active_work_item is not None:
            try:
                self.backend.stop(self._active_work_item)
            except Exception:
                pass
            self._active_work_item = None
        state["pending_approval"] = None
        state["phase"] = "stopped"
        state["last_decision"] = "stop"
        self._write_record(state, decision="stop")
        self.store.append_decision(
            {"round": state["round"], "decision": "stop", "reason": "STOP sentinel"}
        )
        self.store.save_state(state)
        return state["phase"]

    def step(self) -> str:
        if self.store.stop_path.exists():
            state = self.store.load_state()
            if state["phase"] not in TERMINAL_PHASES:
                self._stop_from_sentinel(state)
            return self.store.load_state()["phase"]

        state = self.store.load_state()
        phase = state["phase"]
        if phase in TERMINAL_PHASES:
            return phase
        started = self.clock()
        handler = getattr(self, f"_step_{phase}", None)
        if handler is None:
            raise GoalError(f"no handler for phase {phase}")
        result = handler(state)
        self._save(state, started, phase)
        if self.store.stop_path.exists():
            current = self.store.load_state()
            if current["phase"] not in TERMINAL_PHASES:
                self._stop_from_sentinel(current)
            return self.store.load_state()["phase"]
        return result

    def run(self, *, once: bool = False, interval: float = DEFAULT_INTERVAL) -> int:
        self.open()
        try:
            while True:
                phase = self.step()
                if phase in TERMINAL_PHASES:
                    return 0
                if once and (
                    phase.startswith(WAITING_PREFIX) or phase.startswith(RUNNING_PREFIX)
                ):
                    return 0
                if once:
                    continue
                if phase.startswith(WAITING_PREFIX) or phase.startswith(RUNNING_PREFIX):
                    time.sleep(max(0.05, interval))
        finally:
            self.close()

    # -- phase handlers ------------------------------------------------

    def _step_queued(self, state: dict[str, Any]) -> str:
        state["phase"] = "baseline"
        return state["phase"]

    def _step_baseline(self, state: dict[str, Any]) -> str:
        try:
            result = self._goal_test(state["round"])
        except IntegrityBreach as exc:
            return self._kill(state, "goal_test_integrity", str(exc))
        except ScoreError as exc:
            return self._baseline_retry(state, str(exc))
        if result is None:
            return self._baseline_retry(state, "goal-test infrastructure")
        state["counters"]["goal_test_failures"] = 0
        self._write_round_goal_test(state["round"], result)
        state["goal_test"] = result
        if result["exit"] == 0:
            metric = result["metric"]
            if metric is not None:
                state["best_score"] = metric["value"]
                state["best_round"] = state["round"]
            state["files_at_best"] = True
            state["phase"] = "completed"
            state["last_decision"] = "complete"
            self.store.append_decision(
                {
                    "round": state["round"],
                    "decision": "complete",
                    "reason": "goal test passed",
                }
            )
            self._write_record(state, decision="complete")
            return state["phase"]
        metric = result["metric"]
        if metric is not None:
            state["best_score"] = metric["value"]
            state["best_round"] = state["round"]
        state["files_at_best"] = True
        state["round"] = 1
        state["phase"] = "proposing"
        return state["phase"]

    def _baseline_retry(self, state: dict[str, Any], reason: str) -> str:
        state["counters"]["goal_test_failures"] += 1
        self.store.append_decision(
            {
                "round": state["round"],
                "decision": "continue",
                "reason": f"baseline: {reason}",
            }
        )
        if state["counters"]["goal_test_failures"] >= self.goal.kill.goal_test_failures:
            return self._kill(state, "goal_test_failures", reason)
        state["phase"] = "baseline"
        return state["phase"]

    def _step_proposing(self, state: dict[str, Any]) -> str:
        if self._budget_stop(state):
            return state["phase"]
        try:
            proposal = self.proposer.propose(self.goal, state, self.store.records())
        except Exception as exc:  # adapter failure is a failed round
            self._charge_adapter_failure(state, exc)
            return self._fail_round(state, f"proposer failed: {exc}")
        self._add_usage(state, proposal.usage)
        try:
            self._validate_proposal(proposal.request, state)
        except GoalError as exc:
            return self._fail_round(state, str(exc))
        digest = hashlib.sha256(
            json.dumps(proposal.request, sort_keys=True).encode("utf-8")
        ).hexdigest()
        round_dir = self.store.round_dir(state["round"])
        round_dir.mkdir(parents=True, exist_ok=True)
        (round_dir / "proposal.json").write_text(
            json.dumps(proposal.request, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._proposal_sha256 = digest
        self._proposal = dict(proposal.request)
        state["phase"] = "proposed"
        return state["phase"]

    def _step_proposed(self, state: dict[str, Any]) -> str:
        if self._budget_stop(state):
            return state["phase"]
        if self._proposal is None:
            return self._fail_round(state, "proposal missing")
        try:
            approval = self.backend.create_make(
                self.goal, self._proposal, state["round"]
            )
        except Exception as exc:
            return self._fail_round(state, f"make submission failed: {exc}")
        self._make = approval
        self._count_job(state)
        state["pending_approval"] = {
            "round": state["round"],
            "step": "make",
            "work_item": approval.work_item,
            "nonce": approval.nonce,
            "content_hash": approval.content_hash,
        }
        self._write_approval(state["round"], "make", approval)
        state["phase"] = "waiting_make_approval"
        return state["phase"]

    def _step_waiting_make_approval(self, state: dict[str, Any]) -> str:
        decision = self._consume_decision(
            "make", state["round"], self._pending_nonce(state)
        )
        if decision is not None:
            verdict, reason = decision
            if verdict == "approved":
                state["pending_approval"] = None
                state["phase"] = "approved_make"
            elif verdict == "rejected":
                return self._fail_round(
                    state,
                    f"make rejected: {reason}",
                    pending_clear=True,
                )
        return state["phase"]

    def _step_approved_make(self, state: dict[str, Any]) -> str:
        if self._make is None:
            return self._fail_round(state, "make approval missing")
        try:
            self.backend.start(self._make.work_item)
        except Exception as exc:
            return self._fail_round(state, f"make start failed: {exc}")
        self._active_work_item = self._make.work_item
        state["pending_approval"] = None
        state["phase"] = "running_make"
        return state["phase"]

    def _step_running_make(self, state: dict[str, Any]) -> str:
        status = self.backend.status(self._make.work_item)
        if status.state in {"queued", "running"}:
            return state["phase"]
        self._add_usage(state, self.backend.usage(self._make.work_item))
        self._active_work_item = None
        if status.state != "completed":
            return self._fail_round(
                state, f"make failed: {status.error or status.outcome}"
            )
        self._write_result(state["round"], "make", status)
        self._make_patch = status.patch_sha256
        state["phase"] = "make_done"
        return state["phase"]

    def _step_make_done(self, state: dict[str, Any]) -> str:
        if self._budget_stop(state):
            return state["phase"]
        if self._make is None:
            return self._fail_round(state, "make result missing")
        approval = self.backend.create_apply(
            self.goal, self._make, self._make_patch, state["round"]
        )
        self._apply = approval
        self._count_job(state)
        state["pending_approval"] = {
            "round": state["round"],
            "step": "apply",
            "work_item": approval.work_item,
            "nonce": approval.nonce,
            "content_hash": approval.content_hash,
        }
        self._write_approval(state["round"], "apply", approval)
        state["phase"] = "waiting_apply_approval"
        return state["phase"]

    def _step_waiting_apply_approval(self, state: dict[str, Any]) -> str:
        decision = self._consume_decision(
            "apply", state["round"], self._pending_nonce(state)
        )
        if decision is not None:
            verdict, reason = decision
            if verdict == "approved":
                state["pending_approval"] = None
                state["phase"] = "approved_apply"
            elif verdict == "rejected":
                return self._fail_round(
                    state,
                    f"apply rejected: {reason}",
                    pending_clear=True,
                )
        return state["phase"]

    def _step_approved_apply(self, state: dict[str, Any]) -> str:
        if self._apply is None:
            return self._fail_round(state, "apply approval missing")
        try:
            self.backend.start(self._apply.work_item)
        except Exception as exc:
            return self._fail_round(state, f"apply start failed: {exc}")
        self._active_work_item = self._apply.work_item
        state["pending_approval"] = None
        state["phase"] = "running_apply"
        return state["phase"]

    def _step_running_apply(self, state: dict[str, Any]) -> str:
        status = self.backend.status(self._apply.work_item)
        if status.state in {"queued", "running"}:
            return state["phase"]
        self._add_usage(state, self.backend.usage(self._apply.work_item))
        self._active_work_item = None
        if status.state != "completed":
            return self._fail_round(
                state, f"apply failed: {status.error or status.outcome}"
            )
        self._write_result(state["round"], "apply", status)
        state["phase"] = "apply_done"
        return state["phase"]

    def _step_apply_done(self, state: dict[str, Any]) -> str:
        state["phase"] = "evaluating"
        return state["phase"]

    def _step_evaluating(self, state: dict[str, Any]) -> str:
        try:
            result = self._goal_test(state["round"])
        except IntegrityBreach as exc:
            return self._kill(state, "goal_test_integrity", str(exc))
        except ScoreError as exc:
            return self._fail_round(state, str(exc))
        if result is None:
            return self._round_continues(state, "goal-test infrastructure")
        state["counters"]["goal_test_failures"] = 0
        self._write_round_goal_test(state["round"], result)
        state["goal_test"] = result
        if result["exit"] == 0:
            metric = result["metric"]
            if metric is not None:
                self._record_score(state, metric["value"])
            # The winning round is this one, even if the metric merely equals
            # an earlier best (a degenerate goal test).
            state["best_round"] = state["round"]
            state["files_at_best"] = True
            state["phase"] = "completed"
            state["last_decision"] = "complete"
            self.store.append_decision(
                {
                    "round": state["round"],
                    "decision": "complete",
                    "reason": "goal test passed",
                }
            )
            self._write_record(state, decision="complete")
            return state["phase"]

        # The evaluator is advisory and is skipped on exit 0.
        if self._budget_stop(state):
            return state["phase"]
        try:
            evaluation = self.evaluator.evaluate(self.goal, state, result)
        except Exception as exc:
            self._charge_adapter_failure(state, exc)
            evaluation = None
        if evaluation is not None:
            self._add_usage(state, evaluation.usage)

        metric = result["metric"]
        if metric is None:
            state["counters"]["no_progress_rounds"] += 1
            state["last_decision"] = "continue"
            state["phase"] = "recorded"
            return state["phase"]

        score = metric["value"]
        if state["best_score"] is not None and self._worse(score, state["best_score"]):
            state["files_at_best"] = False
            state["counters"]["no_progress_rounds"] += 1
            state["counters"]["repeated_failures"] += 1
            if self._budget_stop(state):
                return state["phase"]
            try:
                approval = self.backend.create_rollback(
                    self.goal, self._apply, state["round"]
                )
            except Exception as exc:
                return self._fail_round(state, f"rollback submission failed: {exc}")
            self._rollback = approval
            self._count_job(state)
            state["pending_approval"] = {
                "round": state["round"],
                "step": "rollback",
                "work_item": approval.work_item,
                "nonce": approval.nonce,
                "content_hash": approval.content_hash,
            }
            self._write_approval(state["round"], "rollback", approval)
            state["phase"] = "waiting_rollback_approval"
            return state["phase"]

        self._record_score(state, score)
        state["last_decision"] = "continue"
        state["phase"] = "recorded"
        return state["phase"]

    def _step_waiting_rollback_approval(self, state: dict[str, Any]) -> str:
        decision = self._consume_decision(
            "rollback", state["round"], self._pending_nonce(state)
        )
        if decision is not None:
            state["pending_approval"] = None
            verdict, reason = decision
            if verdict == "approved":
                state["phase"] = "approved_rollback"
            elif verdict == "rejected":
                # The regressed files become the measured baseline.
                metric = state.get("goal_test", {}).get("metric")
                if metric is not None:
                    state["best_score"] = metric["value"]
                    state["best_round"] = state["round"]
                state["files_at_best"] = True
                state["last_decision"] = "rejected"
                self.store.append_decision(
                    {
                        "round": state["round"],
                        "decision": "rejected",
                        "reason": reason or "rollback rejected",
                    }
                )
                state["phase"] = "recorded"
        return state["phase"]

    def _step_approved_rollback(self, state: dict[str, Any]) -> str:
        if self._rollback is None:
            return self._fail_round(state, "rollback approval missing")
        try:
            self.backend.start(self._rollback.work_item)
        except Exception as exc:
            return self._fail_round(state, f"rollback start failed: {exc}")
        self._active_work_item = self._rollback.work_item
        state["pending_approval"] = None
        state["phase"] = "running_rollback"
        return state["phase"]

    def _step_running_rollback(self, state: dict[str, Any]) -> str:
        status = self.backend.status(self._rollback.work_item)
        if status.state in {"queued", "running"}:
            return state["phase"]
        self._add_usage(state, self.backend.usage(self._rollback.work_item))
        self._active_work_item = None
        if status.state != "completed":
            return self._fail_round(
                state, f"rollback failed: {status.error or status.outcome}"
            )
        self._write_result(state["round"], "rollback", status)
        try:
            check = self._goal_test(state["round"])
        except IntegrityBreach as exc:
            return self._kill(state, "goal_test_integrity", str(exc))
        except ScoreError as exc:
            return self._fail_round(state, str(exc))
        if check is None:
            return self._round_continues(state, "rollback verification infrastructure")
        state["counters"]["goal_test_failures"] = 0
        metric = check["metric"]
        if metric is None:
            state["files_at_best"] = False
            return self._retry_rollback(state, "rollback verification has no score")
        if state["best_score"] is not None and math.isclose(
            metric["value"],
            state["best_score"],
            rel_tol=1e-9,
            abs_tol=1e-9,
        ):
            state["files_at_best"] = True
            state["phase"] = "rollback_done"
        else:
            state["files_at_best"] = False
            return self._retry_rollback(
                state, "rollback verification did not restore best_score"
            )
        return state["phase"]

    def _step_rollback_done(self, state: dict[str, Any]) -> str:
        # A rollback that restored the best score is not a rejected round.
        state["last_decision"] = "continue"
        state["phase"] = "recorded"
        return state["phase"]

    def _step_recorded(self, state: dict[str, Any]) -> str:
        if state.get("last_decision") == "rejected":
            self._write_record(state, decision="rejected")
        else:
            state["last_decision"] = "continue"
            self._write_record(state, decision="continue")
            self.store.append_decision(
                {"round": state["round"], "decision": "continue", "reason": "recorded"}
            )
        if self._kill_check(state):
            return state["phase"]
        if self._budget_stop(state):
            return state["phase"]
        state["round"] += 1
        if state["round"] > self.goal.budget.max_rounds:
            return self._stop_for_budget(state, "round cap")
        state["phase"] = "proposing"
        return state["phase"]

    # -- helpers -------------------------------------------------------

    def _validate_proposal(
        self, request: Mapping[str, Any], state: Mapping[str, Any]
    ) -> ChangeRequest:
        if not isinstance(request, Mapping):
            raise GoalError("proposal must be an object")
        if request.get("kind") != "bounded_change":
            raise GoalError("the pilot accepts only bounded_change")
        unknown = sorted(set(request) - {"kind", "request"})
        if unknown:
            raise GoalError("proposal has unknown field(s): " + ", ".join(unknown))
        payload = request.get("request")
        if not isinstance(payload, Mapping):
            raise GoalError("proposal request must be an object")
        try:
            change = ChangeRequest.from_dict(payload, self.project)
        except ChangeRequestError as exc:
            raise GoalError(str(exc)) from exc
        outside = sorted(set(change.targets) - set(self.goal.targets))
        if outside:
            raise GoalError(
                "proposal targets outside the goal scope: " + ", ".join(outside)
            )
        used = state.get("budget_used") or {}
        remaining = {
            "max_tokens": self.goal.budget.max_tokens - int(used.get("tokens", 0)),
            "max_wall_minutes": round(
                self.goal.budget.max_wall_minutes
                - float(used.get("wall_minutes", 0.0)),
                6,
            ),
            "max_cost_usd": round(
                self.goal.budget.max_cost_usd - float(used.get("cost_usd", 0.0)),
                6,
            ),
        }
        for name, value in (
            ("max_tokens", change.max_tokens),
            ("max_wall_minutes", change.max_wall_minutes),
            ("max_cost_usd", change.max_cost_usd),
        ):
            if value > remaining[name]:
                raise GoalError(
                    f"proposal {name}={value} exceeds the remaining goal budget "
                    f"{remaining[name]}"
                )
        return change

    def triage_proposal(
        self, request: Mapping[str, Any], state: Mapping[str, Any] | None = None
    ) -> ChangeRequest:
        """The public triage: the same rules the driver applies every round."""

        return self._validate_proposal(
            request, state if state is not None else self.store.load_state()
        )

    def _goal_test(self, round_no: int) -> dict[str, Any] | None:
        attempts = 0
        while attempts < 2:
            attempts += 1
            try:
                completed = subprocess.run(
                    list(self.goal.goal_test.argv),
                    cwd=self.project,
                    env={**script_env(), "PYTHONDONTWRITEBYTECODE": "1"},
                    capture_output=True,
                    text=True,
                    timeout=self.goal.goal_test.timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                continue
            break
        else:
            return None

        try:
            hashes = snapshot_goal_test_files(self.project, self.goal.goal_test_files)
        except GoalError as exc:
            raise IntegrityBreach(str(exc)) from exc
        snapshot = self.store.snapshot()
        if set(hashes) != set(snapshot):
            raise IntegrityBreach("goal-test file set changed")
        if hashes != snapshot:
            raise IntegrityBreach("goal-test file hash changed")

        try:
            metric = self._score()
        except GoalError as exc:
            raise ScoreError(str(exc)) from exc
        except (subprocess.TimeoutExpired, OSError):
            return None
        result = {
            "attempts": attempts,
            "exit": completed.returncode,
            "metric": metric,
            "hash": hashlib.sha256(
                json.dumps(list(self.goal.goal_test.argv)).encode("utf-8")
            ).hexdigest(),
            "files_sha256": hashes,
            "stdout": f"rounds/{round_no}/goal-test.stdout.log",
            "stderr": f"rounds/{round_no}/goal-test.stderr.log",
        }
        round_dir = self.store.round_dir(round_no)
        round_dir.mkdir(parents=True, exist_ok=True)
        (round_dir / "goal-test.stdout.log").write_text(
            completed.stdout or "", encoding="utf-8"
        )
        (round_dir / "goal-test.stderr.log").write_text(
            completed.stderr or "", encoding="utf-8"
        )
        (round_dir / "goal-test.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return result

    def _score(self) -> dict[str, Any] | None:
        score_argv = self.goal.goal_test.score_argv
        metric = self.goal.goal_test.metric
        if score_argv is None or metric is None:
            return None
        completed = subprocess.run(
            list(score_argv),
            cwd=self.project,
            env={**script_env(), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
            timeout=self.goal.goal_test.timeout_seconds,
        )
        if completed.returncode != 0:
            raise GoalError(f"score command exited {completed.returncode}")
        lines = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
        if not lines:
            raise GoalError("score command printed nothing")
        try:
            value = float(lines[-1])
        except ValueError as exc:
            raise GoalError(f"score is not a number: {lines[-1]!r}") from exc
        if not math.isfinite(value):
            raise GoalError("score is not finite")
        return {
            "name": metric.name,
            "value": value,
            "direction": metric.direction,
            "target": metric.target,
        }

    def _worse(self, value: float, best: float) -> bool:
        metric = self.goal.goal_test.metric
        if metric is None:
            return False
        return value > best if metric.direction == "min" else value < best

    def _better(self, value: float, best: float) -> bool:
        metric = self.goal.goal_test.metric
        if metric is None:
            return False
        return value < best if metric.direction == "min" else value > best

    def _record_score(self, state: dict[str, Any], value: float) -> None:
        best = state["best_score"]
        if best is None or self._better(value, best):
            state["best_score"] = value
            state["best_round"] = state["round"]
            state["files_at_best"] = True
            state["counters"]["no_progress_rounds"] = 0
            state["counters"]["repeated_failures"] = 0
        else:
            state["counters"]["no_progress_rounds"] += 1

    def _round_continues(
        self, state: dict[str, Any], reason: str, *, repeated: bool = False
    ) -> str:
        state["counters"]["goal_test_failures"] += 1
        self.store.append_decision(
            {"round": state["round"], "decision": "continue", "reason": reason}
        )
        if state["counters"]["goal_test_failures"] >= self.goal.kill.goal_test_failures:
            return self._kill(state, "goal_test_failures", reason)
        self._write_record(state, decision="continue")
        state["round"] += 1
        if state["round"] > self.goal.budget.max_rounds:
            return self._stop_for_budget(state, "round cap")
        state["phase"] = "proposing"
        return state["phase"]

    def _fail_round(
        self, state: dict[str, Any], reason: str, *, pending_clear: bool = False
    ) -> str:
        state["counters"]["repeated_failures"] += 1
        state["counters"]["no_progress_rounds"] += 1
        if pending_clear:
            state["pending_approval"] = None
        self.store.append_decision(
            {"round": state["round"], "decision": "continue", "reason": reason}
        )
        if self._kill_check(state):
            return state["phase"]
        self._write_record(state, decision="continue")
        state["round"] += 1
        if state["round"] > self.goal.budget.max_rounds:
            return self._stop_for_budget(state, "round cap")
        state["phase"] = "proposing"
        return state["phase"]

    def _retry_rollback(self, state: dict[str, Any], reason: str) -> str:
        state["counters"]["repeated_failures"] += 1
        state["counters"]["no_progress_rounds"] += 1
        self.store.append_decision(
            {"round": state["round"], "decision": "continue", "reason": reason}
        )
        if state["counters"]["repeated_failures"] >= self.goal.kill.repeated_failures:
            return self._kill(state, "repeated_failures", reason)
        if self._budget_stop(state):
            return state["phase"]
        if self._apply is None:
            state["phase"] = "proposing"
            return state["phase"]
        try:
            approval = self.backend.create_rollback(
                self.goal, self._apply, state["round"]
            )
        except Exception:
            state["phase"] = "proposing"
            return state["phase"]
        self._rollback = approval
        self.store.clear_decision(state["round"], "rollback")
        self._decision = None
        self._count_job(state)
        state["pending_approval"] = {
            "round": state["round"],
            "step": "rollback",
            "work_item": approval.work_item,
            "nonce": approval.nonce,
            "content_hash": approval.content_hash,
        }
        self._write_approval(state["round"], "rollback", approval)
        state["phase"] = "waiting_rollback_approval"
        return state["phase"]

    def _pending_nonce(self, state: Mapping[str, Any]) -> str:
        pending = state.get("pending_approval") or {}
        return str(pending.get("nonce", ""))

    def _consume_decision(
        self, step: str, round_no: int, expected_nonce: str
    ) -> tuple[str, str] | None:
        if self._decision is not None and self._decision[0] == step:
            _, verdict, reason = self._decision
            self._decision = None
            return verdict, reason
        value = self.store.read_decision(round_no, step)
        if value is None:
            return None
        verdict = str(value.get("verdict"))
        if verdict == "approved" and str(value.get("nonce", "")) != expected_nonce:
            # A stale approval for an earlier Work Item in this round (a
            # rollback retry) must not approve the current one. G1: no job
            # without an approval for that exact Work Item.
            return None
        return verdict, str(value.get("reason", ""))

    def _charge_adapter_failure(
        self, state: dict[str, Any], exc: BaseException
    ) -> None:
        """Charge a failed adapter call's usage: tokens are spent either way."""

        usage = getattr(exc, "usage", None)
        if isinstance(usage, Usage):
            self._add_usage(state, usage)

    def _count_job(self, state: dict[str, Any]) -> None:
        state["budget_used"]["jobs"] += 1

    def _add_usage(self, state: dict[str, Any], usage: Usage) -> None:
        state["budget_used"]["tokens"] += int(usage.tokens)
        state["budget_used"]["cost_usd"] = round(
            float(state["budget_used"]["cost_usd"]) + float(usage.cost_usd), 6
        )
        state["budget_used"]["wall_minutes"] = round(
            float(state["budget_used"]["wall_minutes"]) + float(usage.wall_minutes),
            6,
        )

    def _budget_stop(self, state: dict[str, Any]) -> bool:
        budget = self.goal.budget
        used = state["budget_used"]
        if state["round"] > budget.max_rounds:
            return self._stop_for_budget(state, "round cap") == "stopped"
        if used["tokens"] >= budget.max_tokens:
            return self._stop_for_budget(state, "token cap") == "stopped"
        if used["cost_usd"] >= budget.max_cost_usd:
            return self._stop_for_budget(state, "cost cap") == "stopped"
        if used["wall_minutes"] >= budget.max_wall_minutes:
            return self._stop_for_budget(state, "wall cap") == "stopped"
        if used["jobs"] >= budget.max_jobs:
            return self._stop_for_budget(state, "job cap") == "stopped"
        return False

    def _stop_for_budget(self, state: dict[str, Any], cap: str) -> str:
        state["phase"] = "stopped"
        state["last_decision"] = "stop"
        self._write_record(state, decision="stop")
        self.store.append_decision(
            {"round": state["round"], "decision": "stop", "reason": cap}
        )
        return state["phase"]

    def _kill(self, state: dict[str, Any], rule: str, condition: str) -> str:
        state["phase"] = "killed"
        state["last_decision"] = "kill"
        entry = {
            "rule": rule,
            "round": state["round"],
            "condition": condition,
            "evidence": "decisions.jsonl",
        }
        self.store.append_kill(entry)
        self._write_record(state, decision="kill", kill=entry)
        self.store.append_decision(
            {"round": state["round"], "decision": "kill", "reason": condition}
        )
        return state["phase"]

    def _kill_check(self, state: dict[str, Any]) -> bool:
        counters = state["counters"]
        if counters["no_progress_rounds"] >= self.goal.kill.no_progress_rounds:
            return (
                self._kill(state, "no_progress_rounds", "no score progress") == "killed"
            )
        if counters["repeated_failures"] >= self.goal.kill.repeated_failures:
            return (
                self._kill(state, "repeated_failures", "consecutive failures")
                == "killed"
            )
        return False

    def _save(
        self,
        state: dict[str, Any],
        started: float | None = None,
        started_phase: str | None = None,
    ) -> None:
        if started is not None and started_phase is not None:
            if not started_phase.startswith(WAITING_PREFIX):
                state["budget_used"]["wall_minutes"] = round(
                    float(state["budget_used"]["wall_minutes"])
                    + max(0.0, self.clock() - started) / 60.0,
                    6,
                )
        self.store.save_state(state)

    def _write_approval(self, round_no: int, step: str, approval: Approval) -> None:
        round_dir = self.store.round_dir(round_no)
        round_dir.mkdir(parents=True, exist_ok=True)
        (round_dir / f"{step}-approval.json").write_text(
            json.dumps(
                {
                    "work_item": approval.work_item,
                    "nonce": approval.nonce,
                    "content_hash": approval.content_hash,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    def _write_result(self, round_no: int, step: str, status: JobStatus) -> None:
        round_dir = self.store.round_dir(round_no)
        round_dir.mkdir(parents=True, exist_ok=True)
        (round_dir / f"{step}-result.json").write_text(
            json.dumps(
                {
                    "outcome": status.outcome,
                    "patch_sha256": status.patch_sha256,
                    "error": status.error,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    def _write_round_goal_test(self, round_no: int, result: Mapping[str, Any]) -> None:
        round_dir = self.store.round_dir(round_no)
        round_dir.mkdir(parents=True, exist_ok=True)
        (round_dir / "goal-test.json").write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def _write_record(
        self,
        state: dict[str, Any],
        *,
        decision: str,
        kill: Mapping[str, Any] | None = None,
    ) -> None:
        round_no = state["round"]
        round_dir = self.store.round_dir(round_no)
        round_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": SCHEMA,
            "round": round_no,
            "proposal_sha256": self._proposal_sha256,
            "make": self._record_step(round_no, "make"),
            "apply": self._record_step(round_no, "apply"),
            "rollback": self._record_step(round_no, "rollback"),
            "goal_test": state.get("goal_test"),
            "budget_used": dict(state["budget_used"]),
            "counters": dict(state["counters"]),
            "decision": decision,
            "kill": dict(kill) if kill is not None else None,
        }
        validate_record(record)
        (round_dir / "record.json").write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def _record_step(self, round_no: int, step: str) -> dict[str, Any] | None:
        approval = self._read_approval(round_no, step)
        result_path = self.store.round_dir(round_no) / f"{step}-result.json"
        result = (
            json.loads(result_path.read_text(encoding="utf-8"))
            if result_path.is_file()
            else None
        )
        if approval is None and result is None:
            return None
        return {
            "work_item": approval.work_item if approval is not None else None,
            "approval": (
                {
                    "nonce": approval.nonce,
                    "content_hash": approval.content_hash,
                }
                if approval is not None
                else None
            ),
            "result": result,
        }

    def _load_round_artifacts(self, state: dict[str, Any]) -> None:
        round_no = state["round"]
        proposal_path = self.store.round_dir(round_no) / "proposal.json"
        if proposal_path.is_file():
            proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
            self._proposal = proposal
            self._proposal_sha256 = hashlib.sha256(
                json.dumps(proposal, sort_keys=True).encode("utf-8")
            ).hexdigest()
        for step in ("make", "apply", "rollback"):
            approval = self._read_approval(round_no, step)
            if approval is not None:
                setattr(self, f"_{step}", approval)
        result_path = self.store.round_dir(round_no) / "make-result.json"
        if result_path.is_file():
            result = json.loads(result_path.read_text(encoding="utf-8"))
            self._make_patch = result.get("patch_sha256")

    def _recover(self) -> None:
        state = self.store.load_state()
        if state["phase"] in TERMINAL_PHASES:
            return
        if self.store.stop_path.exists():
            return
        self._load_round_artifacts(state)
        if state["phase"].startswith(RUNNING_PREFIX):
            step = state["phase"][len(RUNNING_PREFIX) :].split("_")[0]
            approval = getattr(self, f"_{step}", None)
            if approval is None:
                raise GoalError(
                    f"state is {state['phase']} but "
                    f"{self.store.round_dir(state['round']) / f'{step}-approval.json'} "
                    "is missing"
                )
            status = self.backend.status(approval.work_item)
            if status.state in {"queued", "running"}:
                self._active_work_item = approval.work_item

    def _read_approval(self, round_no: int, step: str) -> Approval | None:
        path = self.store.round_dir(round_no) / f"{step}-approval.json"
        if not path.is_file():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        return Approval(
            work_item=value["work_item"],
            nonce=value["nonce"],
            content_hash=value["content_hash"],
            step=step,
        )


# --------------------------------------------------------------------------
# Process helpers


def _flock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _unflock(handle) -> None:
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _load(spec: str, project: Path):
    module_name, _, attr = spec.partition(":")
    module = importlib.import_module(module_name)
    factory = getattr(module, attr or "build")
    return factory(project)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", required=True, type=Path)
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--proposer", required=True, help="module:factory")
    parser.add_argument("--backend", required=True, help="module:factory")
    parser.add_argument("--evaluator", help="module:factory")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    args = parser.parse_args(argv)
    project = args.project_dir.resolve()
    os.environ["MAGNOLIA_GOAL_ID"] = args.goal_id
    proposer = _load(args.proposer, project)
    backend = _load(args.backend, project)
    evaluator = _load(args.evaluator, project) if args.evaluator else None
    driver = GoalDriver(
        project,
        args.goal_id,
        proposer=proposer,
        evaluator=evaluator,
        backend=backend,
    )
    return driver.run(once=args.once, interval=args.interval)


if __name__ == "__main__":
    main()
