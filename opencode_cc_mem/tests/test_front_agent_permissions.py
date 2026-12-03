"""M2: the project-reader agent is locked to reading, searching and listing."""

from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / ".opencode" / "agents" / "project-reader.md"


def _frontmatter() -> dict:
    text = AGENT.read_text(encoding="utf-8")
    return yaml.safe_load(text.split("---", 2)[1])


def _permissions() -> list[dict]:
    return _frontmatter()["permissions"]


def _effect(rules: list[dict], action: str, resource: str) -> str:
    matching = [
        rule
        for rule in rules
        if rule["action"] in (action, "*") and fnmatchcase(resource, rule["resource"])
    ]
    return matching[-1]["effect"] if matching else "deny"


def test_reader_rule_list_starts_with_deny_all():
    rules = _permissions()
    assert rules[0] == {"action": "*", "resource": "*", "effect": "deny"}


def test_reader_allow_list_equals_the_expected_list():
    allows = [rule for rule in _permissions() if rule["effect"] == "allow"]
    assert {(rule["action"], rule["resource"]) for rule in allows} == {
        ("read", "*"),
        ("glob", "*"),
        ("grep", "*"),
    }


def test_reader_has_no_allow_for_write_shell_execute_or_tool_servers():
    rules = _permissions()
    for action in ("edit", "write", "patch", "shell", "execute", "subagent", "question"):
        assert _effect(rules, action, "anything") == "deny", action
    for action in ("read", "glob", "grep"):
        for resource in (
            ".env",
            "projects/demo/.env.local",
            ".magnolia/campaign-service.json",
            "projects/demo/.magnolia/campaign-service.log",
        ):
            assert _effect(rules, action, resource) == "deny", (action, resource)
        assert _effect(rules, action, "projects/demo/results/result.yaml") == "allow"


def test_reader_is_a_subagent_with_a_step_cap():
    data = _frontmatter()
    assert data["mode"] == "subagent"
    assert 1 <= int(data["steps"]) <= 20
