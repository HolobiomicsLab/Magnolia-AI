"""G4: the human door for goal mode.

Seven commands live here, and ``front.py`` dispatches to them:

``goal start``, ``status``, ``approve``, ``reject``, ``resume``, ``stop``,
``log``.

The rules from the plan:

- only a human approves: ``goal approve`` needs a TTY, and it passes the
  human's nonce to the engine; the driver never approves;
- ``start`` refuses an existing store unless ``--force``, and ``--force``
  only archives a finished store;
- ``approve`` refuses when ``STOP`` exists or the phase is not the matching
  wait;
- ``approve`` and ``reject`` start a fresh ``--once`` driver afterwards;
- ``stop`` needs no driver lock.

The tests inject a fake proposer and backend, so no model runs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

from router_runner import front
from router_runner.goal_backend import FrontChangeBackend
from router_runner.goal_driver import GoalDriver, GoalStore
from router_runner.goal_propose import GoalEvaluator, GoalProposer
from router_runner.goal_schema import TERMINAL_PHASES, GoalError, load_goal

STEPS = ("make", "apply", "rollback")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
WAITING = "waiting_"
RUNNING = "running_"


class GoalFrontError(Exception):
    """A refusal with the front's exit code (2 usage, 3 safety)."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class _NullAdapter:
    """A placeholder for commands that never propose or evaluate."""

    def propose(self, goal, state, records):  # pragma: no cover - never called
        raise GoalFrontError("this command cannot propose", 5)

    def evaluate(self, goal, state, result):  # pragma: no cover
        raise GoalFrontError("this command cannot evaluate", 5)


def _project(root: str | Path | None, lane: str) -> Path:
    try:
        return front._change_lane(root, lane)
    except front.FrontError as exc:
        raise GoalFrontError(str(exc), exc.code) from exc


def _check_id(goal_id: str) -> str:
    if not _ID.fullmatch(goal_id):
        raise GoalFrontError(f"invalid goal id: {goal_id}", 2)
    return goal_id


def _store(project: Path, goal_id: str) -> GoalStore:
    store = GoalStore(project, _check_id(goal_id))
    if not store.exists():
        raise GoalFrontError(f"no goal store for {goal_id}", 2)
    return store


def _backend_for(
    project: Path, store: GoalStore, backend: Any = None, root: Any = None
) -> Any:
    if backend is not None:
        return backend
    return FrontChangeBackend(project, root=root, store_root=store.root)


def _proposer_for(project: Path, store: GoalStore, proposer: Any = None) -> Any:
    if proposer is not None:
        return proposer
    return GoalProposer(project, store_root=store.root)


def _evaluator_for(project: Path, evaluator: Any = None) -> Any:
    if evaluator is not None:
        return evaluator
    return GoalEvaluator(project)


def _driver(
    project: Path, goal_id: str, *, proposer: Any, backend: Any, evaluator: Any = None
):
    return GoalDriver(
        project,
        goal_id,
        proposer=proposer,
        evaluator=evaluator,
        backend=backend,
    )


def _state(store: GoalStore) -> dict[str, Any]:
    return store.load_state()


def _round_key(path: Path) -> int:
    try:
        return int(path.parent.name)
    except ValueError:
        return 0


def _round_work_items(store: GoalStore, state: Mapping[str, Any]) -> list[str]:
    """The Work Items of the current round that could still run."""

    phase = state["phase"]
    steps: list[str] = []
    if phase.startswith(RUNNING):
        steps.append(phase[len(RUNNING) :].split("_")[0])
    elif phase.startswith("approved_"):
        steps.append(phase[len("approved_") :])
    elif phase.startswith(WAITING):
        pending = state.get("pending_approval") or {}
        step = pending.get("step")
        if isinstance(step, str):
            steps.append(step)
    items: list[str] = []
    for step in steps:
        path = store.round_dir(state["round"]) / f"{step}-approval.json"
        if not path.is_file():
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        work_item = value.get("work_item")
        if isinstance(work_item, str) and work_item:
            items.append(work_item)
    return items


# --------------------------------------------------------------------------
# start


def goal_start(
    lane: str,
    goal_file: str | Path,
    *,
    goal_id: str | None = None,
    force: bool = False,
    root: str | Path | None = None,
    proposer: Any = None,
    evaluator: Any = None,
    backend: Any = None,
) -> dict[str, Any]:
    project = _project(root, lane)
    try:
        load_goal(goal_file, project)
    except GoalError as exc:
        raise GoalFrontError(f"invalid goal: {exc}", 2) from exc
    goal_id = _check_id(goal_id or Path(goal_file).stem)
    store = GoalStore(project, goal_id)
    if store.exists():
        state = _state(store)
        if not force:
            raise GoalFrontError(f"the goal store already exists: {store.root}", 2)
        if state["phase"] not in TERMINAL_PHASES:
            raise GoalFrontError(
                f"cannot force a goal in phase {state['phase']}; it is not finished",
                3,
            )
        archived = store.root.with_name(f"{goal_id}.bak-{front._stamp()}")
        store.root.rename(archived)
    proposer = _proposer_for(project, store, proposer)
    evaluator = _evaluator_for(project, evaluator)
    backend = _backend_for(project, store, backend, root)
    try:
        driver = GoalDriver.create(
            project,
            goal_id,
            goal_file,
            proposer=proposer,
            evaluator=evaluator,
            backend=backend,
        )
        driver.run(once=True)
    except GoalError as exc:
        raise GoalFrontError(str(exc), 3) from exc
    state = _state(store)
    return {
        "goal_id": goal_id,
        "phase": state["phase"],
        "round": state["round"],
        "store": str(store.root),
    }


# --------------------------------------------------------------------------
# status


def goal_status(
    lane: str, goal_id: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    project = _project(root, lane)
    store = _store(project, goal_id)
    state = _state(store)
    pending = state.get("pending_approval")
    answer: dict[str, Any] = {
        "goal_id": goal_id,
        "phase": state["phase"],
        "round": state["round"],
        "budget_used": dict(state["budget_used"]),
        "counters": dict(state["counters"]),
        "best_score": state.get("best_score"),
        "best_round": state.get("best_round"),
        "last_decision": state.get("last_decision"),
        "goal_test": state.get("goal_test"),
        "files_at_best": state.get("files_at_best"),
        "pending": None,
    }
    if state["phase"].startswith(WAITING) and pending is not None:
        answer["pending"] = {
            "round": pending.get("round"),
            "step": pending.get("step"),
            "work_item": pending.get("work_item"),
            "nonce": pending.get("nonce"),
            "content_hash": pending.get("content_hash"),
        }
    return answer


# --------------------------------------------------------------------------
# approve and reject


def goal_approve(
    lane: str,
    goal_id: str,
    round_no: int,
    step: str,
    nonce: str,
    *,
    root: str | Path | None = None,
    require_terminal: bool = True,
    backend: Any = None,
    spawn: bool = True,
) -> dict[str, Any]:
    if require_terminal:
        front._require_terminal()
    if step not in STEPS:
        raise GoalFrontError(f"unknown step: {step}", 2)
    project = _project(root, lane)
    store = _store(project, goal_id)
    if store.stop_path.exists():
        raise GoalFrontError(
            "STOP exists; the goal is stopped and cannot be approved", 3
        )
    state = _state(store)
    expected = f"{WAITING}{step}_approval"
    if state["phase"] != expected:
        raise GoalFrontError(f"the goal is {state['phase']}, not {expected}", 3)
    pending = state.get("pending_approval") or {}
    if int(pending.get("round", -1)) != int(round_no) or pending.get("step") != step:
        raise GoalFrontError("the round and step do not match the pending approval", 3)
    if pending.get("nonce") != nonce:
        raise GoalFrontError("the nonce does not match the pending approval", 3)
    work_item = pending.get("work_item")
    if not isinstance(work_item, str) or not work_item:
        raise GoalFrontError("the pending approval holds no Work Item", 3)
    backend = _backend_for(project, store, backend, root)
    try:
        # The human action on the engine: single-use, content-bound nonce.
        backend.approve_work_item(work_item, nonce)
    except Exception as exc:
        raise GoalFrontError(f"the engine refused the approval: {exc}", 3) from exc
    try:
        _driver(project, goal_id, proposer=_NullAdapter(), backend=backend).approve(
            step, nonce
        )
    except GoalError as exc:
        raise GoalFrontError(str(exc), 3) from exc
    if spawn and not store.stop_path.exists():
        spawn_once(project, goal_id, root=root)
    return {
        "goal_id": goal_id,
        "round": round_no,
        "step": step,
        "work_item": work_item,
        "approved": True,
    }


def goal_reject(
    lane: str,
    goal_id: str,
    round_no: int,
    *,
    step: str | None = None,
    reason: str = "",
    root: str | Path | None = None,
    backend: Any = None,
    spawn: bool = True,
) -> dict[str, Any]:
    project = _project(root, lane)
    store = _store(project, goal_id)
    state = _state(store)
    if step is None:
        phase = state["phase"]
        if not phase.startswith(WAITING) or not phase.endswith("_approval"):
            raise GoalFrontError(f"the goal is {phase}; pass --step explicitly", 2)
        step = phase[len(WAITING) : -len("_approval")]
    if step not in STEPS:
        raise GoalFrontError(f"unknown step: {step}", 2)
    pending = state.get("pending_approval") or {}
    if int(pending.get("round", -1)) != int(round_no):
        raise GoalFrontError("the round does not match the pending approval", 3)
    backend = _backend_for(project, store, backend, root)
    try:
        _driver(project, goal_id, proposer=_NullAdapter(), backend=backend).reject(
            step, reason
        )
    except GoalError as exc:
        raise GoalFrontError(str(exc), 3) from exc
    if spawn and not store.stop_path.exists():
        spawn_once(project, goal_id, root=root)
    return {"goal_id": goal_id, "round": round_no, "step": step, "rejected": True}


# --------------------------------------------------------------------------
# resume, stop, log


def goal_resume(
    lane: str,
    goal_id: str,
    *,
    root: str | Path | None = None,
    spawn: bool = True,
) -> dict[str, Any]:
    project = _project(root, lane)
    store = _store(project, goal_id)
    if store.stop_path.exists():
        raise GoalFrontError("the goal is stopped; resume is refused", 3)
    pid = spawn_once(project, goal_id, root=root) if spawn else None
    return {"goal_id": goal_id, "started": spawn, "pid": pid}


def goal_stop(
    lane: str,
    goal_id: str,
    *,
    root: str | Path | None = None,
    backend: Any = None,
) -> dict[str, Any]:
    project = _project(root, lane)
    store = _store(project, goal_id)
    state = _state(store)
    backend = _backend_for(project, store, backend, root)
    driver = _driver(project, goal_id, proposer=_NullAdapter(), backend=backend)
    driver.stop()  # writes STOP; it holds no driver lock
    stopped: list[str] = []
    for work_item in _round_work_items(store, state):
        try:
            status = backend.status(work_item)
        except Exception:
            continue
        if status.state in {"completed", "failed"}:
            continue
        try:
            # A candidate cannot be stopped (the engine forbids it) and cannot
            # run either; a queued or running item must be halted.
            backend.stop(work_item)
        except Exception:
            continue
        stopped.append(work_item)
    return {"goal_id": goal_id, "stopped": True, "work_items": stopped}


def goal_log(
    lane: str, goal_id: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    project = _project(root, lane)
    store = _store(project, goal_id)
    records = []
    for path in sorted(store.rounds.glob("*/record.json"), key=_round_key):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    ledger: list[Mapping[str, Any]] = []
    if store.kill_path.is_file():
        for line in store.kill_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    ledger.append(json.loads(line))
                except ValueError:
                    continue
    return {"goal_id": goal_id, "rounds": records, "kill_ledger": ledger}


# --------------------------------------------------------------------------
# the detached --once run


def spawn_once(
    project: str | Path, goal_id: str, *, root: str | Path | None = None
) -> int | None:
    """Start one ``goal_driver --once`` run. It survives this call."""

    project = Path(project)
    store = GoalStore(project, goal_id)
    log = store.root / "driver.log"
    store.root.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "MAGNOLIA_GOAL_ID": goal_id,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if root is not None:
        environment["MAGNOLIA_GOAL_ROOT"] = str(root)
    with log.open("ab") as handle:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "router_runner.goal_driver",
                "--project-dir",
                str(project),
                "--goal-id",
                goal_id,
                "--proposer",
                "router_runner.goal_propose:build_proposer",
                "--backend",
                "router_runner.goal_backend:build_backend",
                "--evaluator",
                "router_runner.goal_propose:build_evaluator",
                "--once",
            ],
            cwd=str(front.CODE_ROOT),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=handle,
            start_new_session=True,
        )
    return process.pid


# --------------------------------------------------------------------------
# CLI glue


def dispatch(args: Any) -> dict[str, Any]:
    command = args.goal_command
    if command == "start":
        return goal_start(
            args.lane,
            args.goal,
            goal_id=args.goal_id,
            force=args.force,
        )
    if command == "status":
        return goal_status(args.lane, args.goal_id)
    if command == "approve":
        return goal_approve(
            args.lane,
            args.goal_id,
            args.round,
            args.step,
            args.nonce,
        )
    if command == "reject":
        return goal_reject(
            args.lane,
            args.goal_id,
            args.round,
            step=args.step,
            reason=args.reason,
        )
    if command == "resume":
        return goal_resume(args.lane, args.goal_id)
    if command == "stop":
        return goal_stop(args.lane, args.goal_id)
    if command == "log":
        return goal_log(args.lane, args.goal_id)
    raise GoalFrontError(f"unknown goal command: {command}", 2)
