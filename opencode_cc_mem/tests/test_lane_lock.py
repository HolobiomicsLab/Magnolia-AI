"""M1: talk lanes run under the locked lane-reader agent; builder lanes do not."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DAEMON = ROOT / "softwares" / "bin" / "magnolia-agents-daemon"
_LOADER = importlib.machinery.SourceFileLoader("agents_daemon_under_test", str(DAEMON))
_SPEC = importlib.util.spec_from_loader(_LOADER.name, _LOADER)
d = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(d)


def _letter(tmp_path: Path) -> Path:
    letter = tmp_path / "inbox" / "letter.task.md"
    letter.parent.mkdir(parents=True, exist_ok=True)
    letter.write_text("status: open\n\n# Task\n\nRead something.\n", encoding="utf-8")
    return letter


def _fake_run_once(calls: dict):
    def fake(model, project_dir, env, timeout_s, extra_args, run_log, binary="opencode"):
        calls["args"] = list(extra_args)
        return {
            "session_id": None,
            "final_text": "FINAL ANSWER: ok",
            "all_text": "FINAL ANSWER: ok",
            "n_tools": 0,
            "rc": 0,
            "stderr_tail": "",
        }

    return fake


def test_talk_lane_is_started_with_the_locked_agent(tmp_path, monkeypatch):
    seen: dict = {}

    def runner(agent, project_dir, root, prompt, timeout_s, **kwargs):
        seen.update(kwargs)
        return "FINAL ANSWER: ok"

    d.handle_task(
        _letter(tmp_path),
        "lane",
        str(tmp_path),
        runner=runner,
        lane_cfg={"always_on": {"enabled": True}},
    )
    assert seen.get("agent_name") == "lane-reader"

    calls: dict = {}
    monkeypatch.setattr(d, "_run_once", _fake_run_once(calls))
    d.default_runner(
        "lane",
        str(tmp_path / "project"),
        str(tmp_path),
        "letter",
        30,
        agent_name="lane-reader",
    )
    assert calls["args"][:2] == ["--agent", "lane-reader"]
    assert "--auto" not in calls["args"]


def test_builder_lane_keeps_its_agent(tmp_path, monkeypatch):
    assert d.lane_agent_name({"enabled": True, "model": "deepseek/deepseek-flash"}) is None

    calls: dict = {}
    monkeypatch.setattr(d, "_run_once", _fake_run_once(calls))
    d.default_runner("builder", str(tmp_path / "project"), str(tmp_path), "letter", 30)
    assert "--agent" not in calls["args"]


def test_lane_agent_field_selects_the_lock(tmp_path, monkeypatch):
    assert d.lane_agent_name({"lane_agent": "lane-reader"}) == "lane-reader"

    calls: dict = {}
    monkeypatch.setattr(d, "_run_once", _fake_run_once(calls))
    d.default_runner(
        "builder",
        str(tmp_path / "project"),
        str(tmp_path),
        "letter",
        30,
        agent_name=d.lane_agent_name({"lane_agent": "lane-reader"}),
    )
    assert calls["args"][:2] == ["--agent", "lane-reader"]


def _permissions() -> list[dict]:
    path = ROOT / ".opencode" / "agents" / "lane-reader.md"
    frontmatter = path.read_text(encoding="utf-8").split("---", 2)[1]
    return yaml.safe_load(frontmatter)["permissions"]


def _effect(rules: list[dict], action: str, resource: str) -> str:
    matching = [
        rule for rule in rules
        if rule["action"] in (action, "*") and fnmatchcase(resource, rule["resource"])
    ]
    return matching[-1]["effect"] if matching else "deny"


def test_lane_reader_rules_start_with_deny_all_and_allow_reading_only():
    rules = _permissions()
    assert rules[0] == {"action": "*", "resource": "*", "effect": "deny"}

    allows = [rule for rule in rules if rule["effect"] == "allow"]
    assert {(rule["action"], rule["resource"]) for rule in allows} == {
        ("read", "*"),
        ("glob", "*"),
        ("grep", "*"),
    }

    for action in ("edit", "write", "patch", "shell", "execute", "subagent"):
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
