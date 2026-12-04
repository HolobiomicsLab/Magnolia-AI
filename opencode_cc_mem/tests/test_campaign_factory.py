"""M3-32, M3-44, M3-45: one code path builds the runner, and a human stop wins.

The factory, the campaign stores and the engine are real. No worker runs:
these tests build a runner and read what it would use, or they end an attempt
of a demo Work Item by hand.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from campaign_runner.cli import _build_runner
from campaign_runner.factory import build_runner, protocol_models
from campaign_runner.jobs import FakeJobBackend
from campaign_runner.models import Protocol
from campaign_runner.state import CampaignStore
from router_runner import agentd
from router_runner.campaign_adapter import CompositeAdapter
from router_runner.engine import ControlEngine
from router_runner.models import AssignmentState, WorkItemState
from router_runner.store import ControlStore
from router_runner.testing.scratch_project import make_scratch_project, write_campaign_protocol

SERVER = "http://127.0.0.1:1"  # nothing listens there; no service is started


@dataclass
class Campaign:
    project: Path
    run_dir: Path


def _protocol(project: str) -> dict:
    """A protocol with one worker stage, so that the factory makes a worker."""

    return {
        "schema": 1,
        "id": "factory-pilot",
        "project": project,
        "worker": {
            "model": "deepseek/deepseek-flash",
            "agent": "campaign-worker",
            "max_steps": 30,
            "timeout_seconds": 900,
        },
        "reviewer": {"enabled": False},
        "budget": {
            "max_tokens": 1000,
            "max_wall_hours": 1,
            "max_core_hours": 1,
            "max_attempts_per_stage": 1,
            "max_parallel_jobs": 1,
            "max_followups": 0,
        },
        "stages": [
            {"id": "confirm", "type": "human"},
            {
                "id": "work",
                "type": "opencode",
                "prompt": "prompts/work.md",
                "outputs": ["work/out.md"],
                "gate": ["/bin/true"],
            },
        ],
    }


def test_protocol_models_lists_every_model_the_campaign_calls():
    data = _protocol("demo")
    data["worker"]["hard_stage_model"] = "deepseek/deepseek-v4-pro"
    data["reviewer"] = {
        "enabled": True,
        "model": "mistral/mistral-large-4-0",
        "alternate_model": "openai/gpt-4o",
    }
    data["stages"][1]["model"] = "kimi-for-coding/k3"
    models = protocol_models(Protocol.from_dict(data))
    assert models[0] == "deepseek/deepseek-flash"
    assert "deepseek/deepseek-v4-pro" in models
    assert "mistral/mistral-large-4-0" in models
    assert "openai/gpt-4o" in models
    assert "kimi-for-coding/k3" in models


def _campaign(tmp_path: Path, name: str) -> Campaign:
    project = make_scratch_project(tmp_path, name)
    protocol = write_campaign_protocol(project, "factory", _protocol(name))
    (protocol.parent / "prompts").mkdir()
    (protocol.parent / "prompts" / "work.md").write_text("Do the stage.", encoding="utf-8")
    brief = protocol.parent / "brief.md"
    brief.write_text("# Brief\n\nOne stage.\n", encoding="utf-8")
    run_dir = project / "runs" / "2026-11-27_factory"
    CampaignStore(run_dir).initialize(protocol, brief)
    return Campaign(project, run_dir)


def _options(tmp_path: Path) -> dict:
    """How a task pack builds a runner: a given server, so no service starts."""

    return dict(
        job_backend="fake",
        opencode_bin="/bin/true",
        server=SERVER,
        db=str(tmp_path / "opencode.db"),
        start_service=False,
    )


def _executor(runner, model: str, timeout: int):
    return runner.config.worker_factory(model, timeout)


def test_factory_builds_the_same_runner_for_the_cli_and_the_adapter(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    first = _campaign(tmp_path, "alpha")
    second = _campaign(tmp_path, "beta")
    via_cli = _build_runner(
        argparse.Namespace(
            command="run",
            run_dir=str(first.run_dir),
            project_dir=str(first.project),
            opencode_bin="/bin/true",
            server=SERVER,
            db=str(tmp_path / "opencode.db"),
            job_backend="fake",
            distill_on_complete=False,
        )
    )
    via_pack = build_runner(CampaignStore(second.run_dir), second.project, **_options(tmp_path))

    assert type(via_cli.config.jobs.backend) is FakeJobBackend
    assert type(via_pack.runner.config.jobs.backend) is FakeJobBackend
    assert via_cli.protocol.worker == via_pack.runner.protocol.worker
    assert via_pack.runner.project_dir == second.project.resolve()
    left = _executor(via_cli, "model-x", 77)
    right = _executor(via_pack.runner, "model-x", 77)
    for field in ("agent", "binary", "model", "server_url", "db_path", "timeout_seconds", "max_steps"):
        assert getattr(left, field) == getattr(right, field), field
    assert (left.agent, left.model, left.timeout_seconds, left.max_steps) == (
        "campaign-worker",
        "model-x",
        77,
        30,
    )
    # The environment is the same, apart from the project each campaign runs in.
    assert left.environment.keys() == right.environment.keys()
    for key in left.environment.keys() - {"MAGNOLIA_PROJECT_DIR", "MAGNOLIA_ROOT"}:
        assert left.environment[key] == right.environment[key]


def test_factory_pins_the_worker_environment_to_its_own_project(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    first = _campaign(tmp_path, "alpha")
    second = _campaign(tmp_path, "beta")
    # The process that starts the campaign may point at another project.
    monkeypatch.setenv("MAGNOLIA_PROJECT_DIR", str(second.project))
    monkeypatch.setenv("MAGNOLIA_ROOT", str(second.project.parents[1]))

    given = build_runner(CampaignStore(first.run_dir), first.project, **_options(tmp_path))
    derived = build_runner(CampaignStore(first.run_dir), **_options(tmp_path))
    for built in (given, derived):
        assert built.runner.project_dir == first.project.resolve()
        assert built.environment["MAGNOLIA_PROJECT_DIR"] == str(first.project.resolve())
        assert built.environment["MAGNOLIA_ROOT"] == str(first.project.resolve().parents[1])
        for value in built.environment.values():
            assert str(second.project) not in value, value
        executor = _executor(built.runner, "model-x", 5)
        assert executor.environment["MAGNOLIA_PROJECT_DIR"] == str(first.project.resolve())


def _engine(tmp_path: Path) -> ControlEngine:
    return agentd.ControlEngine(
        ControlStore(str(tmp_path / "agentd.db")),
        agentd.default_policy(),
        CompositeAdapter(out_root=tmp_path / "runs"),
    )


def _approved(engine: ControlEngine) -> dict:
    asked = agentd.ingest_letter(engine, agentd.DEMO_PACK_LETTER)
    work_item = engine.approve(asked["work_item_id"], asked["nonce"], agentd.operator())
    return engine.store.get("work_items", "work_item_id", work_item["work_item_id"])


def _running_attempt(engine: ControlEngine, work_item_id: str) -> str:
    """The campaign is running: an assignment is open and its effect has no receipt."""

    engine.store.update(
        "work_items", "work_item_id", work_item_id, {"state": WorkItemState.RUNNING}
    )
    engine.store.insert(
        "assignments",
        {
            "assignment_id": "asg_running",
            "work_item_id": work_item_id,
            "executor_kind": "composite-adapter",
            "attempt": 1,
            "state": AssignmentState.RUNNING,
            "owner_pid": 1,
            "created_at": "2026-11-27T00:00:00+00:00",
            "ended_at": None,
        },
    )
    engine.store.insert(
        "effects",
        {
            "effect_id": "eff_running",
            "work_item_id": work_item_id,
            "kind": "campaign_run",
            "idempotency_key": f"run:{work_item_id}:1",
            "payload": "{}",
            "state": "stored",
            "receipt": None,
            "created_at": "2026-11-27T00:00:00+00:00",
        },
    )
    engine.store.conn.commit()
    return "asg_running"


def _result(work_item: dict) -> dict:
    return {
        "run_id": "run_factory",
        "protocol": work_item["protocol"],
        "protocol_hash": "0" * 64,
        "outcome": "completed",
        "gate_report": {"gates_passed": ["startup_approval"]},
        "receipt": {
            "work_item_id": work_item["work_item_id"],
            "mandate_id": work_item["mandate_id"],
            "run_id": "run_factory",
            "scope": work_item["scope"],
            "result": "ok",
        },
        "candidate_file": None,
    }


def _other_state(engine: ControlEngine, work_item_id: str) -> dict:
    """A hash of every row that the end of an attempt must not touch."""

    def digest(rows) -> str:
        body = "\n".join(sorted(json.dumps(dict(row), sort_keys=True) for row in rows))
        return hashlib.sha256(body.encode()).hexdigest()

    state = {
        table: digest(engine.store.all(table))
        for table in ("mandates", "triggers", "approvals", "findings", "decisions")
    }
    state["other_work_items"] = digest(
        row
        for row in engine.store.all("work_items")
        if row["work_item_id"] != work_item_id
    )
    return state


def test_finalize_after_stop_changes_no_other_state(tmp_path):
    engine = _engine(tmp_path)
    work_item = _approved(engine)
    work_item_id = work_item["work_item_id"]
    assignment_id = _running_attempt(engine, work_item_id)

    engine.stop(work_item_id, "the human")
    assert engine.store.get("work_items", "work_item_id", work_item_id)["state"] == "stopped"
    before = _other_state(engine, work_item_id)

    outcome = engine._finalize(work_item_id, 1, assignment_id, _result(work_item))

    assert _other_state(engine, work_item_id) == before
    assert outcome["stopped"] is True and outcome["already_completed"] is False
    final = engine.store.get("work_items", "work_item_id", work_item_id)
    assert (final["state"], final["outcome"], final["mandate_id"]) == (
        "stopped",
        "stopped",
        work_item["mandate_id"],
    )
    effect = engine.store.get("effects", "idempotency_key", f"run:{work_item_id}:1")
    assert effect["state"] == "done"
    assert json.loads(effect["receipt"])["run_id"] == "run_factory"
    assert engine.store.get("assignments", "assignment_id", assignment_id)["state"] == "ended"
    kinds = sorted(row["kind"] for row in engine.store.all("evidence_links"))
    assert kinds == ["gate_report", "run_record"]
    assert engine.findings(work_item_id, final_only=True) == []


def test_finalize_without_a_stop_completes_as_before(tmp_path):
    engine = _engine(tmp_path)
    work_item = _approved(engine)
    work_item_id = work_item["work_item_id"]
    assignment_id = _running_attempt(engine, work_item_id)

    outcome = engine._finalize(work_item_id, 1, assignment_id, _result(work_item))

    assert "stopped" not in outcome
    final = engine.store.get("work_items", "work_item_id", work_item_id)
    assert (final["state"], final["outcome"]) == ("completed", "completed")
    assert engine.store.get("assignments", "assignment_id", assignment_id)["state"] == "ended"
