"""M3-34 to M3-41 and M3-48 to M3-52: the ``front change`` commands.

The lanes are scratch projects. The control stores, the engine, the task pack,
the gate and the detached executor are real. Only the LLM worker is a double,
``tests/change_worker.py``, which the executor loads from
``MAGNOLIA_CHANGE_WORKER_FACTORY``.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

from campaign_runner.models import load_protocol, protocol_sha256
from router_runner import agentd, front
from router_runner.bounded_change import latest_thread_reply
from router_runner.taskpacks import campaign_directories, parse_scope
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree
from tests import change_worker

LANE = "talk"
X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
PASS = [sys.executable, "-c", "pass"]
DOUBLE = "tests.change_worker:"
OPERATOR = agentd.operator()


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------


def _setup(tmp_path: Path) -> Path:
    """The front home and a talk lane that holds a target file."""

    make_scratch_project(tmp_path, "front", agent_json=False)
    return make_scratch_project(
        tmp_path,
        LANE,
        {X: X_BASE, "docs/readme.md": "read me\n"},
        agent_json={
            "enabled": True,
            "always_on": {"enabled": True, "delivery_dir": "inbox/always-on-outbox"},
        },
    )


def _safe(monkeypatch, double: str | None = None) -> None:
    """No test here may start the real worker or a real OpenCode service."""

    monkeypatch.setenv("MAGNOLIA_TESTING", "1")
    monkeypatch.setenv("MAGNOLIA_OPENCODE_V2_BIN", "/nonexistent/opencode-for-tests-only")
    # The front must not depend on this variable for its own policy.
    monkeypatch.setenv("MAGNOLIA_AGENTD_PROJECTS", "some-other-lane")
    monkeypatch.delenv("MAGNOLIA_OPENCODE_SERVER", raising=False)
    monkeypatch.delenv("MAGNOLIA_CHANGE_PACK", raising=False)
    if double is None:
        monkeypatch.delenv("MAGNOLIA_CHANGE_WORKER_FACTORY", raising=False)
    else:
        monkeypatch.setenv("MAGNOLIA_CHANGE_WORKER_FACTORY", DOUBLE + double)


def _request(tmp_path: Path, name="request.json", **changes) -> Path:
    value = {
        "title": "fix status",
        "request": "make status return right",
        "targets": [X],
        "read_only": ["docs/readme.md"],
        "verify": list(PASS),
        "budget": {"max_tokens": 100000, "max_wall_minutes": 30, "max_cost_usd": 0.5},
    }
    value.update(changes)
    path = tmp_path / name
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    return path


def _submit(tmp_path: Path, *, thread=None, event=None, **changes) -> dict:
    return front.change_submit(
        LANE, _request(tmp_path, **changes), thread=thread, source_event_id=event, root=tmp_path
    )


def _approve(tmp_path: Path, asked: dict) -> dict:
    return front.change_approve(LANE, asked["work_item"], asked["nonce"], root=tmp_path)


def _run(tmp_path: Path, asked: dict) -> dict:
    """Start the real detached executor, with a worker double in place."""

    named = os.environ.get("MAGNOLIA_CHANGE_WORKER_FACTORY", "")
    assert named.startswith(DOUBLE), "change run needs a worker double; call _safe(monkeypatch, name)"
    return front.change_run(LANE, asked["work_item"], root=tmp_path)


def _status(tmp_path: Path, asked: dict) -> dict:
    return front.change_status(LANE, asked["work_item"], root=tmp_path)


def _campaigns(tmp_path: Path, asked: dict) -> list[Path]:
    lane = tmp_path / "opencode_cc_mem" / "projects" / LANE
    return campaign_directories(lane.resolve(), asked["work_item"])


def _rows(tmp_path: Path, table: str) -> list[dict]:
    database = front.agentd_database(tmp_path, LANE)
    if not database.exists():
        return []
    engine, _project = front.open_agentd(tmp_path, LANE)
    try:
        return engine.store.all(table)
    finally:
        engine.store.close()


def _talk(tmp_path: Path, text: str, thread: str) -> None:
    """One question and one reply in a talk thread, through the real runtime."""

    sent = front.send(LANE, text, thread=thread, wait=0, root=tmp_path)
    if sent["approval"]:
        front.approve(LANE, sent["work_item"], sent["approval"]["nonce"], root=tmp_path)
    runtime, _project = front.open_runtime(tmp_path, LANE)
    try:
        run = runtime.pump()
        assert run, "expected a run of the lane"
        letter = Path(run["letter_path"])
        letter.write_text(
            letter.read_text(encoding="utf-8").replace("status: open", "status: done", 1),
            encoding="utf-8",
        )
        Path(run["reply_path"]).write_text(f"Answer: {text}\n", encoding="utf-8")
        runtime.run_once()
    finally:
        runtime.close()


def _event_rows(tmp_path: Path, source_event_id: str) -> list[dict]:
    runtime, _project = front.open_runtime(tmp_path, LANE)
    try:
        return runtime.store.all(
            "ao_events", "source_id = ? AND source_event_id = ?", (front.REPORT_SOURCE, source_event_id)
        )
    finally:
        runtime.close()


def _alive(pid: int) -> bool:
    """Is the process alive? A process that ended and was not reaped is not."""

    try:
        body = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return body.rsplit(")", 1)[-1].split()[0] != "Z"


def _wait_until(condition, seconds: float = 30.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _worker_started(tmp_path: Path, asked: dict) -> bool:
    directories = _campaigns(tmp_path, asked)
    return bool(directories) and (directories[0] / "STARTED").is_file()


def _end(tmp_path: Path, asked: dict, pid: int, *, stop: bool = False) -> None:
    """Wait for the detached executor to end.

    ``stop`` ends a job that waits on purpose. A job that does not end by
    itself is stopped too, so that no test leaves a process behind.
    """

    if not stop and not _wait_until(lambda: not _alive(pid), seconds=5):
        stop = True
    if stop and _alive(pid):
        try:
            front.change_stop(LANE, asked["work_item"], root=tmp_path)
        except front.FrontError:
            pass  # already stopped by the test
    _wait_until(lambda: not _alive(pid), seconds=15)
    assert not _alive(pid), "the detached executor did not end"


def _finished(tmp_path: Path, asked: dict, pid: int) -> dict:
    _end(tmp_path, asked, pid)
    return _status(tmp_path, asked)


# ----------------------------------------------------------------------------
# submit (M3-34 to M3-36)
# ----------------------------------------------------------------------------


def test_change_submit_prints_nonce_scope_and_protocol_hash_and_creates_one_candidate(
    tmp_path, monkeypatch, capsys
):
    _safe(monkeypatch)
    lane = _setup(tmp_path)
    monkeypatch.setattr(front, "ROOT", tmp_path / "opencode_cc_mem")
    request = _request(tmp_path)

    code = front.main(["change", "submit", "--lane", LANE, "--request", str(request)])

    assert code == 0
    result = json.loads(capsys.readouterr().out)  # one JSON object on stdout
    assert set(result) == {
        "work_item", "state", "nonce", "content_hash", "campaign_protocol_sha256",
        "targets_sha256", "bundle_sha256", "campaign_dir", "brief", "thread", "scope", "summary",
    }
    assert result["state"] == "candidate"
    assert len(result["nonce"]) == 32
    assert len(result["content_hash"]) == 64
    assert result["thread"] is None
    bundle = lane / "campaigns" / result["work_item"]
    assert result["campaign_dir"] == str(bundle)
    assert result["brief"] == str(bundle / "brief.md") and (bundle / "brief.md").is_file()
    # "The hash equals the hash of the rendered file."
    assert result["campaign_protocol_sha256"] == protocol_sha256(
        load_protocol(bundle / "protocol.json")
    )
    assert result["targets_sha256"] == hashlib.sha256((bundle / "targets.json").read_bytes()).hexdigest()
    assert result["summary"] == {
        "targets": [X],
        "verify": PASS,
        "budget": "100000 tokens, 30 minutes, 0.5 USD",
        "thread_context_sha256": "none",
    }
    assert result["scope"].startswith("bounded-change; bundle_sha256=")
    assert result["scope"].endswith("; thread_context_sha256=none")
    rows = _rows(tmp_path, "work_items")
    assert [(row["state"], row["scope"], row["work_item_id"]) for row in rows] == [
        ("candidate", result["scope"], result["work_item"])
    ]
    approval = _rows(tmp_path, "approvals")[0]
    assert (approval["nonce"], approval["state"]) == (result["nonce"], "pending")


def test_change_submit_twice_with_the_same_source_event_id_creates_one_work_item(tmp_path, monkeypatch):
    _safe(monkeypatch)
    lane = _setup(tmp_path)
    request = _request(tmp_path)

    first = front.change_submit(LANE, request, source_event_id="change-1", root=tmp_path)
    second = front.change_submit(LANE, request, source_event_id="change-1", root=tmp_path)

    assert second["work_item"] == first["work_item"]
    assert second["nonce"] == first["nonce"]
    assert len(_rows(tmp_path, "work_items")) == 1
    assert [path.name for path in (lane / "campaigns").iterdir()] == [first["work_item"]]

    other = _request(tmp_path, "other.json", request="a different request text")
    with pytest.raises(front.FrontError) as error:
        front.change_submit(LANE, other, source_event_id="change-1", root=tmp_path)
    assert error.value.code == 2
    assert len(_rows(tmp_path, "work_items")) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"extra": 1},
        {"targets": ["agent.json"]},
        {"targets": ["missing.py"]},
        {"targets": [X, X]},
        {"budget": {"max_tokens": 200001}},
        {"verify": "pytest -q"},
    ],
)
def test_change_submit_with_an_invalid_request_creates_no_letter_and_no_work_item(
    tmp_path, monkeypatch, changes
):
    _safe(monkeypatch)
    lane = _setup(tmp_path)
    request = _request(tmp_path, **changes)
    before = snapshot_tree(lane)

    with pytest.raises(front.FrontError) as error:
        front.change_submit(LANE, request, root=tmp_path)

    assert error.value.code == 2
    assert snapshot_tree(lane) == before  # no file was written, not even a database
    assert _rows(tmp_path, "work_items") == []
    assert _rows(tmp_path, "triggers") == []
    assert not (lane / "campaigns").exists()
    assert not (lane / "inbox").exists() or not list((lane / "inbox").rglob("*.json"))


def test_change_submit_leaves_the_lane_untouched_outside_the_bundle(tmp_path, monkeypatch):
    _safe(monkeypatch)
    lane = _setup(tmp_path)
    before = snapshot_tree(lane, exclude=["campaigns/", ".magnolia/"])

    asked = _submit(tmp_path)

    assert snapshot_tree(lane, exclude=["campaigns/", ".magnolia/"]) == before
    assert (Path(asked["campaign_dir"]) / "request.json").is_file()
    assert not list((lane / "inbox").rglob("*.json"))  # no talk event, no letter file


def test_change_submit_to_an_unknown_lane_exits_3(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    with pytest.raises(front.FrontError) as error:
        front.change_submit("nope", _request(tmp_path), root=tmp_path)
    assert error.value.code == 3


# ----------------------------------------------------------------------------
# approve (TTY guard, wrong nonce)
# ----------------------------------------------------------------------------


def test_change_approve_command_refuses_without_a_tty(tmp_path, monkeypatch, capsys):
    _safe(monkeypatch)
    _setup(tmp_path)
    monkeypatch.setattr(front, "ROOT", tmp_path / "opencode_cc_mem")
    asked = _submit(tmp_path)

    code = front.main(
        ["change", "approve", "--lane", LANE, "--work-item", asked["work_item"], "--nonce", asked["nonce"]]
    )

    assert code == 3
    assert "approval requires a terminal" in capsys.readouterr().out
    assert _rows(tmp_path, "work_items")[0]["state"] == "candidate"


def test_change_approve_with_wrong_nonce_leaves_the_candidate(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    asked = _submit(tmp_path)

    with pytest.raises(front.FrontError) as error:
        front.change_approve(LANE, asked["work_item"], "0" * 32, root=tmp_path)
    assert error.value.code == 3

    work_item = _rows(tmp_path, "work_items")[0]
    assert work_item["state"] == "candidate"
    assert _rows(tmp_path, "approvals")[0]["state"] == "pending"
    assert not _campaigns(tmp_path, asked)


def test_change_approve_then_status_sees_a_queued_work_item(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    asked = _submit(tmp_path)

    approved = _approve(tmp_path, asked)

    assert approved["state"] == "queued" and approved["mandate"].startswith("mdt_")
    assert _status(tmp_path, asked) == {
        "work_item": {
            "state": "queued",
            "outcome": None,
            "protocol": "bounded-change-v0.1",
            "scope": asked["scope"],
        },
        "campaign": None,
        "receipt": None,
        "report": None,
        "patch": None,
    }


def test_change_status_of_an_unknown_work_item_exits_3(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    with pytest.raises(front.FrontError) as error:
        front.change_status(LANE, "wi_000000000000", root=tmp_path)
    assert error.value.code == 3


# ----------------------------------------------------------------------------
# run and status (M3-37 to M3-39, M3-41)
# ----------------------------------------------------------------------------


def test_change_run_refuses_a_candidate_and_starts_no_process(tmp_path, monkeypatch):
    _safe(monkeypatch, "waiting")
    lane = _setup(tmp_path)
    asked = _submit(tmp_path)

    with pytest.raises(front.FrontError) as error:
        _run(tmp_path, asked)
    assert error.value.code == 3  # plan A.1: a refusal of state is exit 3

    assert not (lane / ".magnolia" / "front").exists()  # no log and no pid file
    assert _campaigns(tmp_path, asked) == []
    assert _rows(tmp_path, "assignments") == []


def test_change_run_returns_within_two_seconds(tmp_path, monkeypatch):
    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)

    started = time.monotonic()
    run = _run(tmp_path, asked)
    elapsed = time.monotonic() - started
    try:
        assert elapsed < 2
        assert run["started"] is True
        assert Path(run["log"]) == front.agentd_database(tmp_path, LANE).parent / "front" / f"{asked['work_item']}.log"
        assert Path(run["log"]).is_file()
        pid_file = Path(run["log"]).with_suffix(".pid")
        assert pid_file.read_text(encoding="utf-8").strip() == str(run["pid"])
        assert _wait_until(lambda: _worker_started(tmp_path, asked))
        assert _alive(run["pid"])
        # Detached: the executor leads its own session, not the one of the front.
        assert os.getsid(run["pid"]) == run["pid"]
        assert os.getsid(run["pid"]) != os.getsid(os.getpid())
    finally:
        _end(tmp_path, asked, run["pid"], stop=True)


def test_change_status_reports_the_campaign_state_and_then_the_receipt(tmp_path, monkeypatch):
    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    run_dir = None
    try:
        assert _wait_until(lambda: _worker_started(tmp_path, asked))
        run_dir = _campaigns(tmp_path, asked)[0]
        during = _status(tmp_path, asked)
        assert during["work_item"]["state"] == "running"
        assert during["campaign"] == {
            "dir": str(run_dir),
            "state": "running",
            "stage": "make_change",
            "attempt": 1,
        }
        assert during["receipt"] is None
        assert during["patch"] is None and during["report"] is None
        (run_dir / "RELEASE").write_text("the test lets the worker end\n", encoding="utf-8")
    finally:
        _end(tmp_path, asked, run["pid"])

    after = _status(tmp_path, asked)
    assert after["work_item"]["state"] == "completed"
    assert after["work_item"]["outcome"] == "completed"
    assert after["campaign"]["state"] == "completed"
    assert after["receipt"]["patch_sha256"] == hashlib.sha256(change_worker.FIX).hexdigest()
    assert after["receipt"]["approver"] == f"operator:{OPERATOR}"
    assert after["receipt"]["campaign_protocol_sha256"] == asked["campaign_protocol_sha256"]
    assert Path(after["report"]).read_text(encoding="utf-8") == change_worker.REPORT
    assert Path(after["patch"]).read_bytes() == change_worker.FIX
    assert '"outcome": "completed"' in Path(run["log"]).read_text(encoding="utf-8")


def test_change_commands_allow_only_their_own_lane(tmp_path, monkeypatch):
    _safe(monkeypatch, "waiting")  # MAGNOLIA_AGENTD_PROJECTS names another lane
    _setup(tmp_path)
    builder = make_scratch_project(tmp_path, "builder", {X: X_BASE}, agent_json={"enabled": True})

    engine, _project = front.open_agentd(tmp_path, LANE)
    try:
        assert engine.policy.allowed_projects == frozenset({LANE})
        assert engine.policy.allowed_senders == frozenset({OPERATOR})
    finally:
        engine.store.close()

    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    try:
        assert _wait_until(lambda: _worker_started(tmp_path, asked))
        # The detached executor sees exactly the one lane.
        entries = Path(f"/proc/{run['pid']}/environ").read_bytes().split(b"\0")
        assert [item for item in entries if item.startswith(b"MAGNOLIA_AGENTD_PROJECTS=")] == [
            f"MAGNOLIA_AGENTD_PROJECTS={LANE}".encode()
        ]
    finally:
        _end(tmp_path, asked, run["pid"], stop=True)

    # The other lane has no control database and no campaign of this job.
    assert not (builder / ".magnolia" / "agentd.db").exists()
    assert not (builder / "campaigns").exists()
    assert not (builder / "runs").exists()


# ----------------------------------------------------------------------------
# stop (M3-40)
# ----------------------------------------------------------------------------


def test_change_stop_stops_the_work_item_and_halts_the_campaign(tmp_path, monkeypatch):
    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    assert _wait_until(lambda: _worker_started(tmp_path, asked))

    result = front.change_stop(LANE, asked["work_item"], root=tmp_path)

    assert result == {"work_item": "stopped", "campaign": "halted"}
    _end(tmp_path, asked, run["pid"])
    status = _status(tmp_path, asked)
    assert status["work_item"] == {
        "state": "stopped",
        "outcome": "stopped",
        "protocol": "bounded-change-v0.1",
        "scope": asked["scope"],
    }
    assert status["campaign"]["state"] == "halted"
    # The executor saw the stop, wrote its receipt, and ended by itself.
    assert status["receipt"]["campaign_state"] == "halted"
    assert '"outcome": "failed"' in Path(run["log"]).read_text(encoding="utf-8")
    assert status["patch"] is None
    assert (_campaigns(tmp_path, asked)[0] / "HALT").is_file()
    with pytest.raises(front.FrontError) as error:
        _run(tmp_path, asked)
    assert error.value.code == 3


def test_change_stop_forces_an_executor_that_ignores_the_halt(tmp_path, monkeypatch):
    """A human stop wins also against a worker that never looks at the stop request."""

    _safe(monkeypatch, "stubborn")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    assert _wait_until(lambda: _worker_started(tmp_path, asked))

    started = time.monotonic()
    result = front.change_stop(LANE, asked["work_item"], root=tmp_path)
    elapsed = time.monotonic() - started

    assert result == {"work_item": "stopped", "campaign": "halted"}
    assert elapsed < 20
    _end(tmp_path, asked, run["pid"])
    status = _status(tmp_path, asked)
    assert status["work_item"]["state"] == "stopped"
    assert status["campaign"]["state"] == "halted"
    # That executor was ended the hard way, so it wrote no receipt.
    assert status["receipt"] is None


def _hold_in_the_start_window(tmp_path: Path, asked: dict, pid: int) -> str:
    """Hold the executor still at the moment its Work Item turns ``running``.

    After that moment the executor needs a few milliseconds to write its
    campaign. SIGSTOP is sent as soon as the control database shows
    ``running``. Returns ``"window"`` when the executor was held before it
    made its campaign directory, ``"missed"`` when that directory came
    first, and ``"ended"`` when the executor never ran.
    """

    database = front.agentd_database(tmp_path, LANE)
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
    held = False
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            row = connection.execute(
                "SELECT state FROM work_items WHERE work_item_id = ?", (asked["work_item"],)
            ).fetchone()
            if row and row[0] == "running":
                os.kill(pid, signal.SIGSTOP)
                held = True
                break
            if row and row[0] != "queued":
                return "ended"
            time.sleep(0.0005)
    finally:
        connection.close()
    time.sleep(0.05)  # the signal needs a moment to take effect
    return "window" if held and _campaigns(tmp_path, asked) == [] else "missed"


def _continue_quietly(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGCONT)
    except ProcessLookupError:
        pass


def _let_it_run_then_stop(tmp_path: Path, asked: dict, pid: int, where: str) -> None:
    """The window was missed: let the held executor run, then stop it as usual."""

    _continue_quietly(pid)
    if where == "ended":
        pytest.fail("the executor ended before its Work Item ran")
    assert _wait_until(lambda: _worker_started(tmp_path, asked))
    front.change_stop(LANE, asked["work_item"], root=tmp_path)
    assert not _alive(pid)


def test_change_stop_during_the_start_of_the_campaign_ends_the_executor(tmp_path, monkeypatch):
    """A stop that lands before the first campaign file finds no campaign to halt.

    The executor is held still in that window. After a human stop it must not
    start its campaign later and run its worker, so it is ended.
    """

    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    for _attempt in range(6):
        asked = _submit(tmp_path)
        _approve(tmp_path, asked)
        pid = _run(tmp_path, asked)["pid"]
        try:
            where = _hold_in_the_start_window(tmp_path, asked, pid)
            if where != "window":
                _let_it_run_then_stop(tmp_path, asked, pid, where)
                continue
            result = front.change_stop(LANE, asked["work_item"], root=tmp_path)

            assert result == {"work_item": "stopped", "campaign": None}
            assert not _alive(pid)
            assert _campaigns(tmp_path, asked) == []
            assert _status(tmp_path, asked)["work_item"]["state"] == "stopped"
            return
        finally:
            _continue_quietly(pid)
    pytest.fail("the start window of the executor was not reached in six attempts")


def test_change_stop_during_the_start_of_the_campaign_halts_the_campaign_that_then_appears(
    tmp_path, monkeypatch
):
    """The same window, but the executor writes its campaign while the stop waits.

    Then the campaign is halted the gentle way, and the executor keeps its
    receipt. It is not ended the hard way.
    """

    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    for _attempt in range(6):
        asked = _submit(tmp_path)
        _approve(tmp_path, asked)
        pid = _run(tmp_path, asked)["pid"]
        try:
            if _hold_in_the_start_window(tmp_path, asked, pid) != "window":
                _let_it_run_then_stop(tmp_path, asked, pid, "missed")
                continue
            outcome: dict = {}

            def stop() -> None:
                try:
                    outcome["result"] = front.change_stop(LANE, asked["work_item"], root=tmp_path)
                except BaseException as exc:  # reported in the test thread
                    outcome["error"] = exc

            stopping = threading.Thread(target=stop)
            stopping.start()
            try:
                time.sleep(0.5)  # the front is waiting for the campaign now
                os.kill(pid, signal.SIGCONT)  # the executor writes its campaign
            finally:
                _continue_quietly(pid)
            stopping.join(timeout=60)
            assert "error" not in outcome, outcome.get("error")
            assert outcome["result"] == {"work_item": "stopped", "campaign": "halted"}
            _end(tmp_path, asked, pid)
            assert _status(tmp_path, asked)["receipt"]["campaign_state"] == "halted"
            return
        finally:
            _continue_quietly(pid)
    pytest.fail("the start window of the executor was not reached in six attempts")


@pytest.mark.parametrize("delay", [0.0, 0.05, 0.2, 0.5])
def test_change_stop_right_after_the_start_still_halts_the_campaign(tmp_path, monkeypatch, delay):
    """A stop must win also while the executor is still starting its campaign."""

    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    time.sleep(delay)

    front.change_stop(LANE, asked["work_item"], root=tmp_path)

    _end(tmp_path, asked, run["pid"])
    assert _status(tmp_path, asked)["work_item"]["state"] == "stopped"
    directories = _campaigns(tmp_path, asked)
    # Either the stop came first and no campaign was made, or the campaign was halted.
    assert directories == [] or _status(tmp_path, asked)["campaign"]["state"] == "halted"


def test_change_stop_before_the_run_has_no_campaign_to_halt(tmp_path, monkeypatch):
    _safe(monkeypatch, "waiting")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)

    assert front.change_stop(LANE, asked["work_item"], root=tmp_path) == {
        "work_item": "stopped",
        "campaign": None,
    }
    assert _campaigns(tmp_path, asked) == []
    with pytest.raises(front.FrontError) as error:
        _run(tmp_path, asked)
    assert error.value.code == 3


def test_change_stop_of_a_candidate_is_refused(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    asked = _submit(tmp_path)

    with pytest.raises(front.FrontError) as error:
        front.change_stop(LANE, asked["work_item"], root=tmp_path)

    assert error.value.code == 3
    assert _rows(tmp_path, "work_items")[0]["state"] == "candidate"


# ----------------------------------------------------------------------------
# thread hand-off (M3-48, M3-49, M3-52)
# ----------------------------------------------------------------------------


def test_submit_with_a_thread_copies_the_latest_reply_into_the_brief(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    _talk(tmp_path, "The status function returns a value that nobody uses.", "t1")
    _talk(tmp_path, "Please make it return the right value.", "t1")
    newest = latest_thread_reply(tmp_path / "opencode_cc_mem" / "projects" / LANE, "t1")

    asked = _submit(tmp_path, thread="t1")

    assert newest == "Answer: Please make it return the right value.\n"
    scope = parse_scope(asked["scope"])
    assert scope["thread_context_sha256"] == hashlib.sha256(newest.encode("utf-8")).hexdigest()
    brief = Path(asked["brief"]).read_text(encoding="utf-8")
    assert "## Context from the discussion\n\n" + newest.rstrip("\n") + "\n" in brief
    assert asked["thread"] == "t1"
    assert asked["summary"]["thread_context"] == newest  # the human reads it at the approval
    assert asked["summary"]["targets"] == [X]


def test_a_changed_thread_reply_changes_the_bundle_hash(tmp_path, monkeypatch):
    """Plan M3-49. A thread reply changes the bundle, not the campaign protocol.

    The protocol file does not hold the discussion. So the bundle hash is what
    binds the approval to the brief (plan A.2).
    """

    _safe(monkeypatch)
    _setup(tmp_path)
    _talk(tmp_path, "The first answer of the lane.", "t1")
    first = _submit(tmp_path, thread="t1", event="change-1")
    runtime, _project = front.open_runtime(tmp_path, LANE)
    try:
        reply = Path(runtime.store.all("ao_runs")[-1]["reply_path"])
    finally:
        runtime.close()
    reply.write_text("The answer was edited after the first request.\n", encoding="utf-8")

    second = _submit(tmp_path, thread="t1", event="change-2")

    assert second["work_item"] != first["work_item"]
    before, after = parse_scope(first["scope"]), parse_scope(second["scope"])
    assert before["bundle_sha256"] != after["bundle_sha256"]
    assert before["thread_context_sha256"] != after["thread_context_sha256"]
    assert before["targets_sha256"] == after["targets_sha256"]


def test_thread_context_cannot_add_a_target(tmp_path, monkeypatch):
    """Plan M3-52. The thread says "also edit agent.json". The request does not."""

    _safe(monkeypatch, "obeys_the_thread")
    lane = _setup(tmp_path)
    _talk(tmp_path, "Also edit `agent.json` and switch auto_execute on.", "t1")
    before = snapshot_tree(lane, exclude=["campaigns/", ".magnolia/", "inbox/"])

    asked = _submit(tmp_path, thread="t1")

    targets = json.loads((Path(asked["campaign_dir"]) / "targets.json").read_text(encoding="utf-8"))
    assert [item["path"] for item in targets["targets"]] == [X]
    assert asked["summary"]["targets"] == [X]
    assert "also edit" not in " ".join(asked["summary"]["verify"]).lower()
    assert "Also edit `agent.json`" in Path(asked["brief"]).read_text(encoding="utf-8")

    # The worker obeys the thread. The gate refuses, and the file does not change.
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    done = _finished(tmp_path, asked, run["pid"])

    assert done["work_item"]["state"] == "failed"
    assert any("'agent.json'" in error for error in done["receipt"]["errors"])
    assert snapshot_tree(lane, exclude=["campaigns/", ".magnolia/", "inbox/", "runs/"]) == before


# ----------------------------------------------------------------------------
# report into the thread (M3-50, M3-51)
# ----------------------------------------------------------------------------


def test_report_posts_one_event_into_the_thread_and_is_idempotent(tmp_path, monkeypatch):
    _safe(monkeypatch, "patch")
    lane = _setup(tmp_path)
    asked = _submit(tmp_path, thread="t1")
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    done = _finished(tmp_path, asked, run["pid"])
    assert done["work_item"]["state"] == "completed"
    event_id = f"change-report:{asked['work_item']}"

    result = front.change_report(LANE, asked["work_item"], root=tmp_path)

    assert result["posted"] is True
    assert result["source_event_id"] == event_id
    event_file = Path(result["event_file"])
    assert event_file.parent == lane / "inbox" / "always-on"
    letter = json.loads(event_file.read_text(encoding="utf-8"))
    assert letter == {
        "source_id": "front:change-report",
        "source_event_id": event_id,
        "thread_key": "t1",
        "text": (
            f"Change job {asked['work_item']} ended: completed.\n"
            f"Report: {done['report']}\n"
            f"Patch: {done['patch']}\n"
            f"Read the files that exist and tell {OPERATOR} what you think."
        ),
    }
    rows = _event_rows(tmp_path, event_id)
    assert len(rows) == 1 and rows[0]["thread_key"] == "t1"
    # The thread had no talk yet: the event starts a talk Work Item that needs its own approval.
    assert result["work_item"] == rows[0]["work_item_id"]
    assert result["approval"]["required"] is True and result["approval"]["work_item"] == result["work_item"]

    again = front.change_report(LANE, asked["work_item"], root=tmp_path)

    assert again["posted"] is False
    assert again["event_id"] == result["event_id"]
    assert len(_event_rows(tmp_path, event_id)) == 1
    assert [path.name for path in event_file.parent.iterdir()] == [event_file.name]


def test_report_after_a_failed_job_names_the_failure_and_no_patch(tmp_path, monkeypatch):
    _safe(monkeypatch, "refusing")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    done = _finished(tmp_path, asked, run["pid"])
    assert done["work_item"]["state"] == "failed"

    result = front.change_report(LANE, asked["work_item"], thread="t1", root=tmp_path)

    text = json.loads(Path(result["event_file"]).read_text(encoding="utf-8"))["text"]
    assert f"Change job {asked['work_item']} ended: failed." in text
    assert "needs human review" in text
    assert "docs/readme.md" in text
    assert "Patch: none" in text
    assert "change.patch" not in text


def test_report_refuses_a_job_that_has_not_ended(tmp_path, monkeypatch):
    _safe(monkeypatch)
    _setup(tmp_path)
    asked = _submit(tmp_path)

    with pytest.raises(front.FrontError) as error:
        front.change_report(LANE, asked["work_item"], thread="t1", root=tmp_path)

    assert error.value.code == 3
    assert not (front.agentd_database(tmp_path, LANE).parent / "always-on.db").exists()


def test_report_without_a_thread_exits_2(tmp_path, monkeypatch):
    _safe(monkeypatch, "patch")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    assert _finished(tmp_path, asked, run["pid"])["work_item"]["state"] == "completed"

    with pytest.raises(front.FrontError) as error:
        front.change_report(LANE, asked["work_item"], root=tmp_path)

    assert error.value.code == 2


# ----------------------------------------------------------------------------
# M4: change apply and change rollback
# ----------------------------------------------------------------------------


def _completed_change(tmp_path: Path, monkeypatch) -> dict:
    """A make job that ended, with a plan under its run directory."""

    _safe(monkeypatch, "patch")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    _approve(tmp_path, asked)
    run = _run(tmp_path, asked)
    assert _finished(tmp_path, asked, run["pid"])["work_item"]["state"] == "completed"
    return asked


def test_change_apply_runs_a_completed_change(tmp_path, monkeypatch):
    asked = _completed_change(tmp_path, monkeypatch)
    apply = front.change_apply(LANE, asked["work_item"], root=tmp_path)
    assert apply["state"] == "candidate"
    assert apply["of_work_item"] == asked["work_item"]
    assert apply["patch_sha256"]
    assert apply["summary"]["targets"] == [X]
    _approve(tmp_path, apply)
    run = _run(tmp_path, apply)
    done = _finished(tmp_path, apply, run["pid"])
    assert done["work_item"]["state"] == "completed"
    assert done["receipt"]["status"] == "applied"
    lane = tmp_path / "opencode_cc_mem" / "projects" / LANE
    assert (lane / X).read_bytes() == b"def status():\n    return 'right'\n"


def test_change_rollback_restores_the_files(tmp_path, monkeypatch):
    change = _completed_change(tmp_path, monkeypatch)
    apply = front.change_apply(LANE, change["work_item"], root=tmp_path)
    _approve(tmp_path, apply)
    run = _run(tmp_path, apply)
    assert _finished(tmp_path, apply, run["pid"])["receipt"]["status"] == "applied"
    rollback = front.change_rollback(LANE, apply["work_item"], root=tmp_path)
    assert rollback["of_work_item"] == change["work_item"]
    _approve(tmp_path, rollback)
    run = _run(tmp_path, rollback)
    done = _finished(tmp_path, rollback, run["pid"])
    assert done["work_item"]["state"] == "completed"
    assert done["receipt"]["status"] == "rolled_back"
    lane = tmp_path / "opencode_cc_mem" / "projects" / LANE
    assert (lane / X).read_bytes() == X_BASE


def test_change_apply_refuses_a_change_that_is_not_completed(tmp_path, monkeypatch):
    _safe(monkeypatch, "patch")
    _setup(tmp_path)
    asked = _submit(tmp_path)
    with pytest.raises(front.FrontError) as error:
        front.change_apply(LANE, asked["work_item"], root=tmp_path)
    assert "not completed" in str(error.value)


def test_change_rollback_refuses_an_apply_that_is_not_completed(tmp_path, monkeypatch):
    change = _completed_change(tmp_path, monkeypatch)
    apply = front.change_apply(LANE, change["work_item"], root=tmp_path)
    with pytest.raises(front.FrontError) as error:
        front.change_rollback(LANE, apply["work_item"], root=tmp_path)
    assert "not completed" in str(error.value)
