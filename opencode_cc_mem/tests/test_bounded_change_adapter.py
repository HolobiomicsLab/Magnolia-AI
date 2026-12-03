"""M3-13 to M3-31 and M3-42, M3-43, M3-47: the bounded-change task pack.

Every test uses the real control engine, the real SQLite control store, the
real campaign store, the real task pack and the real gate process. Only the
LLM worker is a double: it writes the two files a real worker writes.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from campaign_runner.state import CampaignError
from campaign_runner.workers import WorkerResult, empty_usage
from router_runner.admission import AdmissionPolicy
from router_runner.always_on import SCHEMA
from router_runner.bounded_change import PACK_PATH, latest_thread_reply, render
from router_runner.change_request import ChangeRequest
from router_runner.change_tools import PATCH, PLAN
from router_runner.engine import ControlEngine
from router_runner.models import RouterError, TriggerSpec, WorkSpec, new_id
from router_runner.store import ControlStore, dumps
from router_runner.taskpack_registry import default_registry
from router_runner.taskpacks import (
    REVIEW,
    BoundedChangeTaskPack,
    approval_note,
    campaign_directories,
    parse_scope,
)
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree

X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
X_FIXED = b"def status():\n    return 'right'\n"
PASS = [sys.executable, "-c", "pass"]
KEY = "sk-test-secret-1234567890abcdef"
FIX = (
    b"diff --git a/analysis/x.py b/analysis/x.py\n"
    b"index 1111111..2222222 100644\n"
    b"--- a/analysis/x.py\n+++ b/analysis/x.py\n@@ -1,2 +1,2 @@\n"
    b" def status():\n-    return 'wrong'\n+    return 'right'\n"
)
PROBE = '''import sys
from pathlib import Path

assert Path("analysis/x.py").read_bytes() == b"def status():\\n    return 'right'\\n"
Path("marker.txt").write_text("written by verify")
print("probe ran in", Path.cwd().name)
sys.exit(0)
'''
SLOW = "import time\ntime.sleep(30)\n"


# ----------------------------------------------------------------------------
# the worker double
# ----------------------------------------------------------------------------


class Worker:
    """A worker double: it writes the two files a real worker writes.

    It is its own factory. The pack gets ``Worker(...)`` as ``worker_factory``.
    """

    def __init__(self, patch=FIX, *, report="I changed the return value.\n", usage=None,
                 after=None, logs=None, errors=None):
        self.patch = patch
        self.report = report
        self.usage = usage
        self.after = after
        self.logs = logs or {}
        self.errors = errors or []
        self.calls = 0
        self.prompt = ""

    def __call__(self, model, timeout):
        return self

    def run(self, prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        self.calls += 1
        self.prompt = prompt
        work = Path(cwd) / "work"
        work.mkdir(exist_ok=True)
        Path(attempt_dir).mkdir(parents=True, exist_ok=True)
        for name, body in self.logs.items():
            (Path(attempt_dir) / name).write_text(body, encoding="utf-8")
        (work / "change.patch").write_bytes(self.patch)
        (work / "report.md").write_text(self.report, encoding="utf-8")
        if self.after is not None:
            self.after(Path(cwd))
        return self._result()

    def _result(self, **changes) -> WorkerResult:
        fields = dict(
            returncode=0, timed_out=False, duration_seconds=0.01, session_id="ses_double",
            final_text="done", all_text="done", tool_calls=2,
            usage=dict(empty_usage(), **(self.usage or {})), attempts=1,
            stdout_paths=[], stderr_paths=[],
        )
        fields["usage"] = {key: float(value) for key, value in fields["usage"].items()}
        fields.update(changes)
        return WorkerResult(**fields)


class StoppedWorker(Worker):
    """A worker that a human stops while it runs.

    While it runs, ``stop_and_halt`` does what ``front change stop`` does: the
    human stop of the Work Item, then the halt of the campaign. Then the worker
    ends the way a worker process ends when the supervisor stops it.
    """

    def __init__(self, stop_and_halt):
        super().__init__()
        self.stop_and_halt = stop_and_halt

    def run(self, prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        self.calls += 1
        self.stop_and_halt(Path(cwd))
        reason = control.should_stop() if control else None
        assert reason, "the supervisor did not see the halt"
        return self._result(returncode=-15, final_text="", all_text="", stopped_reason=reason)


class Boom(BaseException):
    """A crash of the executor process. Nothing in the supervisor catches it."""


def crashing(model, timeout):
    raise Boom("the executor died")


# ----------------------------------------------------------------------------
# helpers: a real engine with the real task pack
# ----------------------------------------------------------------------------


class Adapter:
    """What the registry does for a real run, with the worker double in place."""

    def __init__(self, out_root, pack):
        self.out_root = out_root
        self.pack = pack

    def run(self, work_item, mandate, attempt=1):
        return self.pack.run(work_item, mandate, self.out_root, attempt=attempt)

    def reconcile(self, work_item, mandate, attempt):
        return self.pack.reconcile(work_item, mandate, attempt, self.out_root)


def _rig(tmp_path, monkeypatch, worker=None, files=None, pack_class=BoundedChangeTaskPack):
    """A scratch lane, a real control store and engine, the real task pack.

    ``worker`` defaults to a worker double. A test that forgets the double
    would start the real worker and a real OpenCode service (this happened on
    2026-11-27). The binary is pointed at a path that does not exist, so an
    accidental real run fails at once instead.
    """

    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    monkeypatch.delenv("MAGNOLIA_CHANGE_PACK", raising=False)
    monkeypatch.delenv("MAGNOLIA_CHANGE_WORKER_FACTORY", raising=False)
    monkeypatch.delenv("MAGNOLIA_OPENCODE_SERVER", raising=False)
    worker = Worker() if worker is None else worker
    sources = {X: X_BASE, "analysis/other.py": "other = 1\n", "docs/readme.md": "read me\n"}
    sources.update(files or {})
    project = make_scratch_project(
        tmp_path, "pilot", sources, agent_json={"enabled": True, "always_on": {"enabled": True}}
    )
    manifest = default_registry()["bounded-change-v0.1"].manifest
    engine = ControlEngine(
        ControlStore(tmp_path / "agentd.db"),
        AdmissionPolicy(allowed_senders=frozenset({"tester"}), allowed_projects=frozenset({"pilot"})),
        Adapter(project / "runs", pack_class(manifest, worker_factory=worker)),
    )
    return engine, project


def _request(**changes) -> dict:
    value = {
        "title": "fix status",
        "request": "make status return right",
        "targets": [X],
        "read_only": ["docs/readme.md"],
        "verify": list(PASS),
        "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
    }
    value.update(changes)
    return value


def _submit(engine, project, request=None, *, event="change-1", thread_key=None) -> dict:
    """What ``front change submit`` does (plan A.7): render under a minted id,
    then ingest the letter."""

    request = ChangeRequest.from_dict(request or _request(), project.resolve())
    work_item_id = new_id("wi")
    context = latest_thread_reply(project, thread_key) if thread_key else None
    rendered = render(request, project, work_item_id, thread_context=context)
    payload = {"request": request.to_dict()}
    if thread_key:
        payload["thread_key"] = thread_key
    budget = f"{request.max_tokens} tokens, {request.max_wall_minutes} minutes, {request.max_cost_usd} USD"
    trigger, _created = engine.ingest(
        TriggerSpec(
            source_id="front:tester",
            source_event_id=event,
            actor="tester",
            project_hint="pilot",
            payload=payload,
        )
    )
    asked = engine.request_work(
        trigger["trigger_id"],
        WorkSpec(
            project="pilot", protocol="bounded-change-v0.1", scope=rendered.scope, budget=budget
        ),
        work_item_id=work_item_id,
    )
    return {
        "work_item": work_item_id,
        "nonce": asked["nonce"],
        "content_hash": asked["content_hash"],
        "rendered": rendered,
        "request": request,
    }


def _approve(engine, asked) -> dict:
    return engine.approve(asked["work_item"], asked["nonce"], "tester")


def _campaigns(project, asked) -> list[Path]:
    return campaign_directories(project.resolve(), asked["work_item"])


def _run_dir(project, asked) -> Path:
    directories = _campaigns(project, asked)
    assert len(directories) == 1, directories
    return directories[0]


def _campaign_state(project, asked) -> str:
    return json.loads((_run_dir(project, asked) / "control" / "campaign.json").read_text())["state"]


def _work_item(engine, asked) -> dict:
    return engine.store.get("work_items", "work_item_id", asked["work_item"])


def _mandate(engine, asked) -> dict:
    return engine.store.get("mandates", "mandate_id", _work_item(engine, asked)["mandate_id"])


def _as_the_engine_passes_it(engine, asked) -> dict:
    """The Work Item row with its trigger, the way ``execute()`` hands it to a pack."""

    work_item = _work_item(engine, asked)
    trigger = engine.store.get("triggers", "trigger_id", work_item["trigger_id"])
    return {**work_item, "trigger": trigger}


def _effect(engine, asked) -> dict:
    return engine.store.get("effects", "idempotency_key", f"run:{asked['work_item']}:1")


def _events(project, asked) -> list[dict]:
    text = (_run_dir(project, asked) / "control" / "events.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _tree(project) -> dict:
    """Every project file a change job must leave alone."""

    return snapshot_tree(project, exclude=["runs/", "campaigns/", ".magnolia/"])


def _copies(run_dir: Path) -> list[str]:
    return sorted(path.name for path in run_dir.glob(".check-*"))


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _reply(project, thread_key, text, second=0) -> str:
    """A reply of a talk thread, in the real always-on control store of the lane."""

    connection = sqlite3.connect(project / ".magnolia" / "always-on.db")
    try:
        connection.executescript(SCHEMA)
        run_id = "aor_" + secrets.token_hex(6)
        path = project / "inbox" / "always-on-runs" / f"{run_id}_reply.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        connection.execute(
            "INSERT INTO ao_runs (run_id, lane, work_item_id, thread_key, session_key, status,"
            " letter_path, reply_path, created_at, started_at, ended_at, error)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id, project.name, "wi_talk_" + run_id[4:], thread_key, "s", "completed",
                str(path.with_name(run_id + ".task.md")), str(path),
                f"2026-11-27T10:00:{second:02d}+00:00", None, None, None,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return run_id


def _dead_pid() -> int:
    process = subprocess.Popen(["true"])
    process.wait()
    return process.pid


def _failed(engine, project, asked, outcome) -> dict:
    """The job ended as a failure that a human must review."""

    assert outcome["result"]["outcome"] == "failed"
    assert _campaign_state(project, asked) == "halted"
    assert _work_item(engine, asked)["state"] == "failed"
    return outcome["result"]["receipt"]


# ----------------------------------------------------------------------------
# the good path (M3-15, M3-16, M3-23, M3-24, M3-25)
# ----------------------------------------------------------------------------


def test_completed_job_passes_the_gate_and_completes_the_work_item(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)
    _approve(engine, asked)
    before = _tree(project)

    outcome = engine.execute(asked["work_item"])

    result = outcome["result"]
    assert (result["outcome"], result["protocol"], result["protocol_hash"]) == (
        "completed",
        "bounded-change-v0.1",
        _sha(PACK_PATH.read_bytes()),
    )
    assert outcome["reconciled"] is False
    assert _work_item(engine, asked)["state"] == "completed"
    run_dir = _run_dir(project, asked)
    assert run_dir.name.endswith("_bounded-change_" + asked["work_item"])
    assert run_dir.parent == project / "runs"
    assert (run_dir / PLAN).is_file()
    assert (run_dir / "work" / "report.md").is_file()
    assert result["candidate_file"] == str(run_dir / PATCH)
    kinds = sorted(row["kind"] for row in engine.store.all("evidence_links"))
    assert kinds == ["gate_report", "ranked_candidates", "run_record"]
    # The engine stores the candidate path in the ``hash`` column of the link.
    patch_link = engine.store.find_one("evidence_links", "kind = ?", ("ranked_candidates",))
    assert patch_link["hash"] == str(run_dir / PATCH)
    assert worker.calls == 1
    assert f"Brief: {run_dir / 'control' / 'brief.md'}" in worker.prompt
    assert f"Work directory: {run_dir / 'work'}" in worker.prompt
    assert _tree(project) == before


def test_campaign_start_approval_names_the_work_item_and_the_approval_hash(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, Worker())
    asked = _submit(engine, project)
    _approve(engine, asked)
    engine.execute(asked["work_item"])

    start = json.loads((_run_dir(project, asked) / "control" / "approvals" / "start.json").read_text())
    assert start["approver"] == "tester"
    assert start["reason"] == (
        f"work item {asked['work_item']}, "
        f"mandate {_work_item(engine, asked)['mandate_id']}, "
        f"approval {asked['content_hash']}"
    )
    assert start["protocol_sha256"] == asked["rendered"].protocol_sha256
    reasons = [event["reason"] for event in _events(project, asked)]
    confirm = [reason for reason in reasons if reason.endswith("required for stage confirm_request")]
    assert len(confirm) == 1
    assert reasons.count(f"approved by tester: covered by the Work Item approval: {start['reason']}") == 1


def test_project_tree_is_byte_identical_after_a_completed_job(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, Worker())
    asked = _submit(engine, project)
    _approve(engine, asked)
    before = _tree(project)

    assert engine.execute(asked["work_item"])["result"]["outcome"] == "completed"

    after = _tree(project)
    assert after == before
    assert after[X] == _sha(X_BASE)
    assert set(after) >= {"agent.json", "GOAL.md", "docs/readme.md", "analysis/other.py"}


def test_receipt_holds_the_hashes_and_the_usage(tmp_path, monkeypatch):
    usage = {"input_tokens": 1200.0, "output_tokens": 80.0, "reasoning_tokens": 40.0, "cost_usd": 0.004}
    engine, project = _rig(tmp_path, monkeypatch, Worker(usage=usage))
    asked = _submit(engine, project)
    _approve(engine, asked)

    outcome = engine.execute(asked["work_item"])

    receipt = outcome["result"]["receipt"]
    run_dir = _run_dir(project, asked)
    plan = json.loads((run_dir / PLAN).read_text(encoding="utf-8"))
    assert receipt["campaign_protocol_sha256"] == asked["rendered"].protocol_sha256
    assert receipt["patch"] == str(run_dir / PATCH)
    assert receipt["patch_sha256"] == _sha(FIX) == plan["patch_sha256"]
    assert receipt["targets"] == plan["targets"] == [
        {"path": X, "base_sha256": _sha(X_BASE), "new_sha256": _sha(X_FIXED), "bytes": len(X_FIXED)}
    ]
    assert receipt["apply_plan"] == str(run_dir / PLAN)
    assert receipt["approver"] == "tester"
    assert receipt["worker_session_id"] == "ses_double"
    assert receipt["usage"] == {
        "input_tokens": 1200.0, "output_tokens": 80.0, "reasoning_tokens": 40.0, "cost_usd": 0.004
    }
    assert receipt["mandate_id"] == _mandate(engine, asked)["mandate_id"]
    stored = json.loads(_effect(engine, asked)["receipt"])
    assert stored == receipt


def test_execute_twice_runs_one_campaign_and_one_worker(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)
    _approve(engine, asked)
    engine.execute(asked["work_item"])

    again = engine.execute(asked["work_item"])

    assert again == {
        "already_completed": True,
        "receipt": _effect(engine, asked)["receipt"],
    }
    assert len(_campaigns(project, asked)) == 1
    assert worker.calls == 1
    assert len(engine.store.all("assignments", "work_item_id = ?", (asked["work_item"],))) == 1


# ----------------------------------------------------------------------------
# the approval covers the exact campaign (M3-13, M3-14, M3-19, thread)
# ----------------------------------------------------------------------------


def test_execute_refuses_when_the_approved_hash_differs_from_the_rendered_protocol(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)
    _approve(engine, asked)
    trigger = engine.store.find_one("triggers", "trigger_id = ?", (_work_item(engine, asked)["trigger_id"],))
    payload = json.loads(trigger["payload"])
    payload["request"]["request"] = "another request text"
    engine.store.update("triggers", "trigger_id", trigger["trigger_id"], {"payload": dumps(payload)})
    engine.store.conn.commit()

    with pytest.raises(RouterError, match="bundle_sha256"):
        engine.execute(asked["work_item"])

    assert _campaigns(project, asked) == []
    assert engine.store.all("effects", "work_item_id = ?", (asked["work_item"],))[0]["receipt"] is None
    assert worker.calls == 0


def test_execute_without_mandate_creates_no_campaign(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)

    with pytest.raises(RouterError, match="no Mandate"):
        engine.execute(asked["work_item"])

    assert _campaigns(project, asked) == []
    assert engine.store.all("assignments") == []
    assert worker.calls == 0


def test_a_target_changed_after_the_request_stops_the_job_before_a_campaign(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)
    _approve(engine, asked)
    (project / X).write_bytes(X_BASE + b"# edited after the approval\n")

    with pytest.raises(RouterError, match="targets_sha256"):
        engine.execute(asked["work_item"])

    assert _campaigns(project, asked) == []
    assert worker.calls == 0


def test_gate_rejects_a_target_changed_after_render(tmp_path, monkeypatch):
    """A rogue worker edits the real target after the campaign was rendered."""

    engine, project = _rig(tmp_path, monkeypatch)
    edited = b"def status():\n    return 'edited by the worker'\n"
    worker = Worker(after=lambda run_dir: (project / X).write_bytes(edited))
    engine.adapter.pack.worker_factory = worker
    asked = _submit(engine, project)
    _approve(engine, asked)

    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))

    assert any(
        "target changed after the request was approved: analysis/x.py" in error
        for error in receipt["errors"]
    )
    assert (project / X).read_bytes() == edited  # the gate refused; it never repairs


def test_thread_reply_goes_into_the_brief_and_its_hash_into_the_scope(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, Worker())
    text = "The status check is wrong: the return value is never used.\n"
    _reply(project, "t1", text)

    asked = _submit(engine, project, thread_key="t1")
    _approve(engine, asked)
    engine.execute(asked["work_item"])

    scope = parse_scope(_work_item(engine, asked)["scope"])
    assert scope["thread_context_sha256"] == _sha(text.encode())
    brief = (_run_dir(project, asked) / "control" / "brief.md").read_text(encoding="utf-8")
    assert "## Context from the discussion\n\n" + text in brief
    assert _work_item(engine, asked)["state"] == "completed"


def test_new_thread_reply_after_the_approval_stops_the_job(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    _reply(project, "t1", "The first reply.\n", second=0)
    asked = _submit(engine, project, thread_key="t1")
    _approve(engine, asked)
    _reply(project, "t1", "A newer reply.\n", second=1)

    with pytest.raises(RouterError, match="thread_context_sha256"):
        engine.execute(asked["work_item"])

    assert _campaigns(project, asked) == []
    assert worker.calls == 0


# ----------------------------------------------------------------------------
# the gate fails closed (M3-17 to M3-22, M3-43, M3-47)
# ----------------------------------------------------------------------------


def test_gate_rejects_a_patch_that_touches_a_file_outside_the_targets(tmp_path, monkeypatch):
    patch = FIX + (
        b"diff --git a/docs/readme.md b/docs/readme.md\n--- a/docs/readme.md\n"
        b"+++ b/docs/readme.md\n@@ -1 +1 @@\n-read me\n+read me now\n"
    )
    engine, project = _rig(tmp_path, monkeypatch, Worker(patch))
    asked = _submit(engine, project)
    _approve(engine, asked)
    before = _tree(project)

    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))

    assert "docs/readme.md" in " ".join(receipt["errors"])
    assert _tree(project) == before
    assert not (_run_dir(project, asked) / PLAN).exists()


def test_gate_rejects_a_patch_that_does_not_apply(tmp_path, monkeypatch):
    other = b"-    return 'other'"
    engine, project = _rig(tmp_path, monkeypatch, Worker(FIX.replace(b"-    return 'wrong'", other)))
    asked = _submit(engine, project)
    _approve(engine, asked)

    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))

    assert any("does not apply" in error for error in receipt["errors"])


@pytest.mark.parametrize("target", ["/etc/passwd", "../x.py", "analysis/../../x.py"])
def test_gate_rejects_absolute_and_climbing_patch_paths(tmp_path, monkeypatch, target):
    encoded = target.encode()
    engine, project = _rig(tmp_path, monkeypatch, Worker(FIX.replace(b"analysis/x.py", encoded)))
    asked = _submit(engine, project)
    _approve(engine, asked)
    before = _tree(project)

    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))

    assert target in " ".join(receipt["errors"])
    assert _tree(project) == before


def test_verify_command_runs_only_in_the_temporary_copy(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, files={"tools/probe.py": PROBE})
    asked = _submit(
        engine, project,
        _request(verify=[sys.executable, "tools/probe.py"], targets=[X, "tools/probe.py"]),
    )
    _approve(engine, asked)
    before = _tree(project)

    assert engine.execute(asked["work_item"])["result"]["outcome"] == "completed"

    run_dir = _run_dir(project, asked)
    log = (run_dir / "reports" / "verify.stdout.log").read_text(encoding="utf-8")
    assert "probe ran in .check-" in log
    assert not list(project.rglob("marker.txt"))
    assert _copies(run_dir) == []
    assert _tree(project) == before


def test_verify_command_timeout_fails_closed(tmp_path, monkeypatch):
    pack = json.loads(PACK_PATH.read_text(encoding="utf-8"))
    pack["verify_timeout_seconds"] = 2
    pack_copy = tmp_path / "pack-copy.json"
    pack_copy.write_text(json.dumps(pack), encoding="utf-8")
    engine, project = _rig(tmp_path, monkeypatch, files={"tools/slow.py": SLOW})
    monkeypatch.setenv("MAGNOLIA_CHANGE_PACK", str(pack_copy))
    asked = _submit(
        engine, project,
        _request(verify=[sys.executable, "tools/slow.py"], targets=[X, "tools/slow.py"]),
    )
    _approve(engine, asked)

    started = time.monotonic()
    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))
    elapsed = time.monotonic() - started

    assert elapsed < 10
    assert any("timed out after 2 seconds" in error for error in receipt["errors"])
    assert _copies(_run_dir(project, asked)) == []


def test_gate_failure_halts_the_campaign_and_fails_the_work_item(tmp_path, monkeypatch):
    patch = FIX + (
        b"diff --git a/analysis/other.py b/analysis/other.py\n--- a/analysis/other.py\n"
        b"+++ b/analysis/other.py\n@@ -1 +1 @@\n-other = 1\n+other = 2\n"
    )
    engine, project = _rig(tmp_path, monkeypatch, Worker(patch))
    asked = _submit(engine, project)
    _approve(engine, asked)

    outcome = engine.execute(asked["work_item"])
    receipt = _failed(engine, project, asked, outcome)

    stage = outcome["result"]["gate_report"]["stages"][0]
    assert (stage["id"], stage["status"], stage["gate_exit"]) == ("make_change", "failed", 3)
    assert any("analysis/other.py" in error and "not a target" in error for error in stage["errors"])
    assert receipt["errors"] == stage["errors"]
    assert receipt["reason"].startswith(REVIEW)
    assert outcome["result"]["candidate_file"] is None
    assert receipt["patch"] is None


def test_gate_rejects_a_patch_that_touches_a_definition_file(tmp_path, monkeypatch):
    patch = (
        b"diff --git a/agent.json b/agent.json\n--- a/agent.json\n+++ b/agent.json\n"
        b'@@ -1,3 +1,4 @@\n {\n+  "auto_execute": true,\n   "enabled": true,\n }\n'
    )
    engine, project = _rig(tmp_path, monkeypatch, Worker(patch))
    asked = _submit(engine, project)
    _approve(engine, asked)
    before_hash = _sha((project / "agent.json").read_bytes())

    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))

    assert "'agent.json'" in " ".join(receipt["errors"])
    assert _sha((project / "agent.json").read_bytes()) == before_hash


# ----------------------------------------------------------------------------
# stop, budget, secrets, tampering, retries (M3-27 to M3-31, M3-42)
# ----------------------------------------------------------------------------


def test_stop_before_execute_creates_no_campaign(tmp_path, monkeypatch):
    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)
    _approve(engine, asked)

    engine.stop(asked["work_item"], "the human")

    with pytest.raises(RouterError):
        engine.execute(asked["work_item"])
    assert _work_item(engine, asked)["state"] == "stopped"
    assert _campaigns(project, asked) == []
    assert engine.store.all("assignments") == []
    assert worker.calls == 0


def test_stop_during_the_worker_halts_the_campaign(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch)
    asked_holder = {}

    def stop_and_halt(run_dir):
        # What ``front change stop`` does: stop the Work Item, then halt the campaign.
        engine.stop(asked_holder["asked"]["work_item"], "the human")
        (run_dir / "HALT").write_text("operator halt\n", encoding="utf-8")

    engine.adapter.pack.worker_factory = StoppedWorker(stop_and_halt)
    asked = _submit(engine, project)
    asked_holder["asked"] = asked
    _approve(engine, asked)

    outcome = engine.execute(asked["work_item"])  # returns without an error

    run_dir = _run_dir(project, asked)
    assert (run_dir / "HALT").is_file()
    assert _campaign_state(project, asked) == "halted"
    assert outcome["stopped"] is True
    assert outcome["result"]["outcome"] == "failed"
    work_item = _work_item(engine, asked)
    assert (work_item["state"], work_item["outcome"]) == ("stopped", "stopped")
    assignment = engine.store.find_one("assignments", "work_item_id = ?", (asked["work_item"],))
    assert assignment["state"] == "ended"
    effect = _effect(engine, asked)
    assert effect["state"] == "done"
    assert json.loads(effect["receipt"])["campaign_state"] == "halted"


def test_token_budget_stop_halts_the_campaign(tmp_path, monkeypatch):
    engine, project = _rig(
        tmp_path, monkeypatch, Worker(usage={"input_tokens": 2000.0}), 
    )
    asked = _submit(engine, project, _request(budget={"max_tokens": 1000, "max_wall_minutes": 30, "max_cost_usd": 0.5}))
    _approve(engine, asked)

    receipt = _failed(engine, project, asked, engine.execute(asked["work_item"]))

    assert "token budget exceeded: 2000 >= 1000" in receipt["reason"]
    assert receipt["usage"]["input_tokens"] == 2000.0


def test_planted_secret_is_redacted_from_receipt_and_logs(tmp_path, monkeypatch):
    patch = (
        b"diff --git a/analysis/x.py b/analysis/x.py\n--- a/analysis/x.py\n"
        b"+++ b/analysis/x.py\n@@ -1,2 +1,3 @@\n def status():\n"
        b'+API_KEY = "' + KEY.encode() + b'"\n'
        b"-    return 'wrong'\n+    return 'right'\n"
    )
    worker = Worker(
        patch,
        report=f"I used the key {KEY}.\n",
        logs={"worker_1.jsonl": json.dumps({"text": f'API_KEY = "{KEY}"'}) + "\n"},
        errors=[{"message": f'the worker printed API_KEY="{KEY}"'}],
    )
    engine, project = _rig(tmp_path, monkeypatch, worker)
    asked = _submit(engine, project)
    _approve(engine, asked)

    outcome = engine.execute(asked["work_item"])

    receipt = _failed(engine, project, asked, outcome)
    assert any("holds a key or a password" in error for error in receipt["errors"])
    run_dir = _run_dir(project, asked)
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path
    assert KEY not in json.dumps(outcome)
    assert KEY not in _effect(engine, asked)["receipt"]


@pytest.mark.parametrize(
    "old, new, message",
    [
        # Not canonical any more: verify_protocol() refuses.
        (b'"max_steps":30', b'"max_steps": 30', "possible tampering"),
        # Still canonical, but another protocol: the recorded hash refuses.
        (b'"max_steps":30', b'"max_steps":31', "protocol hash does not match protocol copy"),
    ],
)
def test_tampered_control_protocol_stops_the_runner(tmp_path, monkeypatch, old, new, message):
    class Tampering(BoundedChangeTaskPack):
        def _build(self, store, project):
            path = store.control_dir / "protocol.json"
            body = path.read_bytes()
            assert body.count(old) == 1
            path.write_bytes(body.replace(old, new))
            return super()._build(store, project)

    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker, pack_class=Tampering)
    asked = _submit(engine, project)
    _approve(engine, asked)

    with pytest.raises(CampaignError, match=message):
        engine.execute(asked["work_item"])

    assert worker.calls == 0
    run_dir = _run_dir(project, asked)
    assert not (run_dir / "attempts" / "make_change").exists()


def test_crash_after_campaign_init_is_reconciled_without_a_second_campaign(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, crashing)
    asked = _submit(engine, project)
    _approve(engine, asked)

    with pytest.raises(Boom):
        engine.execute(asked["work_item"])
    assert len(_campaigns(project, asked)) == 1

    # The owner of the attempt is dead: the engine sees a crashed executor.
    assignment = engine.store.find_one("assignments", "work_item_id = ?", (asked["work_item"],))
    engine.store.update(
        "assignments", "assignment_id", assignment["assignment_id"], {"owner_pid": _dead_pid()}
    )
    engine.store.conn.commit()
    outcome = engine.execute(asked["work_item"])

    assert outcome["reconciled"] is True
    assert len(_campaigns(project, asked)) == 1
    assert _work_item(engine, asked)["state"] == "failed"
    assert outcome["result"]["receipt"]["reason"].startswith(REVIEW)
    assert "interrupted" in outcome["result"]["receipt"]["reason"]
    assert len(engine.store.all("assignments", "work_item_id = ?", (asked["work_item"],))) == 1


def test_crash_before_the_confirm_stage_never_runs_the_worker_on_reconcile(tmp_path, monkeypatch):
    """After a crash, reconcile gives the supervisor one pass. It never continues.

    The campaign was still queued at ``confirm_request``. With one pass it
    reaches the human stage and is halted for review. The worker is not run.
    """

    fired = []

    class CrashAtStart(BoundedChangeTaskPack):
        def _build(self, store, project):
            built = super()._build(store, project)
            if not fired:
                fired.append(True)

                def crash():
                    raise Boom("the executor died on its first pass")

                built.runner.run_once = crash
            return built

    worker = Worker()
    engine, project = _rig(tmp_path, monkeypatch, worker, pack_class=CrashAtStart)
    asked = _submit(engine, project)
    _approve(engine, asked)

    with pytest.raises(Boom):
        engine.execute(asked["work_item"])
    assert _campaign_state(project, asked) == "queued"
    assignment = engine.store.find_one("assignments", "work_item_id = ?", (asked["work_item"],))
    engine.store.update(
        "assignments", "assignment_id", assignment["assignment_id"], {"owner_pid": _dead_pid()}
    )
    engine.store.conn.commit()

    outcome = engine.execute(asked["work_item"])

    assert outcome["reconciled"] is True
    assert _campaign_state(project, asked) == "halted"
    assert _work_item(engine, asked)["state"] == "failed"
    assert worker.calls == 0
    assert len(_campaigns(project, asked)) == 1


def test_second_attempt_is_refused_and_no_second_campaign_starts(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch)
    asked = _submit(engine, project)
    _approve(engine, asked)
    engine.execute(asked["work_item"])
    work_item = _as_the_engine_passes_it(engine, asked)
    mandate = _mandate(engine, asked)

    with pytest.raises(RouterError, match="runs once"):
        engine.adapter.pack.run(work_item, mandate, project / "runs", attempt=2)
    with pytest.raises(RouterError, match="runs once"):
        engine.adapter.pack.reconcile(work_item, mandate, 2, project / "runs")

    assert len(_campaigns(project, asked)) == 1


def test_run_refuses_an_existing_campaign_directory(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch)
    asked = _submit(engine, project)
    _approve(engine, asked)
    engine.execute(asked["work_item"])
    work_item = _as_the_engine_passes_it(engine, asked)
    mandate = _mandate(engine, asked)

    with pytest.raises(RouterError, match="already exists"):
        engine.adapter.pack.run(work_item, mandate, project / "runs", attempt=1)

    assert len(_campaigns(project, asked)) == 1


def test_reconcile_without_a_campaign_directory_starts_nothing(tmp_path, monkeypatch):
    """A crash before the campaign directory existed leaves nothing to resume.

    The pack returns ``None``. The control engine then starts a second attempt,
    and the pack refuses it: a retry is a new request and a new approval.
    """

    engine, project = _rig(tmp_path, monkeypatch)
    asked = _submit(engine, project)
    _approve(engine, asked)
    work_item = _as_the_engine_passes_it(engine, asked)
    mandate = _mandate(engine, asked)
    assert engine.adapter.pack.reconcile(work_item, mandate, 1, project / "runs") is None

    # The crash left a running attempt whose owner is dead.
    engine.store.update("work_items", "work_item_id", asked["work_item"], {"state": "running"})
    engine.store.insert(
        "assignments",
        {
            "assignment_id": "asg_crash",
            "work_item_id": asked["work_item"],
            "executor_kind": "composite-adapter",
            "attempt": 1,
            "state": "running",
            "owner_pid": _dead_pid(),
            "created_at": "2026-11-27T00:00:00+00:00",
            "ended_at": None,
        },
    )
    engine.store.insert(
        "effects",
        {
            "effect_id": "eff_crash",
            "work_item_id": asked["work_item"],
            "kind": "campaign_run",
            "idempotency_key": f"run:{asked['work_item']}:1",
            "payload": "{}",
            "state": "stored",
            "receipt": None,
            "created_at": "2026-11-27T00:00:00+00:00",
        },
    )
    engine.store.conn.commit()

    with pytest.raises(RouterError, match="runs once"):
        engine.execute(asked["work_item"])

    assert _campaigns(project, asked) == []


def test_out_root_that_is_not_the_project_runs_folder_is_refused(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, Worker())
    asked = _submit(engine, project)
    _approve(engine, asked)
    work_item = _work_item(engine, asked)
    mandate = _mandate(engine, asked)
    pack = engine.adapter.pack

    for out_root in (None, tmp_path, project, project / "runs" / "deeper"):
        with pytest.raises(RouterError, match="out_root is not the runs folder|needs out_root"):
            pack.run(work_item, mandate, out_root)

    assert _campaigns(project, asked) == []


def test_approval_note_ties_the_campaign_to_the_work_item(tmp_path, monkeypatch):
    engine, project = _rig(tmp_path, monkeypatch, Worker())
    asked = _submit(engine, project)
    _approve(engine, asked)

    note = approval_note(_work_item(engine, asked), _mandate(engine, asked))

    assert note == (
        f"work item {asked['work_item']}, mandate {_mandate(engine, asked)['mandate_id']}, "
        f"approval {asked['content_hash']}"
    )
