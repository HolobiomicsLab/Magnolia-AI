"""M5-11 (live): one real local job through the campaign.

The worker is a double; the job is real. The ``CompchemJobBackend`` submits a
local job through ``submit_job(scheduler="local")``, the supervisor waits for
it, and the run record lands under ``<project>/.magnolia/runs/``.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from router_runner.bounded_change import render
from router_runner.change_request import ChangeRequest
from router_runner.taskpack_registry import default_registry
from router_runner.taskpacks import BoundedChangeTaskPack
from router_runner.testing.scratch_project import make_scratch_project
from tests.change_worker import patch as patch_worker
from tests.live.helpers import require_live

require_live()

LANE = "live-job"
X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
PASS = [sys.executable, "-c", "pass"]
WI = "wi_c0ffee000001"
TERMINAL = {"pass", "completed", "succeeded", "success", "done"}


def test_one_real_local_job_completes_through_the_campaign(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    monkeypatch.delenv("MAGNOLIA_CHANGE_WORKER_FACTORY", raising=False)
    project = make_scratch_project(
        tmp_path, LANE, {X: X_BASE, "docs/readme.md": "read me\n"}
    )
    request = ChangeRequest.from_dict(
        {
            "title": "fix status and run a local job",
            "request": "make status return right",
            "targets": [X],
            "read_only": ["docs/readme.md"],
            "verify": list(PASS),
            "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
            "job": "local-echo",
        },
        project.resolve(),
    )
    rendered = render(request, project, WI)
    work_item = {
        "work_item_id": WI,
        "project": LANE,
        "protocol": "bounded-change-v0.1",
        "scope": rendered.scope,
        "budget": "100000 tokens, 30 minutes, 0.5 USD",
        "trigger": {"payload": json.dumps({"request": request.to_dict()})},
    }
    mandate = {"mandate_id": "mdt_live", "issuer": "tester", "scope": rendered.scope}
    pack = BoundedChangeTaskPack(
        default_registry()["bounded-change-v0.1"].manifest,
        worker_factory=patch_worker,
    )
    started = time.monotonic()
    result = pack.run(work_item, mandate, out_root=project / "runs")
    elapsed = time.monotonic() - started
    run_dir = project / "runs" / result["run_id"]
    assert result["outcome"] == "completed", result
    job_file = run_dir / "work" / "job.txt"
    assert job_file.is_file(), sorted(run_dir.rglob("*"))
    assert job_file.read_text(encoding="utf-8").strip() == "done"
    records = sorted((project / ".magnolia" / "runs").glob("*.yaml"))
    assert records, "no run record under .magnolia/runs"
    text = records[-1].read_text(encoding="utf-8")
    assert any(f"status: {value}" in text for value in TERMINAL), (records[-1], text[:1200])

    destination = os.environ.get("MAGNOLIA_LIVE_EVIDENCE")
    if destination:
        target = Path(destination) / time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(records[-1], target / "run.yaml")
        shutil.copyfile(job_file, target / "job.txt")
        summary = {
            "elapsed_seconds": round(elapsed, 1),
            "work_item": result["receipt"]["work_item_id"],
            "campaign": result["run_id"],
            "status": "completed",
            "job_file": str(job_file),
        }
        (target / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
