"""M5-12 (live): one real Slurm job through the campaign.

This test is skipped unless both ``MAGNOLIA_LIVE=1`` and
``MAGNOLIA_LIVE_SLURM=1`` are set. A human must be present: the SSH
ControlMaster must be open (2FA), and the job is agreed before it is submitted.

The worker is a double; the Slurm job is real. The job runs ``hostname`` and
``date`` and writes ``work/slurm.txt``. The supervisor submits it through
``CompchemJobBackend``, waits for it, and records the run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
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
if os.environ.get("MAGNOLIA_LIVE_SLURM") != "1":
    pytest.skip("live Slurm test; set MAGNOLIA_LIVE_SLURM=1", allow_module_level=True)

LANE = "live-slurm"
X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
PASS = [sys.executable, "-c", "pass"]
WI = "wi_c0ffee000001"
TERMINAL = {"pass", "completed", "succeeded", "success", "done"}


def _run_yaml(project: Path) -> Path | None:
    records = [
        path
        for path in sorted((project / ".magnolia" / "runs").glob("*.yaml"))
        if path.name != "INDEX.yaml"
    ]
    return records[-1] if records else None


def _job_id(text: str) -> str | None:
    match = re.search(r"job_id:\s*['\"]?([0-9]+)", text)
    return match.group(1) if match else None


def _sacct(job_id: str) -> str:
    result = subprocess.run(
        [
            "ssh",
            "azzurra",
            f"sacct -j {job_id} -X -P -n --format=JobID,State,ExitCode,Elapsed",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return (result.stdout + result.stderr).strip()


def test_one_real_slurm_job_completes_through_the_campaign(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    monkeypatch.delenv("MAGNOLIA_CHANGE_WORKER_FACTORY", raising=False)
    project = make_scratch_project(
        tmp_path, LANE, {X: X_BASE, "docs/readme.md": "read me\n"}
    )
    request = ChangeRequest.from_dict(
        {
            "title": "fix status and run a Slurm job",
            "request": "make status return right",
            "targets": [X],
            "read_only": ["docs/readme.md"],
            "verify": list(PASS),
            "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
            "job": "slurm-echo",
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
    slurm_file = run_dir / "work" / "slurm.txt"
    assert slurm_file.is_file(), sorted(run_dir.rglob("*"))
    assert "done" in slurm_file.read_text(encoding="utf-8")
    record = _run_yaml(project)
    assert record is not None, "no run record under .magnolia/runs"
    text = record.read_text(encoding="utf-8")
    assert any(f"status: {value}" in text for value in TERMINAL), text[:1200]
    job_id = _job_id(text)
    assert job_id is not None, text[:1200]
    sacct = _sacct(job_id)
    assert "COMPLETED" in sacct, sacct

    destination = os.environ.get("MAGNOLIA_LIVE_EVIDENCE")
    if destination:
        target = Path(destination) / time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(record, target / "run.yaml")
        shutil.copyfile(slurm_file, target / "slurm.txt")
        (target / "sacct.txt").write_text(sacct + "\n", encoding="utf-8")
        summary = {
            "elapsed_seconds": round(elapsed, 1),
            "work_item": result["receipt"]["work_item_id"],
            "campaign": result["run_id"],
            "job_id": job_id,
            "status": "completed",
            "slurm_file": str(slurm_file),
        }
        (target / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
