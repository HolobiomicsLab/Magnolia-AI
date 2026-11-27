"""M4-1 to M4-11, M4-15, M4-17, M4-19: the apply, rollback and confirm tools.

Every test uses real files, the real ``check`` gate (which writes the plan), and
the real ``apply``/``rollback`` functions. The project is a scratch tree.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from router_runner.admission import AdmissionPolicy
from router_runner.apply_change import (
    APPLY_RUN_MARKER,
    ApplyRequest,
    apply_scope,
    load_apply_plan,
)
from router_runner.bounded_change import render, stage_inputs
from router_runner.change_request import ChangeRequest
from router_runner.change_tools import (
    BACKUP_DIR,
    EXIT_FAILED,
    APPLY_RECEIPT,
    ROLLBACK_RECEIPT,
    CheckError,
    apply,
    check,
    confirm,
    rollback,
)
from router_runner.engine import ControlEngine
from router_runner.models import RouterError, TriggerSpec, WorkSpec, new_id
from router_runner.store import ControlStore
from router_runner.taskpack_registry import default_registry
from router_runner.taskpacks import (
    APPLY_PROTOCOL,
    ApplyChangeTaskPack,
    BoundedChangeTaskPack,
    campaign_directories,
)
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree
from tests.change_worker import patch as patch_worker

X = "analysis/x.py"
Y = "analysis/y.py"
X_BASE = b"def status():\n    return 'wrong'\n"
X_FIXED = b"def status():\n    return 'right'\n"
Y_BASE = b"def other():\n    return 1\n"
Y_FIXED = b"def other():\n    return 2\n"
PASS = [sys.executable, "-c", "pass"]
FAIL = [sys.executable, "-c", "raise SystemExit(1)"]
MAKE_WI = "wi_c0ffee000001"
APPLY_WI = "wi_000000000002"
ROLLBACK_WI = "wi_000000000003"
SECOND_APPLY_WI = "wi_000000000004"
MAKE_RUN = "2026-11-27_bounded-change_wi_c0ffee000001"
APPLY_RUN = "2026-11-27_apply-change_wi_000000000002"
ROLLBACK_RUN = "2026-11-27_apply-change_wi_000000000003"
SECOND_APPLY_RUN = "2026-11-27_apply-change_wi_000000000004"
APPROVAL_HASH = "a" * 64


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _diff(path: str, old: bytes, new: bytes) -> bytes:
    lines = difflib.unified_diff(
        old.decode("utf-8").splitlines(keepends=True),
        new.decode("utf-8").splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    return "".join(lines).encode("utf-8")


def _patch() -> bytes:
    return _diff(X, X_BASE, X_FIXED) + _diff(Y, Y_BASE, Y_FIXED)


def _project(tmp_path) -> Path:
    return make_scratch_project(
        tmp_path,
        "pilot",
        {X: X_BASE, Y: Y_BASE, "docs/readme.md": "read me\n"},
    )


def _make(tmp_path) -> tuple[Path, Path, dict]:
    """A scratch project with a completed make campaign and its apply plan."""

    project = _project(tmp_path)
    request = ChangeRequest.from_dict(
        {
            "title": "fix two functions",
            "request": "make both functions return the right value",
            "targets": [X, Y],
            "read_only": ["docs/readme.md"],
            "verify": list(PASS),
            "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
        },
        project.resolve(),
    )
    rendered = render(request, project, MAKE_WI)
    run_dir = project / "runs" / MAKE_RUN
    (run_dir / "work").mkdir(parents=True)
    stage_inputs(rendered, run_dir)
    (run_dir / "work" / "change.patch").write_bytes(_patch())
    plan = check(run_dir, project)
    return project, run_dir, plan


def _apply_run(
    project: Path,
    run_name: str = APPLY_RUN,
    *,
    apply_wi: str = APPLY_WI,
    verify: list[str] | None = None,
) -> Path:
    run_dir = project / "runs" / run_name
    run_dir.mkdir(parents=True)
    (run_dir / "request.json").write_text(
        json.dumps(
            {
                "mode": "apply",
                "change_work_item": MAKE_WI,
                "verify": list(verify or PASS),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (run_dir / "apply-context.json").write_text(
        json.dumps(
            {
                "apply_work_item": apply_wi,
                "change_work_item": MAKE_WI,
                "approver": "tester",
                "approval_hash": APPROVAL_HASH,
                "mode": "apply",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return run_dir


def _rollback_run(project: Path, *, verify: list[str] | None = None) -> Path:
    run_dir = project / "runs" / ROLLBACK_RUN
    run_dir.mkdir(parents=True)
    (run_dir / "request.json").write_text(
        json.dumps(
            {
                "mode": "rollback",
                "change_work_item": MAKE_WI,
                "verify": list(verify or PASS),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (run_dir / "apply-context.json").write_text(
        json.dumps(
            {
                "apply_work_item": ROLLBACK_WI,
                "change_work_item": MAKE_WI,
                "approver": "tester",
                "approval_hash": APPROVAL_HASH,
                "mode": "rollback",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return run_dir


def test_apply_refuses_a_target_changed_after_the_patch(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    (project / X).write_bytes(b"def status():\n    return 'edited'\n")
    run_dir = _apply_run(project)
    with pytest.raises(CheckError) as error:
        apply(run_dir, project)
    assert error.value.code == EXIT_FAILED
    assert "target changed after the patch" in str(error.value)
    assert not (run_dir / BACKUP_DIR).exists()
    assert (project / X).read_bytes() == b"def status():\n    return 'edited'\n"


def test_apply_refuses_a_patch_with_another_hash_than_the_plan(tmp_path):
    project, make_run, _plan = _make(tmp_path)
    patch = make_run / "work" / "change.patch"
    patch.write_bytes(patch.read_bytes() + b"-- edited after the gate\n")
    run_dir = _apply_run(project)
    with pytest.raises(CheckError) as error:
        apply(run_dir, project)
    assert error.value.code == EXIT_FAILED
    assert not (run_dir / BACKUP_DIR).exists()
    assert (project / X).read_bytes() == X_BASE


def test_apply_refuses_a_symlink_target_inside_the_project(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    target = project / X
    target.unlink()
    target.symlink_to(project / "docs" / "readme.md")
    run_dir = _apply_run(project)
    with pytest.raises(CheckError) as error:
        apply(run_dir, project)
    assert error.value.code == EXIT_FAILED
    assert "not a real file" in str(error.value)
    assert not (run_dir / BACKUP_DIR).exists()
    assert target.is_symlink()
    assert (project / "docs" / "readme.md").read_text(encoding="utf-8") == "read me\n"


def test_apply_refuses_a_target_with_a_second_hard_link(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    os.link(project / X, project / "analysis" / "x-hardlink.py")
    run_dir = _apply_run(project)
    with pytest.raises(CheckError) as error:
        apply(run_dir, project)
    assert error.value.code == EXIT_FAILED
    assert not (run_dir / BACKUP_DIR).exists()
    assert (project / X).read_bytes() == X_BASE


def test_apply_changes_exactly_the_targets_and_keeps_backups(tmp_path):
    project, _make_run, plan = _make(tmp_path)
    before = snapshot_tree(project, exclude=("runs/", "campaigns/", ".magnolia/"))
    run_dir = _apply_run(project)
    receipt = apply(run_dir, project)
    assert receipt["status"] == "applied"
    for item in plan["targets"]:
        assert _sha((project / item["path"]).read_bytes()) == item["new_sha256"]
        assert _sha((run_dir / BACKUP_DIR / item["path"]).read_bytes()) == item["base_sha256"]
    after = snapshot_tree(project, exclude=("runs/", "campaigns/", ".magnolia/"))
    assert set(after) == set(before)
    for path in before:
        if path not in {X, Y}:
            assert after[path] == before[path], path
    assert (run_dir / APPLY_RECEIPT).is_file()


def test_apply_restores_every_file_when_one_write_fails(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    run_dir = _apply_run(project)

    def before_write(index: int, path: Path) -> None:
        if index == 1:
            path.unlink()
            path.mkdir()

    with pytest.raises(CheckError) as error:
        apply(run_dir, project, before_write=before_write)
    assert error.value.code == EXIT_FAILED
    assert (project / X).read_bytes() == X_BASE
    assert (project / Y).read_bytes() == Y_BASE
    receipt = json.loads((run_dir / APPLY_RECEIPT).read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"


def test_apply_runs_verify_and_restores_when_verify_fails(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    run_dir = _apply_run(project, verify=FAIL)
    with pytest.raises(CheckError) as error:
        apply(run_dir, project)
    assert error.value.code == EXIT_FAILED
    assert (project / X).read_bytes() == X_BASE
    assert (project / Y).read_bytes() == Y_BASE
    receipt = json.loads((run_dir / APPLY_RECEIPT).read_text(encoding="utf-8"))
    assert receipt["status"] == "failed"
    assert receipt["verify"]["exit"] == 1


def test_apply_receipt_holds_before_and_after_hashes(tmp_path):
    project, _make_run, plan = _make(tmp_path)
    run_dir = _apply_run(project)
    receipt = apply(run_dir, project)
    assert receipt["of_work_item"] == MAKE_WI
    assert receipt["apply_work_item"] == APPLY_WI
    assert receipt["approver"] == "tester"
    assert receipt["approval_hash"] == APPROVAL_HASH
    for item, planned in zip(receipt["targets"], plan["targets"]):
        assert item["path"] == planned["path"]
        assert item["before_sha256"] == planned["base_sha256"]
        assert item["after_sha256"] == planned["new_sha256"]
        assert item["backup"] == f"{BACKUP_DIR}/{planned['path']}"


def test_rollback_restores_byte_identical_files(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    apply_run = _apply_run(project)
    apply(apply_run, project)
    rollback_run = _rollback_run(project)
    receipt = rollback(rollback_run, project)
    assert receipt["status"] == "rolled_back"
    assert (project / X).read_bytes() == X_BASE
    assert (project / Y).read_bytes() == Y_BASE
    assert json.loads((rollback_run / ROLLBACK_RECEIPT).read_text(encoding="utf-8"))["status"] == "rolled_back"


def test_rollback_refuses_when_a_target_changed_after_apply(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    apply(_apply_run(project), project)
    (project / X).write_bytes(b"def status():\n    return 'later'\n")
    rollback_run = _rollback_run(project)
    with pytest.raises(CheckError) as error:
        rollback(rollback_run, project)
    assert error.value.code == EXIT_FAILED
    assert (project / X).read_bytes() == b"def status():\n    return 'later'\n"


def test_rollback_of_a_failed_apply_is_refused(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    apply_run = _apply_run(project, verify=FAIL)
    with pytest.raises(CheckError):
        apply(apply_run, project)
    rollback_run = _rollback_run(project)
    with pytest.raises(CheckError) as error:
        rollback(rollback_run, project)
    assert error.value.code == EXIT_FAILED
    assert not (rollback_run / ROLLBACK_RECEIPT).exists()


def test_apply_twice_changes_the_files_once(tmp_path):
    project, make_run, plan = _make(tmp_path)
    first = _apply_run(project)
    apply(first, project)
    second = _apply_run(project, SECOND_APPLY_RUN, apply_wi=SECOND_APPLY_WI)
    with pytest.raises(CheckError) as error:
        apply(second, project)
    assert error.value.code == EXIT_FAILED
    for item in plan["targets"]:
        assert _sha((project / item["path"]).read_bytes()) == item["new_sha256"]
    assert not (second / BACKUP_DIR).exists()


def test_no_secret_in_apply_or_rollback_receipts(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    secret = "sk-test-secret-1234567890abcdef"
    verify = [sys.executable, "-c", f"print({secret!r})"]
    apply_run = _apply_run(project, verify=verify)
    apply(apply_run, project)
    rollback_run = _rollback_run(project, verify=verify)
    rollback(rollback_run, project)
    for path in (apply_run / APPLY_RECEIPT, rollback_run / ROLLBACK_RECEIPT):
        assert secret not in path.read_text(encoding="utf-8"), path


def test_apply_refuses_a_plan_edited_by_hand(tmp_path):
    project, make_run, _plan = _make(tmp_path)
    plan_path = make_run / "reports" / "apply-plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    body = (project / "agent.json").read_bytes()
    plan["targets"].append(
        {
            "path": "agent.json",
            "base_sha256": _sha(body),
            "new_sha256": _sha(body),
            "bytes": len(body),
        }
    )
    plan_path.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    before = (project / "agent.json").read_bytes()
    run_dir = _apply_run(project)
    with pytest.raises(CheckError) as error:
        apply(run_dir, project)
    assert error.value.code == EXIT_FAILED
    assert "does not hold the approved targets" in str(error.value)
    assert not (run_dir / BACKUP_DIR).exists()
    assert (project / "agent.json").read_bytes() == before


def test_confirm_passes_only_after_an_apply(tmp_path):
    project, _make_run, _plan = _make(tmp_path)
    run_dir = _apply_run(project)
    with pytest.raises(CheckError):
        confirm(run_dir, project)
    apply(run_dir, project)
    assert confirm(run_dir, project)["status"] == "applied"
    (project / X).write_bytes(X_BASE)
    with pytest.raises(CheckError):
        confirm(run_dir, project)


# ----------------------------------------------------------------------------
# M4-12 to M4-14 and M4-16: the apply task pack and the store of one project
# ----------------------------------------------------------------------------


class _Router:
    """What the control engine calls, routed by the protocol of the Work Item."""

    def __init__(self, out_root: Path, packs: dict[str, object]) -> None:
        self.out_root = out_root
        self.packs = packs

    def run(self, work_item, mandate, attempt=1):
        pack = self.packs[work_item["protocol"]]
        return pack.run(work_item, mandate, self.out_root, attempt=attempt)

    def reconcile(self, work_item, mandate, attempt):
        pack = self.packs[work_item["protocol"]]
        return pack.reconcile(work_item, mandate, attempt, self.out_root)

    def validate(self, work_item):
        pack = self.packs.get(work_item.get("protocol"))
        if pack is not None and hasattr(pack, "validate"):
            pack.validate(work_item)


def _engine(project: Path) -> ControlEngine:
    registry = default_registry()
    change = BoundedChangeTaskPack(
        registry["bounded-change-v0.1"].manifest, worker_factory=patch_worker
    )
    apply_pack = ApplyChangeTaskPack(registry["apply-change-v0.1"].manifest)
    router = _Router(
        project / "runs", {"bounded-change-v0.1": change, APPLY_PROTOCOL: apply_pack}
    )
    store = ControlStore(project / ".magnolia" / "agentd.db")
    policy = AdmissionPolicy(
        allowed_senders=frozenset({"tester"}), allowed_projects=frozenset({"pilot"})
    )
    return ControlEngine(store, policy, router)


def _make_job(engine: ControlEngine, project: Path) -> str:
    """Run one make campaign to completion with the worker double."""

    request = ChangeRequest.from_dict(
        {
            "title": "fix status",
            "request": "make status return right",
            "targets": [X],
            "read_only": ["docs/readme.md"],
            "verify": list(PASS),
            "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
        },
        project.resolve(),
    )
    work_item_id = new_id("wi")
    rendered = render(request, project, work_item_id)
    trigger, _created = engine.ingest(
        TriggerSpec(
            source_id="front:tester",
            source_event_id="change-1",
            actor="tester",
            project_hint="pilot",
            payload={"request": request.to_dict()},
        )
    )
    asked = engine.request_work(
        trigger["trigger_id"],
        WorkSpec(
            project="pilot",
            protocol="bounded-change-v0.1",
            scope=rendered.scope,
            budget="100000 tokens, 30 minutes, 0.5 USD",
        ),
        work_item_id=work_item_id,
    )
    engine.approve(work_item_id, asked["nonce"], "tester")
    engine.execute(work_item_id)
    return work_item_id


def _submit_apply(engine: ControlEngine, project: Path, change_wi: str, verify=None):
    make_dir = campaign_directories(project.resolve(), change_wi)[0]
    plan = load_apply_plan(make_dir)
    request = ApplyRequest(
        mode="apply", change_work_item=change_wi, verify=tuple(verify or PASS)
    )
    scope = apply_scope(change_wi, plan, request.verify)
    work_item_id = new_id("wi")
    trigger, _created = engine.ingest(
        TriggerSpec(
            source_id="front:tester",
            source_event_id=f"apply-{work_item_id}",
            actor="tester",
            project_hint="pilot",
            payload={"request": request.to_dict()},
        )
    )
    asked = engine.request_work(
        trigger["trigger_id"],
        WorkSpec(
            project="pilot", protocol=APPLY_PROTOCOL, scope=scope, budget="0 tokens, 1 minutes, 0 USD"
        ),
        work_item_id=work_item_id,
    )
    return (
        {
            "work_item": work_item_id,
            "nonce": asked["nonce"],
            "content_hash": asked["content_hash"],
        },
        request,
        scope,
    )


def test_apply_pack_refuses_a_change_from_another_project(tmp_path):
    project = _project(tmp_path)
    engine = _engine(project)
    change_wi = _make_job(engine, project)
    engine.store.update("work_items", "work_item_id", change_wi, {"project": "other"})
    asked, _request, _scope = _submit_apply(engine, project, change_wi)
    engine.approve(asked["work_item"], asked["nonce"], "tester")
    with pytest.raises(RouterError) as error:
        engine.execute(asked["work_item"])
    assert "belongs to project" in str(error.value)
    assert not campaign_directories(project.resolve(), asked["work_item"], APPLY_RUN_MARKER)


def test_apply_pack_refuses_an_incomplete_change(tmp_path):
    project = _project(tmp_path)
    engine = _engine(project)
    change_wi = _make_job(engine, project)
    engine.store.update("work_items", "work_item_id", change_wi, {"state": "failed"})
    asked, _request, _scope = _submit_apply(engine, project, change_wi)
    engine.approve(asked["work_item"], asked["nonce"], "tester")
    with pytest.raises(RouterError) as error:
        engine.execute(asked["work_item"])
    assert "not completed" in str(error.value)
    assert not campaign_directories(project.resolve(), asked["work_item"], APPLY_RUN_MARKER)


def test_apply_campaign_waits_for_its_own_start_approval(tmp_path):
    project = _project(tmp_path)
    engine = _engine(project)
    change_wi = _make_job(engine, project)
    asked, _request, _scope = _submit_apply(engine, project, change_wi)
    with pytest.raises(RouterError) as error:
        engine.execute(asked["work_item"])
    assert "no Mandate" in str(error.value)
    assert not campaign_directories(project.resolve(), asked["work_item"], APPLY_RUN_MARKER)


def test_apply_pack_applies_a_completed_change(tmp_path):
    project = _project(tmp_path)
    engine = _engine(project)
    change_wi = _make_job(engine, project)
    asked, _request, _scope = _submit_apply(engine, project, change_wi)
    engine.approve(asked["work_item"], asked["nonce"], "tester")
    engine.execute(asked["work_item"])
    work_item = engine.store.get("work_items", "work_item_id", asked["work_item"])
    assert work_item["state"] == "completed"
    assert work_item["outcome"] == "completed"
    assert (project / X).read_bytes() == X_FIXED
    apply_dir = campaign_directories(project.resolve(), asked["work_item"], APPLY_RUN_MARKER)[0]
    assert (apply_dir / APPLY_RECEIPT).is_file()
    receipt = json.loads((apply_dir / APPLY_RECEIPT).read_text(encoding="utf-8"))
    assert receipt["status"] == "applied"
    assert receipt["of_work_item"] == change_wi


def test_distill_writes_only_into_the_store_of_the_project(tmp_path, monkeypatch):
    from campaign_runner.distill import drain_queue
    from compchem_memory import opencode_ingest

    def store(name: str) -> tuple[Path, Path]:
        project = tmp_path / name
        run = project / "runs" / "campaign"
        (run / "control").mkdir(parents=True)
        (project / ".magnolia").mkdir(parents=True)
        (run / "control" / "distill-queue.jsonl").write_text(
            json.dumps({"session_ids": [f"ses_{name}"]}) + "\n", encoding="utf-8"
        )
        return project, run

    first_project, first_run = store("first")
    second_project, _second_run = store("second")

    def fake_distill(store_dir, session_id, *, commit, exporter, distiller):
        staging = Path(store_dir) / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        (staging / f"{session_id}.md").write_text("candidate\n", encoding="utf-8")
        return {"status": "committed", "saved": [session_id]}

    monkeypatch.setattr(opencode_ingest, "distill_session_transcript", fake_distill)
    drain_queue(first_run, first_project, tmp_path / "db.sqlite", exporter=lambda session_id: {})
    assert list((first_project / ".magnolia" / "staging").glob("*.md"))
    assert not (second_project / ".magnolia" / "staging").exists()
