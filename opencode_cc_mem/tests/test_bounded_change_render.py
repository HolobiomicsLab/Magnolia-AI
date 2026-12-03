"""M3-7 to M3-12: the renderer is deterministic and its binding is complete."""

from __future__ import annotations

import hashlib
import json
import sys

from campaign_runner.cli import _validate_new_campaign
from campaign_runner.factory import build_runner
from campaign_runner.models import load_protocol
from campaign_runner.state import CampaignStore
from router_runner.bounded_change import render
from router_runner.change_request import ChangeRequest
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree

WI = "wi_ba6bc12cd2fb"


def _project(tmp_path):
    return make_scratch_project(
        tmp_path,
        "pilot",
        {"analysis/x.py": "print(1)\n", "analysis/y.py": "print(2)\n", "docs/readme.md": "hi\n"},
    )


def _request(project, **changes) -> ChangeRequest:
    value = {
        "title": "fix x",
        "request": "change the print in analysis/x.py",
        "targets": ["analysis/x.py"],
        "read_only": ["docs/readme.md"],
        "verify": [sys.executable, "-m", "pytest", "-q"],
        "budget": {"max_tokens": 1000, "max_wall_minutes": 5, "max_cost_usd": 0.1},
    }
    value.update(changes)
    return ChangeRequest.from_dict(value, project.resolve())


def _bytes(rendered) -> dict[str, bytes]:
    return {
        "protocol.json": rendered.protocol_path.read_bytes(),
        "brief.md": rendered.brief_path.read_bytes(),
        "prompts/worker.md": rendered.prompt_path.read_bytes(),
        "request.json": rendered.request_path.read_bytes(),
        "targets.json": rendered.targets_path.read_bytes(),
    }


def test_same_request_renders_byte_identical_files_and_the_same_hash(tmp_path):
    project = _project(tmp_path)
    request = _request(project)
    first = render(request, project, WI)
    second = render(request, project, WI)
    assert _bytes(first) == _bytes(second)
    assert (first.protocol_sha256, first.targets_sha256, first.bundle_sha256) == (
        second.protocol_sha256,
        second.targets_sha256,
        second.bundle_sha256,
    )


def test_any_request_change_changes_the_bundle_hash(tmp_path):
    project = _project(tmp_path)
    base = render(_request(project), project, WI)

    title = render(_request(project, title="fix y"), project, WI)
    assert title.protocol_sha256 == base.protocol_sha256
    assert title.bundle_sha256 != base.bundle_sha256

    targets = render(_request(project, targets=["analysis/x.py", "analysis/y.py"]), project, WI)
    assert targets.targets_sha256 != base.targets_sha256
    assert targets.bundle_sha256 != base.bundle_sha256

    check = render(_request(project, verify=["/bin/true"]), project, WI)
    assert check.bundle_sha256 != base.bundle_sha256


def test_rendered_protocol_passes_load_protocol_and_validate_new_campaign(tmp_path):
    project = _project(tmp_path)
    rendered = render(_request(project), project, WI)
    protocol = load_protocol(rendered.protocol_path)
    assert protocol.project == "pilot"
    _validate_new_campaign(str(rendered.protocol_path), str(project / "runs" / "2026-11-27_m3"))


def test_request_text_never_enters_a_gate_argv(tmp_path):
    project = _project(tmp_path)
    rendered = render(_request(project), project, WI)
    protocol = load_protocol(rendered.protocol_path)
    gate = list(protocol.stages[1].gate)
    assert gate == [sys.executable, "-m", "router_runner.change_tools", "check"]
    assert "change the print" not in " ".join(gate)


def test_render_records_the_base_hash_and_byte_count_of_every_target(tmp_path):
    project = _project(tmp_path)
    rendered = render(_request(project), project, WI)
    targets = json.loads(rendered.targets_path.read_text(encoding="utf-8"))["targets"]
    assert targets == [
        {
            "path": "analysis/x.py",
            "sha256": hashlib.sha256((project / "analysis/x.py").read_bytes()).hexdigest(),
            "bytes": len((project / "analysis/x.py").read_bytes()),
        }
    ]
    assert rendered.targets_sha256 == hashlib.sha256(rendered.targets_path.read_bytes()).hexdigest()
    assert f"targets_sha256={rendered.targets_sha256}" in rendered.scope
    assert f"bundle_sha256={rendered.bundle_sha256}" in rendered.scope
    assert f"campaign_protocol_sha256={rendered.protocol_sha256}" in rendered.scope


def test_render_writes_only_under_the_campaigns_directory(tmp_path):
    project = _project(tmp_path)
    before = snapshot_tree(project, exclude=["campaigns/"])
    render(_request(project), project, WI)
    after = snapshot_tree(project, exclude=["campaigns/"])
    assert after == before


def test_rendered_budget_does_not_stop_the_campaign_before_its_first_stage(tmp_path, monkeypatch):
    """The supervisor halts a campaign whose usage reaches a cap.

    Usage starts at zero, so a cap of zero (``max_core_hours: 0`` as first
    rendered) halted every change campaign before its first stage. Observed
    on 2026-11-27 in the first end-to-end run.
    """

    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    project = _project(tmp_path)
    rendered = render(_request(project), project, WI)
    protocol = load_protocol(rendered.protocol_path)
    assert protocol.budget.max_core_hours > 0
    assert protocol.budget.max_wall_hours > 0
    assert protocol.budget.max_tokens >= 1

    run_dir = project / "runs" / "2026-11-27_budget"
    store = CampaignStore(run_dir)
    store.initialize(rendered.protocol_path, rendered.brief_path)
    built = build_runner(
        store, project, job_backend="fake", server="http://127.0.0.1:1", start_service=False
    )
    assert built.environment["MAGNOLIA_PROJECT_DIR"] == str(project.resolve())
    assert built.runner._budget_exceeded(store.load()) == ""
