"""M4-18 (live): make, apply, test the real tree, roll back.

Run with ``MAGNOLIA_LIVE=1``. The make stage uses the real worker on the
OpenCode Go plan. The apply and the rollback run the real ``change_tools``
commands. After the apply the project test passes on the real files. After the
rollback the tree is byte identical to the start.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from campaign_runner.service import stop_service
from router_runner import front
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree
from tests.live.helpers import require_live

require_live()

LANE = "live-apply"
PACKAGE = "analysis/__init__.py"
ORIGINAL = "analysis/bug.py"
TEST_FILE = "tests/test_bug.py"
BUG = 'def status():\n    return "wrong"\n'
TEST = "from analysis.bug import status\n\n\ndef test_status():\n    assert status() == \"right\"\n"
DEADLINE_SECONDS = 720.0
WORKER_DB = os.environ.get("OPENCODE_DB") or os.path.expanduser(
    "~/.local/share/opencode/opencode-v2.db"
)
EVIDENCE_ENV = "MAGNOLIA_LIVE_EVIDENCE"


def _request_text() -> str:
    return (
        f"The test {TEST_FILE} fails because {ORIGINAL} returns the wrong value. "
        "Fix the function in a patch. The test requires that status() returns "
        'exactly the string "right". Write work/change.patch and work/report.md. '
        "Do not edit any file outside the work directory."
    )


def _running(pid: int) -> bool:
    try:
        body = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return body.rsplit(")", 1)[-1].split()[0] != "Z"


def _wait(tmp_path: Path, asked: dict, pid: int) -> dict:
    started = time.monotonic()
    status: dict = {}
    while time.monotonic() - started < DEADLINE_SECONDS:
        status = front.change_status(LANE, asked["work_item"], root=tmp_path)
        if status["work_item"]["state"] in ("completed", "failed", "stopped"):
            break
        if not _running(pid):
            break
        time.sleep(1.0)
    deadline = time.monotonic() + 60
    while _running(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _running(pid), "the detached executor did not end"
    status = front.change_status(LANE, asked["work_item"], root=tmp_path)
    assert status["work_item"]["state"] == "completed", status
    return status


def _pytest(lane: Path) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            TEST_FILE,
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(lane),
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _save_evidence(status: dict, name: str) -> None:
    destination = os.environ.get(EVIDENCE_ENV)
    if not destination:
        return
    target = Path(destination) / time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{name}.json").write_text(
        json.dumps(status, indent=2, default=str) + "\n", encoding="utf-8"
    )


@pytest.mark.live
def test_full_chain_make_apply_rollback_on_a_scratch_project(tmp_path, monkeypatch):
    monkeypatch.delenv("MAGNOLIA_CHANGE_WORKER_FACTORY", raising=False)
    monkeypatch.delenv("MAGNOLIA_TESTING", raising=False)
    monkeypatch.setenv("OPENCODE_DB", WORKER_DB)
    lane = make_scratch_project(
        tmp_path,
        LANE,
        {PACKAGE: "", ORIGINAL: BUG, TEST_FILE: TEST},
        agent_json={"enabled": True, "model": "opencode-go/deepseek-v4.1-flash"},
    )
    request_file = tmp_path / "request.json"
    request_file.write_text(
        json.dumps(
            {
                "title": "fix the status function",
                "request": _request_text(),
                "targets": [PACKAGE, ORIGINAL, TEST_FILE],
                "read_only": [],
                "verify": [
                    sys.executable, "-m", "pytest", TEST_FILE, "-q", "-p", "no:cacheprovider"
                ],
                "budget": {"max_tokens": 200000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    tree_excludes = ["runs/", "campaigns/", ".magnolia/", "inbox/"]
    before_tree = snapshot_tree(lane, exclude=tree_excludes)
    before_original = hashlib.sha256((lane / ORIGINAL).read_bytes()).hexdigest()
    started = time.monotonic()
    asked: dict | None = None
    apply: dict | None = None
    rollback: dict | None = None
    try:
        asked = front.change_submit(LANE, request_file, root=tmp_path)
        front.change_approve(LANE, asked["work_item"], asked["nonce"], root=tmp_path)
        run = front.change_run(LANE, asked["work_item"], root=tmp_path)
        made = _wait(tmp_path, asked, run["pid"])
        assert made["campaign"]["state"] == "completed", made
        assert hashlib.sha256((lane / ORIGINAL).read_bytes()).hexdigest() == before_original

        apply = front.change_apply(LANE, asked["work_item"], root=tmp_path)
        front.change_approve(LANE, apply["work_item"], apply["nonce"], root=tmp_path)
        run = front.change_run(LANE, apply["work_item"], root=tmp_path)
        applied = _wait(tmp_path, apply, run["pid"])
        assert applied["receipt"]["status"] == "applied", applied
        assert _pytest(lane).returncode == 0
        assert hashlib.sha256((lane / ORIGINAL).read_bytes()).hexdigest() != before_original

        rollback = front.change_rollback(LANE, apply["work_item"], root=tmp_path)
        front.change_approve(LANE, rollback["work_item"], rollback["nonce"], root=tmp_path)
        run = front.change_run(LANE, rollback["work_item"], root=tmp_path)
        rolled = _wait(tmp_path, rollback, run["pid"])
        assert rolled["receipt"]["status"] == "rolled_back", rolled
        assert hashlib.sha256((lane / ORIGINAL).read_bytes()).hexdigest() == before_original
        assert snapshot_tree(lane, exclude=tree_excludes) == before_tree
        _save_evidence({"made": made, "applied": applied, "rolled_back": rolled}, "m4-18")
    finally:
        for item in (asked, apply, rollback):
            if item is None:
                continue
            try:
                front.change_stop(LANE, item["work_item"], root=tmp_path)
            except front.FrontError:
                pass
        stop_service(lane)
