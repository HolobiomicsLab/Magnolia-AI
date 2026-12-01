"""Strict goal-mode schemas: the goal file, the state, the record, the ledger.

Goal mode is the loop above depth 3b (plan
``docs/goal-mode-plan-2026-11-30.md``). This module holds the data rules only;
the driver, the front commands and the adapters are later milestones.

The rules follow ``change_request.py``: unknown fields are rejected, paths are
clean relative paths, argv arrays carry no shell syntax, and the goal-test
files are snapshotted. The additions are the metric, the goal-test file set,
the five budget caps and the three kill counters.
"""

from __future__ import annotations

import glob
import hashlib
import json
import math
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Iterable, Mapping

from router_runner.change_request import (
    ChangeRequestError,
    check_path,
    check_verify_argv,
    has_symlink_component,
)

SCHEMA = 1

# The phase enum is defined once. The driver, the front and the tests import it.
PHASES = (
    "queued",
    "baseline",
    "proposing",
    "proposed",
    "waiting_make_approval",
    "approved_make",
    "running_make",
    "make_done",
    "waiting_apply_approval",
    "approved_apply",
    "running_apply",
    "apply_done",
    "evaluating",
    "waiting_rollback_approval",
    "approved_rollback",
    "running_rollback",
    "rollback_done",
    "recorded",
    "completed",
    "stopped",
    "killed",
)
TERMINAL_PHASES = ("completed", "stopped", "killed")

# The pilot uses 6 / 200k / $0.50 / 120 / 18. These caps are the outer limit
# for any goal file, not the pilot numbers.
GOAL_CAPS = {
    "max_rounds": 100,
    "max_tokens": 2_000_000,
    "max_cost_usd": 50.0,
    "max_wall_minutes": 1440,
    "max_jobs": 1000,
}
MAX_TIMEOUT_SECONDS = 3600

_TOP_KEYS = frozenset(
    {
        "schema",
        "goal",
        "allowed",
        "goal_test",
        "goal_test_files",
        "budget",
        "proposer",
        "evaluator",
        "approval",
        "kill",
    }
)
_ALLOWED_KEYS = frozenset({"targets", "read_only", "forbid"})
_GOAL_TEST_KEYS = frozenset({"argv", "timeout_seconds", "score_argv", "metric"})
_METRIC_KEYS = frozenset({"name", "direction", "target"})
_BUDGET_KEYS = frozenset(
    {"max_rounds", "max_tokens", "max_cost_usd", "max_wall_minutes", "max_jobs"}
)
_ADAPTER_KEYS = frozenset({"model", "agent"})
_KILL_KEYS = frozenset(
    {"no_progress_rounds", "repeated_failures", "goal_test_failures"}
)
_READ_ONLY_AGENT = "project-reader"

_STATE_KEYS = frozenset(
    {
        "schema",
        "phase",
        "round",
        "budget_used",
        "counters",
        "pending_approval",
        "best_score",
        "best_round",
        "files_at_best",
        "last_decision",
        "goal_test",
    }
)
_COUNTER_KEYS = frozenset(
    {"no_progress_rounds", "repeated_failures", "goal_test_failures"}
)
_PENDING_KEYS = frozenset({"round", "step", "work_item", "nonce", "content_hash"})
_RECORD_KEYS = frozenset(
    {
        "schema",
        "round",
        "proposal_sha256",
        "make",
        "apply",
        "rollback",
        "goal_test",
        "budget_used",
        "counters",
        "decision",
        "kill",
    }
)
_KILL_LEDGER_KEYS = frozenset({"rule", "round", "condition", "evidence"})
_BUDGET_USED_KEYS = frozenset({"tokens", "cost_usd", "wall_minutes", "jobs"})
_GOAL_TEST_RESULT_KEYS = frozenset(
    {"exit", "metric", "hash", "files_sha256", "attempts", "stdout", "stderr"}
)


class GoalError(ValueError):
    """A goal file, state or record that must not be accepted."""


@dataclass(frozen=True)
class Metric:
    name: str
    direction: str
    target: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "direction": self.direction,
            "target": self.target,
        }


@dataclass(frozen=True)
class GoalTest:
    argv: tuple[str, ...]
    timeout_seconds: int
    score_argv: tuple[str, ...] | None = None
    metric: Metric | None = None

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "argv": list(self.argv),
            "timeout_seconds": self.timeout_seconds,
        }
        if self.score_argv is not None:
            value["score_argv"] = list(self.score_argv)
        if self.metric is not None:
            value["metric"] = self.metric.to_dict()
        return value


@dataclass(frozen=True)
class Budget:
    max_rounds: int
    max_tokens: int
    max_cost_usd: float
    max_wall_minutes: int
    max_jobs: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_rounds": self.max_rounds,
            "max_tokens": self.max_tokens,
            "max_cost_usd": self.max_cost_usd,
            "max_wall_minutes": self.max_wall_minutes,
            "max_jobs": self.max_jobs,
        }


@dataclass(frozen=True)
class Adapter:
    model: str
    agent: str

    def to_dict(self) -> dict[str, Any]:
        return {"model": self.model, "agent": self.agent}


@dataclass(frozen=True)
class Kill:
    no_progress_rounds: int
    repeated_failures: int
    goal_test_failures: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "no_progress_rounds": self.no_progress_rounds,
            "repeated_failures": self.repeated_failures,
            "goal_test_failures": self.goal_test_failures,
        }


@dataclass(frozen=True)
class Goal:
    goal: str
    targets: tuple[str, ...]
    read_only: tuple[str, ...]
    forbid: tuple[str, ...]
    goal_test: GoalTest
    goal_test_files: tuple[str, ...]
    budget: Budget
    proposer: Adapter
    evaluator: Adapter
    approval: str
    kill: Kill

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "goal": self.goal,
            "allowed": {
                "targets": list(self.targets),
                "read_only": list(self.read_only),
                "forbid": list(self.forbid),
            },
            "goal_test": self.goal_test.to_dict(),
            "goal_test_files": list(self.goal_test_files),
            "budget": self.budget.to_dict(),
            "proposer": self.proposer.to_dict(),
            "evaluator": self.evaluator.to_dict(),
            "approval": self.approval,
            "kill": self.kill.to_dict(),
        }

    def snapshot(self, project: str | Path) -> dict[str, str]:
        """The goal-test file set and one SHA-256 per file."""

        return snapshot_goal_test_files(project, self.goal_test_files)

    @classmethod
    def from_dict(cls, value: Any, project: str | Path) -> "Goal":
        project = Path(project).resolve()
        if not isinstance(value, Mapping):
            raise GoalError("goal file must be a JSON object")
        _unknown(value, _TOP_KEYS, "goal")
        _schema_ok(value.get("schema"), "goal")
        goal_text = _text(value.get("goal"), "goal")

        allowed = _mapping(value.get("allowed"), "allowed")
        _unknown(allowed, _ALLOWED_KEYS, "allowed")
        raw_targets = allowed.get("targets")
        if not isinstance(raw_targets, list) or not raw_targets:
            raise GoalError("allowed.targets must be a non-empty list")
        targets = _one_order(
            (_check_target(project, item) for item in raw_targets),
            "allowed.targets",
        )

        raw_read_only = allowed.get("read_only", [])
        if not isinstance(raw_read_only, list):
            raise GoalError("allowed.read_only must be a list")
        read_only = _one_order(
            (_check_read_only(project, item) for item in raw_read_only),
            "allowed.read_only",
        )

        raw_forbid = allowed.get("forbid")
        if not isinstance(raw_forbid, list) or not raw_forbid:
            raise GoalError("allowed.forbid must be a non-empty list")
        forbid = _one_order(
            (_check_pattern(item, "allowed.forbid") for item in raw_forbid),
            "allowed.forbid",
        )

        goal_test = _goal_test(value.get("goal_test"))
        raw_files = value.get("goal_test_files")
        if not isinstance(raw_files, list) or not raw_files:
            raise GoalError("goal_test_files must be a non-empty list")
        goal_test_files = _one_order(
            (_check_pattern(item, "goal_test_files") for item in raw_files),
            "goal_test_files",
        )

        budget = _budget(value.get("budget"))
        proposer = _adapter(value.get("proposer"), "proposer")
        evaluator = _adapter(value.get("evaluator"), "evaluator")
        approval = value.get("approval")
        if approval != "per_round":
            raise GoalError("approval must be per_round in the pilot")
        kill = _kill(value.get("kill"))

        goal = cls(
            goal=goal_text,
            targets=targets,
            read_only=read_only,
            forbid=forbid,
            goal_test=goal_test,
            goal_test_files=goal_test_files,
            budget=budget,
            proposer=proposer,
            evaluator=evaluator,
            approval=approval,
            kill=kill,
        )
        goal._check_integrity(project)
        return goal

    def _check_integrity(self, project: Path) -> None:
        files = expand_goal_test_files(project, self.goal_test_files)
        overlap = sorted(set(files) & set(self.targets))
        if overlap:
            raise GoalError(
                "goal_test_files intersect allowed.targets: " + ", ".join(overlap)
            )
        both = sorted(
            target for target in self.targets if _matches(target, self.read_only)
        )
        if both:
            raise GoalError(
                "a path cannot be both a target and read_only: " + ", ".join(both)
            )
        forbidden_targets = sorted(
            target for target in self.targets if _matches(target, self.forbid)
        )
        if forbidden_targets:
            raise GoalError(
                "a target is in allowed.forbid: " + ", ".join(forbidden_targets)
            )
        not_forbidden = [
            relative for relative in files if not _matches(relative, self.forbid)
        ]
        if not_forbidden:
            raise GoalError(
                "goal-test file is not in allowed.forbid: "
                + ", ".join(sorted(not_forbidden))
            )
        scripts = _score_files(project, self.goal_test)
        missing_snapshot = [rel for rel in scripts if rel not in files]
        if missing_snapshot:
            raise GoalError(
                "score_argv script is not in goal_test_files: "
                + ", ".join(sorted(missing_snapshot))
            )


def load_goal(path: str | Path, project: str | Path) -> Goal:
    """Read and validate a goal file. Every error is a ``GoalError``."""

    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise GoalError(f"cannot read goal file: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise GoalError(f"goal file is not valid JSON: {exc}") from exc
    return Goal.from_dict(raw, project)


def expand_goal_test_files(
    project: str | Path, patterns: Iterable[str]
) -> dict[str, Path]:
    """Expand the goal-test globs to ``relative -> absolute`` files.

    Every pattern must match at least one regular file. A path that goes
    through a symlink is refused, as in ``change_request``. A ``__pycache__``
    component or a ``.pyc``/``.pyo`` file is refused: the goal-test subprocess
    sets ``PYTHONDONTWRITEBYTECODE=1``, so stale bytecode is never part of the
    snapshot.
    """

    project = Path(project).resolve()
    found: dict[str, Path] = {}
    for raw_pattern in patterns:
        pattern = _check_pattern(raw_pattern, "goal_test_files")
        # ``root_dir`` keeps glob metacharacters in the project path literal.
        # ``Path.glob("tests/**")`` yields directories only; ``glob`` with
        # ``recursive=True`` yields the files too, which is what the snapshot
        # needs.
        matches: list[tuple[str, Path]] = []
        for relative_text in glob.glob(pattern, root_dir=project, recursive=True):
            relative = Path(relative_text).as_posix()
            if has_symlink_component(project, relative):
                raise GoalError(
                    f"goal-test file may not go through a symlink: {relative}"
                )
            if _is_bytecode(relative):
                raise GoalError(f"goal_test_files may not include bytecode: {relative}")
            path = project / relative
            if path.is_file():
                matches.append((relative, path))
        if not matches:
            raise GoalError(f"goal_test_files pattern matches no file: {pattern}")
        for relative, path in matches:
            found[relative] = path
    return dict(sorted(found.items()))


def snapshot_goal_test_files(
    project: str | Path, patterns: Iterable[str]
) -> dict[str, str]:
    """The goal-test file set and one SHA-256 per file, at ``goal start``."""

    files = expand_goal_test_files(project, patterns)
    return {
        relative: hashlib.sha256(path.read_bytes()).hexdigest()
        for relative, path in files.items()
    }


def validate_state(value: Any) -> dict[str, Any]:
    """The state schema of Appendix A.2. Returns a shallow copy."""

    if not isinstance(value, Mapping):
        raise GoalError("state must be a JSON object")
    _unknown(value, _STATE_KEYS, "state")
    _required(value, _STATE_KEYS, "state")
    _schema_ok(value.get("schema"), "state")
    phase = value.get("phase")
    if phase not in PHASES:
        raise GoalError(f"unknown phase: {phase!r}")
    round_number = _non_negative_int(value.get("round"), "state.round")
    _budget_used(value.get("budget_used"), "state.budget_used")
    counters = _mapping(value.get("counters"), "state.counters")
    _unknown(counters, _COUNTER_KEYS, "state.counters")
    for key in _COUNTER_KEYS:
        _non_negative_int(counters.get(key), f"state.counters.{key}")
    best_score = value.get("best_score")
    if best_score is not None and not _finite_number(best_score):
        raise GoalError("state.best_score must be a finite number or null")
    best_round = value.get("best_round")
    if best_round is not None:
        _non_negative_int(best_round, "state.best_round")
    if not isinstance(value.get("files_at_best"), bool):
        raise GoalError("state.files_at_best must be a boolean")
    last_decision = value.get("last_decision")
    if last_decision is not None:
        _text(last_decision, "state.last_decision")
    goal_test = value.get("goal_test")
    if goal_test is not None:
        _goal_test_result(goal_test, "state.goal_test")
    pending = value.get("pending_approval")
    expected = {
        "waiting_make_approval": "make",
        "waiting_apply_approval": "apply",
        "waiting_rollback_approval": "rollback",
    }.get(phase)
    if expected is None:
        if pending is not None:
            raise GoalError(f"state.pending_approval must be null in phase {phase}")
    else:
        if pending is None:
            raise GoalError(f"state.pending_approval is required in phase {phase}")
        block = _pending_approval(pending)
        if block.get("step") != expected:
            raise GoalError(
                f"state.pending_approval.step must be {expected} in phase {phase}"
            )
        if block.get("round") != round_number:
            raise GoalError("state.pending_approval.round must equal state.round")
    return dict(value)


def validate_record(value: Any) -> dict[str, Any]:
    """The round-record schema of Appendix A.3. Returns a shallow copy."""

    if not isinstance(value, Mapping):
        raise GoalError("record must be a JSON object")
    _unknown(value, _RECORD_KEYS, "record")
    _required(value, _RECORD_KEYS, "record")
    _schema_ok(value.get("schema"), "record")
    _non_negative_int(value.get("round"), "record.round")
    proposal = value.get("proposal_sha256")
    if proposal is not None:
        _text(proposal, "record.proposal_sha256")
    for key in ("make", "apply"):
        if value.get(key) is not None:
            _mapping(value.get(key), f"record.{key}")
    if value.get("rollback") is not None:
        _mapping(value.get("rollback"), "record.rollback")
    goal_test = value.get("goal_test")
    if goal_test is not None:
        _goal_test_result(goal_test, "record.goal_test")
    _budget_used(value.get("budget_used"), "record.budget_used")
    counters = _mapping(value.get("counters"), "record.counters")
    _unknown(counters, _COUNTER_KEYS, "record.counters")
    for key in _COUNTER_KEYS:
        _non_negative_int(counters.get(key), f"record.counters.{key}")
    decision = value.get("decision")
    if decision not in {"continue", "complete", "stop", "kill", "rejected"}:
        raise GoalError(f"unknown record decision: {decision!r}")
    if value.get("kill") is not None:
        validate_kill_entry(value.get("kill"))
    return dict(value)


def validate_kill_entry(value: Any) -> dict[str, Any]:
    """One line of ``kill-ledger.jsonl``."""

    if not isinstance(value, Mapping):
        raise GoalError("kill entry must be a JSON object")
    _unknown(value, _KILL_LEDGER_KEYS, "kill entry")
    _text(value.get("rule"), "kill entry.rule")
    _non_negative_int(value.get("round"), "kill entry.round")
    _text(value.get("condition"), "kill entry.condition")
    _text(value.get("evidence"), "kill entry.evidence")
    return dict(value)


# --------------------------------------------------------------------------
# Parsers for the nested blocks


def _goal_test(value: Any) -> GoalTest:
    block = _mapping(value, "goal_test")
    _unknown(block, _GOAL_TEST_KEYS, "goal_test")
    argv = _argv(block.get("argv"), "goal_test.argv")
    timeout = _positive_int(
        block.get("timeout_seconds"),
        "goal_test.timeout_seconds",
        MAX_TIMEOUT_SECONDS,
    )
    raw_score = block.get("score_argv")
    raw_metric = block.get("metric")
    if (raw_score is None) != (raw_metric is None):
        raise GoalError(
            "goal_test.score_argv and goal_test.metric are both present or both absent"
        )
    score = _argv(raw_score, "goal_test.score_argv") if raw_score is not None else None
    metric = _metric(raw_metric) if raw_metric is not None else None
    return GoalTest(argv=argv, timeout_seconds=timeout, score_argv=score, metric=metric)


def _metric(value: Any) -> Metric:
    block = _mapping(value, "goal_test.metric")
    _unknown(block, _METRIC_KEYS, "goal_test.metric")
    name = _text(block.get("name"), "goal_test.metric.name")
    direction = block.get("direction")
    if direction not in {"min", "max"}:
        raise GoalError("goal_test.metric.direction must be min or max")
    target = block.get("target")
    if not _finite_number(target):
        raise GoalError("goal_test.metric.target must be a finite number")
    return Metric(name=name, direction=direction, target=float(target))


def _budget(value: Any) -> Budget:
    block = _mapping(value, "budget")
    _unknown(block, _BUDGET_KEYS, "budget")
    return Budget(
        max_rounds=_positive_int(
            block.get("max_rounds"), "budget.max_rounds", GOAL_CAPS["max_rounds"]
        ),
        max_tokens=_positive_int(
            block.get("max_tokens"), "budget.max_tokens", GOAL_CAPS["max_tokens"]
        ),
        max_cost_usd=_cost(
            block.get("max_cost_usd"), "budget.max_cost_usd", GOAL_CAPS["max_cost_usd"]
        ),
        max_wall_minutes=_positive_int(
            block.get("max_wall_minutes"),
            "budget.max_wall_minutes",
            GOAL_CAPS["max_wall_minutes"],
        ),
        max_jobs=_positive_int(
            block.get("max_jobs"), "budget.max_jobs", GOAL_CAPS["max_jobs"]
        ),
    )


def _adapter(value: Any, name: str) -> Adapter:
    block = _mapping(value, name)
    _unknown(block, _ADAPTER_KEYS, name)
    agent = _text(block.get("agent"), f"{name}.agent")
    if agent != _READ_ONLY_AGENT:
        raise GoalError(f"{name}.agent must be {_READ_ONLY_AGENT}")
    return Adapter(
        model=_text(block.get("model"), f"{name}.model"),
        agent=agent,
    )


def _kill(value: Any) -> Kill:
    block = _mapping(value, "kill")
    _unknown(block, _KILL_KEYS, "kill")
    return Kill(
        no_progress_rounds=_positive_int(
            block.get("no_progress_rounds"), "kill.no_progress_rounds", 100
        ),
        repeated_failures=_positive_int(
            block.get("repeated_failures"), "kill.repeated_failures", 100
        ),
        goal_test_failures=_positive_int(
            block.get("goal_test_failures"), "kill.goal_test_failures", 100
        ),
    )


def _pending_approval(value: Any) -> Mapping[str, Any]:
    block = _mapping(value, "state.pending_approval")
    _unknown(block, _PENDING_KEYS, "state.pending_approval")
    _non_negative_int(block.get("round"), "state.pending_approval.round")
    step = block.get("step")
    if step not in {"make", "apply", "rollback"}:
        raise GoalError("state.pending_approval.step must be make, apply or rollback")
    _text(block.get("work_item"), "state.pending_approval.work_item")
    _text(block.get("nonce"), "state.pending_approval.nonce")
    _text(block.get("content_hash"), "state.pending_approval.content_hash")
    return block


# --------------------------------------------------------------------------
# Path, argv and type helpers


def _check_target(project: Path, value: Any) -> str:
    try:
        relative, resolved = check_path(project, value)
    except ChangeRequestError as exc:
        raise GoalError(str(exc)) from exc
    if has_symlink_component(project, relative):
        raise GoalError(f"target may not go through a symlink: {relative}")
    if not resolved.is_file():
        raise GoalError(f"target must be an existing regular file: {relative}")
    return relative


def _check_read_only(project: Path, value: Any) -> str:
    pattern = _check_pattern(value, "allowed.read_only")
    matches = list(project.glob(pattern))
    if not matches:
        raise GoalError(f"allowed.read_only pattern matches nothing: {pattern}")
    return pattern


def _is_bytecode(relative: str) -> bool:
    parts = relative.split("/")
    return "__pycache__" in parts or relative.endswith((".pyc", ".pyo"))


def _check_pattern(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GoalError(f"{name} must be a non-empty string")
    pattern = value.strip()
    unclean = any(part in ("", ".", "..") for part in pattern.split("/"))
    if pattern.startswith("/") or "\\" in pattern or unclean:
        raise GoalError(f"{name} must be a clean relative pattern: {pattern}")
    if any(ch in pattern for ch in (" ", ",", ";", "\n", "\t")):
        raise GoalError(f"{name} may not contain spaces or separators: {pattern}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in pattern):
        raise GoalError(f"{name} may not contain control characters")
    return pattern


def _argv(value: Any, name: str) -> tuple[str, ...]:
    try:
        return check_verify_argv(value)
    except ChangeRequestError as exc:
        raise GoalError(f"{name}: {exc}") from exc


def _score_files(project: Path, goal_test: GoalTest) -> list[str]:
    """Project files named by ``score_argv`` (directories are skipped).

    An absolute token is accepted only when it points inside the project. A
    symlink component is refused, whether the token is relative or absolute.
    """

    if goal_test.score_argv is None:
        return []
    found: list[str] = []
    for token in goal_test.score_argv:
        candidate = Path(token)
        if candidate.is_absolute():
            try:
                relative_path = candidate.relative_to(project)
            except ValueError:
                try:
                    relative_path = candidate.resolve().relative_to(project)
                except ValueError:
                    # An external binary, e.g. /venv/bin/python3.
                    continue
            relative = relative_path.as_posix()
            if relative in ("", "."):
                continue
        else:
            relative = candidate.as_posix()
            if any(part in ("", ".", "..") for part in relative.split("/")):
                raise GoalError(f"score_argv path must be clean: {token}")
        if has_symlink_component(project, relative):
            raise GoalError(f"score_argv path may not go through a symlink: {relative}")
        path = project / relative
        if path.is_file():
            found.append(relative)
    return sorted(set(found))


def _matches(relative: str, patterns: Iterable[str]) -> bool:
    """Path-segment glob coverage for a concrete relative path.

    ``*`` matches inside one segment only; ``**`` matches zero or more
    segments. ``fnmatch`` alone lets ``*`` cross ``/`` and misses the
    zero-segment case of ``a/**/b``, so the matcher is written out.
    """

    parts = relative.split("/")
    return any(_match_parts(parts, pattern.split("/")) for pattern in patterns)


def _match_parts(path_parts: list[str], pattern_parts: list[str]) -> bool:
    if not pattern_parts:
        return not path_parts
    head = pattern_parts[0]
    if head == "**":
        for index in range(len(path_parts) + 1):
            if _match_parts(path_parts[index:], pattern_parts[1:]):
                return True
        return False
    if not path_parts:
        return False
    if not fnmatchcase(path_parts[0], head):
        return False
    return _match_parts(path_parts[1:], pattern_parts[1:])


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise GoalError(f"{name} must be a JSON object")
    return value


def _schema_ok(value: Any, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value != SCHEMA:
        raise GoalError(f"{name} schema must be {SCHEMA}")


def _required(value: Mapping[str, Any], keys: frozenset[str], name: str) -> None:
    missing = sorted(keys - set(value))
    if missing:
        raise GoalError(f"{name} is missing field(s): {', '.join(missing)}")


def _budget_used(value: Any, name: str) -> Mapping[str, Any]:
    block = _mapping(value, name)
    _unknown(block, _BUDGET_USED_KEYS, name)
    _non_negative_int(block.get("tokens"), f"{name}.tokens")
    _non_negative_number(block.get("cost_usd"), f"{name}.cost_usd")
    _non_negative_number(block.get("wall_minutes"), f"{name}.wall_minutes")
    _non_negative_int(block.get("jobs"), f"{name}.jobs")
    return block


def _non_negative_number(value: Any, name: str) -> float:
    if not _finite_number(value) or value < 0:
        raise GoalError(f"{name} must be a non-negative finite number")
    return float(value)


def _metric_result(value: Any, name: str) -> Mapping[str, Any]:
    block = _mapping(value, name)
    _unknown(block, frozenset({"name", "value", "direction", "target"}), name)
    _text(block.get("name"), f"{name}.name")
    if not _finite_number(block.get("value")):
        raise GoalError(f"{name}.value must be a finite number")
    if block.get("direction") not in {"min", "max"}:
        raise GoalError(f"{name}.direction must be min or max")
    if not _finite_number(block.get("target")):
        raise GoalError(f"{name}.target must be a finite number")
    return block


def _goal_test_result(value: Any, name: str) -> Mapping[str, Any]:
    block = _mapping(value, name)
    _unknown(block, _GOAL_TEST_RESULT_KEYS, name)
    exit_code = block.get("exit")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        raise GoalError(f"{name}.exit must be an integer")
    metric = block.get("metric")
    if metric is not None:
        _metric_result(metric, f"{name}.metric")
    _text(block.get("hash"), f"{name}.hash")
    files = _mapping(block.get("files_sha256"), f"{name}.files_sha256")
    for relative, digest in files.items():
        _text(relative, f"{name}.files_sha256 key")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise GoalError(f"{name}.files_sha256[{relative}] must be a SHA-256 hex")
    attempts = block.get("attempts")
    if attempts is not None:
        _positive_int(attempts, f"{name}.attempts", 100)
    for key in ("stdout", "stderr"):
        if block.get(key) is not None:
            _text(block.get(key), f"{name}.{key}")
    return block


def _unknown(value: Mapping[str, Any], allowed: frozenset[str], name: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise GoalError(f"{name} has unknown field(s): {', '.join(unknown)}")


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GoalError(f"{name} must be a non-empty string")
    return value.strip()


def _one_order(paths: Iterable[str], name: str) -> tuple[str, ...]:
    ordered = tuple(sorted(paths))
    repeated = sorted({item for item in ordered if ordered.count(item) > 1})
    if repeated:
        raise GoalError(f"{name} repeats a path: {', '.join(repeated)}")
    return ordered


def _positive_int(value: Any, name: str, cap: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise GoalError(f"{name} must be a positive integer")
    if value > cap:
        raise GoalError(f"{name}={value} exceeds the cap {cap}")
    return value


def _non_negative_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise GoalError(f"{name} must be a non-negative integer")
    return value


def _cost(value: Any, name: str, cap: float) -> float:
    if not _finite_number(value) or value < 0:
        raise GoalError(f"{name} must be a non-negative finite number")
    number = float(value)
    if number > cap:
        raise GoalError(f"{name}={value} exceeds the cap {cap}")
    return number


def _finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(number)
