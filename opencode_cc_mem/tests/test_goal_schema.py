"""G0-1 to G0-11: the goal file is strict and the goal-test files are frozen."""

from __future__ import annotations

import re

import pytest

from router_runner.goal_schema import (
    Goal,
    GoalError,
    snapshot_goal_test_files,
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
