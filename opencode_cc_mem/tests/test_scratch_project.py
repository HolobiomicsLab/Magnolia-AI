"""M0: the scratch tree matches the layout the campaign supervisor accepts."""

from __future__ import annotations

import argparse

from campaign_runner.cli import _build_runner, _validate_new_campaign
from campaign_runner.state import CampaignStore
from router_runner.testing.scratch_project import (
    make_scratch_project,
    make_scratch_repo,
    snapshot_tree,
    write_campaign_protocol,
)


def minimal_protocol(project: str) -> dict:
    """A valid protocol with a human stage and a script stage, no opencode."""

    return {
        "schema": 1,
        "id": "m0-pilot",
        "project": project,
        "worker": {"model": "deepseek/deepseek-flash", "agent": "campaign-worker"},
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
            {"id": "touch", "type": "script", "command": ["/bin/true"], "gate": ["/bin/true"]},
        ],
    }


def test_scratch_layout_is_accepted_by_the_supervisor(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    make_scratch_repo(tmp_path)
    project = make_scratch_project(tmp_path, "pilot")
    protocol_path = write_campaign_protocol(project, "m0", minimal_protocol("pilot"))
    run_dir = project / "runs" / "2026-11-27_m0"

    _validate_new_campaign(str(protocol_path), str(run_dir))

    brief = project / "brief.md"
    brief.write_text("# brief\n\nDo the fixed protocol.\n", encoding="utf-8")
    store = CampaignStore(run_dir)
    store.initialize(protocol_path, brief)

    args = argparse.Namespace(
        command="status",
        run_dir=str(run_dir),
        project_dir=str(project),
        opencode_bin=None,
        server="http://127.0.0.1:1",
        db=str(tmp_path / "opencode.db"),
        job_backend="fake",
        distill_on_complete=False,
    )
    runner = _build_runner(args)

    assert runner.project_dir == project.resolve()
    assert runner.protocol.id == "m0-pilot"


def test_scratch_repo_writes_only_inside_the_given_root(tmp_path):
    root = tmp_path / "root"
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    (sibling / "keep.txt").write_text("keep\n", encoding="utf-8")
    before = snapshot_tree(sibling)

    make_scratch_repo(root)
    project = make_scratch_project(
        root, "pilot", {"docs/note.md": "hello\n", "runs/x/out.txt": "x\n"}
    )

    assert project.is_dir()
    assert (project / "docs" / "note.md").read_text(encoding="utf-8") == "hello\n"
    assert snapshot_tree(sibling) == before
