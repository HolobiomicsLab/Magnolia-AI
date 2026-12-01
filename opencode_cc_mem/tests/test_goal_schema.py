"""G0-1 to G0-11: the goal file is strict and the goal-test files are frozen."""

from __future__ import annotations

import json
import re
import sys

import pytest

from router_runner.goal_schema import (
    Goal,
    GoalError,
    load_goal,
    snapshot_goal_test_files,
    validate_kill_entry,
    validate_record,
    validate_state,
)
from router_runner.testing.scratch_project import make_scratch_project


def _project(tmp_path):
    return make_scratch_project(
        tmp_path,
        "pilot",
        {
            "src/app.py": "def f():\n    return 1\n",
            "tests/test_app.py": (
                "from src.app import f\n\n" "def test_f():\n" "    assert f() == 1\n"
            ),
            "tools/goal_score.py": "print(0)\n",
        },
    )


def _valid(project) -> dict:
    return {
        "schema": 1,
        "goal": "make the tests pass",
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
            "argv": ["python3", "-m", "pytest", "tests/", "-q"],
            "timeout_seconds": 120,
            "score_argv": ["python3", "tools/goal_score.py", "tests/"],
            "metric": {"name": "failed_tests", "direction": "min", "target": 0},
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


def _parse(project, value) -> Goal:
    return Goal.from_dict(value, project.resolve())


def test_unknown_field_is_rejected(tmp_path):
    project = _project(tmp_path)
    value = _valid(project)
    value["extra"] = 1
    with pytest.raises(GoalError, match="unknown"):
        _parse(project, value)


def test_goal_test_and_score_are_argv_arrays_without_shell_syntax(tmp_path):
    project = _project(tmp_path)
    for field in ("argv", "score_argv"):
        for bad in (
            "python3 -m pytest",
            ["python3", ";", "-m", "pytest"],
            ["python3", "|", "-m", "pytest"],
            ["python3", "&&", "-m", "pytest"],
            ["python3", "$(whoami)"],
            ["python3", "`whoami`"],
        ):
            value = _valid(project)
            value["goal_test"][field] = bad
            with pytest.raises(GoalError):
                _parse(project, value)


@pytest.mark.parametrize(
    "target",
    [
        "/etc/passwd",
        "../x.py",
        "src//app.py",
        "./src/app.py",
        "src/./app.py",
        "src/app file.py",
    ],
)
def test_allowed_targets_must_be_clean_paths(tmp_path, target):
    project = _project(tmp_path)
    value = _valid(project)
    value["allowed"]["targets"] = [target]
    with pytest.raises(GoalError):
        _parse(project, value)


def test_forbid_list_cannot_be_empty(tmp_path):
    project = _project(tmp_path)
    value = _valid(project)
    value["allowed"]["forbid"] = []
    with pytest.raises(GoalError, match="forbid"):
        _parse(project, value)


@pytest.mark.parametrize(
    "field, bad",
    [
        ("max_rounds", 0),
        ("max_rounds", 101),
        ("max_tokens", 0),
        ("max_tokens", 2_000_001),
        ("max_cost_usd", -0.1),
        ("max_cost_usd", 50.1),
        ("max_wall_minutes", 0),
        ("max_wall_minutes", 1441),
        ("max_jobs", 0),
        ("max_jobs", 1001),
    ],
)
def test_budget_fields_are_positive_and_capped(tmp_path, field, bad):
    project = _project(tmp_path)
    value = _valid(project)
    value["budget"][field] = bad
    with pytest.raises(GoalError):
        _parse(project, value)


def test_approval_mode_is_per_round_in_the_pilot(tmp_path):
    project = _project(tmp_path)
    value = _valid(project)
    value["approval"] = "auto"
    with pytest.raises(GoalError, match="per_round"):
        _parse(project, value)


def test_goal_test_files_are_disjoint_from_allowed_targets(tmp_path):
    project = _project(tmp_path)
    value = _valid(project)
    value["allowed"]["targets"] = ["tests/test_app.py"]
    value["allowed"]["read_only"] = ["tools/**"]
    with pytest.raises(GoalError, match="intersect"):
        _parse(project, value)


def test_goal_test_files_are_snapshotted_at_start(tmp_path):
    project = _project(tmp_path)
    goal = _parse(project, _valid(project))
    snapshot = goal.snapshot(project)
    assert set(snapshot) == {"tests/test_app.py", "tools/goal_score.py"}
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in snapshot.values())

    direct = snapshot_goal_test_files(project, ["tests/**", "tools/goal_score.py"])
    assert direct == snapshot

    before = snapshot["tests/test_app.py"]
    (project / "tests" / "test_app.py").write_text(
        "def test_f():\n    assert True\n", encoding="utf-8"
    )
    after = snapshot_goal_test_files(project, ["tests/**", "tools/goal_score.py"])
    assert after["tests/test_app.py"] != before


def test_score_script_is_a_snapshotted_goal_test_file(tmp_path):
    project = _project(tmp_path)

    value = _valid(project)
    value["goal_test_files"] = ["tests/**"]
    with pytest.raises(GoalError, match="not in goal_test_files"):
        _parse(project, value)

    value = _valid(project)
    value["allowed"]["forbid"] = [
        "agent.json",
        "opencode.json",
        "GOAL.md",
        ".magnolia/**",
        "inbox/**",
        "tests/**",
    ]
    with pytest.raises(GoalError, match="not in allowed.forbid"):
        _parse(project, value)

    goal = _parse(project, _valid(project))
    assert "tools/goal_score.py" in goal.snapshot(project)


def test_metric_accepts_float_and_rejects_bad_values(tmp_path):
    project = _project(tmp_path)

    value = _valid(project)
    value["goal_test"]["metric"]["target"] = -9.4
    goal = _parse(project, value)
    assert goal.goal_test.metric is not None
    assert goal.goal_test.metric.target == -9.4

    for bad in (
        {"name": "score", "direction": "down", "target": 0},
        {"name": "score", "direction": "min", "target": float("nan")},
        {"name": "score", "direction": "min", "target": float("inf")},
        {"name": "score", "direction": "min", "target": True},
        {"name": "score", "direction": "min", "target": "0"},
    ):
        value = _valid(project)
        value["goal_test"]["metric"] = bad
        with pytest.raises(GoalError):
            _parse(project, value)


def test_kill_block_includes_goal_test_failures(tmp_path):
    project = _project(tmp_path)

    value = _valid(project)
    del value["kill"]["goal_test_failures"]
    with pytest.raises(GoalError, match="goal_test_failures"):
        _parse(project, value)

    for bad in (0, -1, 101):
        value = _valid(project)
        value["kill"]["goal_test_failures"] = bad
        with pytest.raises(GoalError):
            _parse(project, value)


# --------------------------------------------------------------------------
# Review-driven negative cases


@pytest.mark.parametrize(
    "path",
    [
        ("allowed",),
        ("goal_test",),
        ("goal_test", "metric"),
        ("budget",),
        ("proposer",),
        ("evaluator",),
        ("kill",),
    ],
)
def test_unknown_fields_in_nested_blocks_are_rejected(tmp_path, path):
    project = _project(tmp_path)
    value = _valid(project)
    block = value
    for key in path:
        block = block[key]
    block["extra"] = 1
    with pytest.raises(GoalError, match="unknown"):
        _parse(project, value)


def test_goal_test_files_nested_symlinks_and_bytecode(tmp_path):
    project = _project(tmp_path)
    (project / "tests" / "sub").mkdir()
    (project / "tests" / "sub" / "test_nested.py").write_text(
        "def test_x():\n    assert True\n", encoding="utf-8"
    )
    goal = _parse(project, _valid(project))
    assert "tests/sub/test_nested.py" in goal.snapshot(project)

    link = project / "tests" / "link.py"
    link.symlink_to(project / "tests" / "test_app.py")
    with pytest.raises(GoalError, match="symlink"):
        _parse(project, _valid(project))
    link.unlink()

    linkdir = project / "tests" / "linkdir"
    linkdir.symlink_to(project / "tests" / "sub")
    with pytest.raises(GoalError, match="symlink"):
        _parse(project, _valid(project))
    linkdir.unlink()

    broken = project / "tests" / "broken.py"
    broken.symlink_to(project / "tests" / "missing.py")
    with pytest.raises(GoalError, match="symlink"):
        _parse(project, _valid(project))
    broken.unlink()

    pycache = project / "tests" / "__pycache__"
    pycache.mkdir()
    (pycache / "x.cpython-312.pyc").write_bytes(b"x")
    with pytest.raises(GoalError, match="bytecode"):
        _parse(project, _valid(project))


def test_target_cannot_be_read_only_or_forbidden(tmp_path):
    project = _project(tmp_path)

    value = _valid(project)
    value["allowed"]["read_only"] = ["src/**"]
    with pytest.raises(GoalError, match="read_only"):
        _parse(project, value)

    value = _valid(project)
    value["allowed"]["forbid"].append("src/**")
    with pytest.raises(GoalError, match="forbid"):
        _parse(project, value)


def test_matches_distinguishes_star_from_double_star(tmp_path):
    project = _project(tmp_path)
    (project / "tests" / "sub").mkdir()
    (project / "tests" / "sub" / "test_nested.py").write_text(
        "def test_x():\n    assert True\n", encoding="utf-8"
    )

    # A single-star forbid must not cover a nested test file.
    value = _valid(project)
    value["allowed"]["forbid"] = [
        "agent.json",
        "opencode.json",
        "GOAL.md",
        ".magnolia/**",
        "inbox/**",
        "tests/*",
        "tools/**",
    ]
    with pytest.raises(GoalError, match="not in allowed.forbid"):
        _parse(project, value)

    # A double-star in the middle must match at zero depth.
    value = _valid(project)
    value["goal_test_files"] = ["tests/**/test_*.py", "tools/goal_score.py"]
    value["allowed"]["forbid"] = [
        "agent.json",
        "opencode.json",
        "GOAL.md",
        ".magnolia/**",
        "inbox/**",
        "tests/**/test_*.py",
        "tools/**",
    ]
    goal = _parse(project, value)
    assert "tests/test_app.py" in goal.snapshot(project)
    assert "tests/sub/test_nested.py" in goal.snapshot(project)


@pytest.mark.parametrize(
    "targets",
    [
        ["src/missing.py"],
        ["src"],
        ["agent.json"],
        [],
        ["src/app.py", "src/app.py"],
    ],
)
def test_target_edge_cases_are_rejected(tmp_path, targets):
    project = _project(tmp_path)
    value = _valid(project)
    value["allowed"]["targets"] = targets
    with pytest.raises(GoalError):
        _parse(project, value)


def test_symlink_target_is_rejected(tmp_path):
    project = _project(tmp_path)
    link = project / "src" / "link.py"
    link.symlink_to(project / "src" / "app.py")
    value = _valid(project)
    value["allowed"]["targets"] = ["src/link.py"]
    with pytest.raises(GoalError, match="symlink"):
        _parse(project, value)


def test_score_argv_absolute_project_path_is_checked(tmp_path):
    project = _project(tmp_path)
    value = _valid(project)
    value["goal_test"]["score_argv"] = [
        sys.executable,
        str(project / "tools" / "goal_score.py"),
        "tests/",
    ]
    goal = _parse(project, value)
    assert "tools/goal_score.py" in goal.snapshot(project)

    value = _valid(project)
    value["goal_test_files"] = ["tests/**"]
    value["goal_test"]["score_argv"] = [
        sys.executable,
        str(project / "tools" / "goal_score.py"),
        "tests/",
    ]
    with pytest.raises(GoalError, match="not in goal_test_files"):
        _parse(project, value)


def test_symlinked_score_script_is_rejected(tmp_path):
    project = _project(tmp_path)
    link = project / "tools" / "score_link.py"
    link.symlink_to(project / "tools" / "goal_score.py")
    value = _valid(project)
    value["goal_test"]["score_argv"] = [
        "python3",
        "tools/score_link.py",
        "tests/",
    ]
    with pytest.raises(GoalError, match="symlink"):
        _parse(project, value)


def test_score_argv_and_metric_are_both_present_or_absent(tmp_path):
    project = _project(tmp_path)

    value = _valid(project)
    del value["goal_test"]["metric"]
    with pytest.raises(GoalError, match="both present"):
        _parse(project, value)

    value = _valid(project)
    del value["goal_test"]["score_argv"]
    with pytest.raises(GoalError, match="both present"):
        _parse(project, value)

    value = _valid(project)
    del value["goal_test"]["score_argv"]
    del value["goal_test"]["metric"]
    goal = _parse(project, value)
    assert goal.goal_test.score_argv is None
    assert goal.goal_test.metric is None


def test_adapter_timeout_and_schema_rules(tmp_path):
    project = _project(tmp_path)

    for key in ("proposer", "evaluator"):
        value = _valid(project)
        value[key]["agent"] = "campaign-worker"
        with pytest.raises(GoalError, match="project-reader"):
            _parse(project, value)

    for bad in (0, 3601, True):
        value = _valid(project)
        value["goal_test"]["timeout_seconds"] = bad
        with pytest.raises(GoalError):
            _parse(project, value)

    for bad in (2, True, 1.0):
        value = _valid(project)
        value["schema"] = bad
        with pytest.raises(GoalError, match="schema"):
            _parse(project, value)


def test_budget_and_kill_type_edges(tmp_path):
    project = _project(tmp_path)

    for field, bad in (
        ("max_rounds", True),
        ("max_tokens", 1.5),
        ("max_cost_usd", True),
        ("max_cost_usd", float("nan")),
        ("max_cost_usd", float("inf")),
        ("max_wall_minutes", -1),
    ):
        value = _valid(project)
        value["budget"][field] = bad
        with pytest.raises(GoalError):
            _parse(project, value)

    for field, bad in (
        ("no_progress_rounds", 0),
        ("no_progress_rounds", 101),
        ("repeated_failures", 0),
        ("repeated_failures", 101),
    ):
        value = _valid(project)
        value["kill"][field] = bad
        with pytest.raises(GoalError):
            _parse(project, value)


def test_load_goal_reads_json_and_rejects_bad_input(tmp_path):
    project = _project(tmp_path)
    path = project / "goal.json"
    path.write_text(json.dumps(_valid(project)), encoding="utf-8")
    goal = load_goal(path, project)
    assert goal.goal == "make the tests pass"

    bad = project / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(GoalError, match="not valid JSON"):
        load_goal(bad, project)

    with pytest.raises(GoalError, match="cannot read"):
        load_goal(project / "missing.json", project)


def _state(**overrides):
    state = {
        "schema": 1,
        "phase": "queued",
        "round": 0,
        "budget_used": {
            "tokens": 0,
            "cost_usd": 0.0,
            "wall_minutes": 0,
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
        "files_at_best": False,
        "last_decision": None,
        "goal_test": None,
    }
    state.update(overrides)
    return state


def test_validate_state_accepts_queued_and_enforces_pending_approval():
    validate_state(_state())
    validate_state(
        _state(
            budget_used={
                "tokens": 0,
                "cost_usd": 0.0,
                "wall_minutes": 0.5,
                "jobs": 0,
            }
        )
    )

    with pytest.raises(GoalError, match="required"):
        validate_state(_state(phase="waiting_make_approval"))

    with pytest.raises(GoalError, match="step"):
        validate_state(
            _state(
                phase="waiting_make_approval",
                pending_approval={
                    "round": 0,
                    "step": "apply",
                    "work_item": "wi_1",
                    "nonce": "n",
                    "content_hash": "h",
                },
            )
        )

    with pytest.raises(GoalError, match="null"):
        validate_state(
            _state(
                pending_approval={
                    "round": 0,
                    "step": "make",
                    "work_item": "wi_1",
                    "nonce": "n",
                    "content_hash": "h",
                }
            )
        )

    with pytest.raises(GoalError, match="counters"):
        validate_state(_state(counters={"no_progress_rounds": 0}))

    with pytest.raises(GoalError, match="budget_used"):
        validate_state(_state(budget_used={"tokens": 0}))


def _record(**overrides):
    record = {
        "schema": 1,
        "round": 1,
        "proposal_sha256": None,
        "make": None,
        "apply": None,
        "rollback": None,
        "goal_test": None,
        "budget_used": {
            "tokens": 0,
            "cost_usd": 0.0,
            "wall_minutes": 0,
            "jobs": 0,
        },
        "counters": {
            "no_progress_rounds": 0,
            "repeated_failures": 0,
            "goal_test_failures": 0,
        },
        "decision": "continue",
        "kill": None,
    }
    record.update(overrides)
    return record


def test_validate_record_allows_failure_records_and_checks_counters():
    validate_record(_record())
    validate_record(_record(decision="complete"))
    validate_record(
        _record(
            goal_test={
                "exit": 1,
                "metric": {
                    "name": "failed_tests",
                    "value": 4.0,
                    "direction": "min",
                    "target": 0,
                },
                "hash": "a" * 64,
                "files_sha256": {"tests/test_app.py": "b" * 64},
            }
        )
    )
    # An exit-code-only goal has no metric.
    validate_record(
        _record(
            goal_test={
                "exit": 1,
                "hash": "a" * 64,
                "files_sha256": {"tests/test_app.py": "b" * 64},
            }
        )
    )

    with pytest.raises(GoalError, match="counters"):
        validate_record(_record(counters={}))

    with pytest.raises(GoalError, match="decision"):
        validate_record(_record(decision="retry"))

    with pytest.raises(GoalError, match="rule"):
        validate_record(_record(kill={"round": 1}))


def test_validate_kill_entry():
    validate_kill_entry(
        {
            "rule": "no_progress_rounds",
            "round": 3,
            "condition": "score 5 for 3 rounds",
            "evidence": "decisions.jsonl",
        }
    )

    with pytest.raises(GoalError, match="rule"):
        validate_kill_entry({"round": 3, "condition": "x", "evidence": "y"})
