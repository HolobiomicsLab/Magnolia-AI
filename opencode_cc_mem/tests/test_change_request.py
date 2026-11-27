"""M3-1 to M3-6 and M3-46: the change request is strict."""

from __future__ import annotations

import json
import sys

import pytest

from router_runner.change_request import ChangeRequest, ChangeRequestError
from router_runner.testing.scratch_project import make_scratch_project


def _project(tmp_path):
    return make_scratch_project(
        tmp_path, "pilot", {"analysis/x.py": "print(1)\n", "docs/readme.md": "hi\n"}
    )


def _valid(project) -> dict:
    return {
        "title": "fix x",
        "request": "change the print in analysis/x.py",
        "targets": ["analysis/x.py"],
        "read_only": ["docs/readme.md"],
        "verify": [sys.executable, "-m", "pytest", "-q"],
        "budget": {"max_tokens": 1000, "max_wall_minutes": 5, "max_cost_usd": 0.1},
    }


def _parse(project, value) -> ChangeRequest:
    return ChangeRequest.from_dict(value, project.resolve())


def test_unknown_field_is_rejected(tmp_path):
    project = _project(tmp_path)
    value = _valid(project)
    value["extra"] = 1
    with pytest.raises(ChangeRequestError):
        _parse(project, value)


def test_empty_request_or_title_is_rejected(tmp_path):
    project = _project(tmp_path)
    for key in ("title", "request"):
        value = _valid(project)
        value[key] = "  "
        with pytest.raises(ChangeRequestError):
            _parse(project, value)


@pytest.mark.parametrize(
    "target",
    [
        "/etc/passwd",
        "../x.py",
        "analysis/../../x.py",
        "analysis//x.py",
        "./analysis/x.py",
        "analysis/x y.py",
        "analysis/x,y.py",
        "analysis/x;y.py",
    ],
)
def test_target_that_is_absolute_or_climbs_is_rejected(tmp_path, target):
    project = _project(tmp_path)
    value = _valid(project)
    value["targets"] = [target]
    with pytest.raises(ChangeRequestError):
        _parse(project, value)


def test_target_must_be_an_existing_regular_file(tmp_path):
    project = _project(tmp_path)
    (project / "docs" / "dir").mkdir()
    (tmp_path / "outside.py").write_text("x\n", encoding="utf-8")
    (project / "link.py").symlink_to(tmp_path / "outside.py")

    for target in ("docs/dir", "missing.py", "link.py"):
        value = _valid(project)
        value["targets"] = [target]
        with pytest.raises(ChangeRequestError):
            _parse(project, value)


@pytest.mark.parametrize("bad", ["pytest -q", ["pytest", "-q; rm -rf x"], ["pytest", "$(id)"]])
def test_verify_must_be_an_argv_array_without_shell_syntax(tmp_path, bad):
    project = _project(tmp_path)
    value = _valid(project)
    value["verify"] = bad
    with pytest.raises(ChangeRequestError):
        _parse(project, value)


@pytest.mark.parametrize(
    "budget",
    [
        {"max_tokens": 200001},
        {"max_wall_minutes": 31},
        {"max_cost_usd": 0.51},
        {"max_tokens": 0},
        {"other": 1},
    ],
)
def test_budget_above_the_pack_caps_is_rejected(tmp_path, budget):
    project = _project(tmp_path)
    value = _valid(project)
    value["budget"] = budget
    with pytest.raises(ChangeRequestError):
        _parse(project, value)


@pytest.mark.parametrize(
    "target",
    [
        "agent.json",
        "opencode.json",
        "GOAL.md",
        ".magnolia/entries/x.md",
        "inbox/x.md",
        "runs/2026-11-27_x/control/protocol.json",
        "runs/2026-11-27_x/work/change.patch",
    ],
)
def test_target_that_defines_the_project_is_rejected(tmp_path, target):
    project = _project(tmp_path)
    (project / "runs" / "2026-11-27_x" / "control").mkdir(parents=True)
    (project / "runs" / "2026-11-27_x" / "control" / "protocol.json").write_text("{}\n")
    value = _valid(project)
    value["targets"] = [target]
    with pytest.raises(ChangeRequestError):
        _parse(project, value)
