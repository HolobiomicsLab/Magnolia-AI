"""Campaign agents must not read service credentials through any file tool."""

from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

AGENTS = (
    "campaign-worker",
    "campaign-reviewer",
)
ACTIONS = ("read", "glob", "grep")
SERVICE_FILES = (
    ".magnolia/campaign-service.json",
    ".magnolia/campaign-service.log",
    "projects/demo/.magnolia/campaign-service.json",
    "projects/demo/.magnolia/campaign-service.log",
)


def permissions(agent: str) -> list[dict]:
    path = Path(__file__).parents[1] / ".opencode" / "agents" / f"{agent}.md"
    frontmatter = path.read_text(encoding="utf-8").split("---", 2)[1]
    return yaml.safe_load(frontmatter)["permissions"]


def effect(rules: list[dict], action: str, resource: str) -> str:
    """Apply matching rules in order, with the default deny as a backstop."""
    matching = [
        rule for rule in rules
        if rule["action"] in (action, "*") and fnmatchcase(resource, rule["resource"])
    ]
    return matching[-1]["effect"] if matching else "deny"


@pytest.mark.parametrize("agent", AGENTS)
@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("resource", SERVICE_FILES)
def test_service_files_are_denied_for_every_file_read_action(agent, action, resource):
    assert effect(permissions(agent), action, resource) == "deny"


@pytest.mark.parametrize("agent", AGENTS)
@pytest.mark.parametrize("action", ACTIONS)
def test_unrelated_project_files_remain_readable(agent, action):
    assert effect(permissions(agent), action, "projects/demo/results/result.yaml") == "allow"


def test_worker_may_read_the_project_from_outside_its_run_directory():
    """The run directory is the session directory, and the project is outside it.

    On a linked git worktree OpenCode resolves the project to the main clone,
    so the project counts as an external directory. Observed 2026-11-27 in the
    M3-33 live run: every read of the project was refused before this rule.
    """

    rules = permissions("campaign-worker")
    project_file = (
        "/home/user/repos/project_magnolia-exp/opencode_cc_mem/projects/pilot/analysis/bug.py"
    )
    assert effect(rules, "external_directory", project_file) == "allow"
    assert effect(rules, "read", project_file) == "allow"
    # Reading the project does not grant a write outside work/**.
    assert effect(rules, "edit", project_file) == "deny"
    # Everything outside a project tree stays external and denied.
    assert effect(rules, "external_directory", "/home/user/.ssh/id_rsa") == "deny"
    assert effect(rules, "external_directory", "/home/user/repos/other/analysis/bug.py") == "deny"
