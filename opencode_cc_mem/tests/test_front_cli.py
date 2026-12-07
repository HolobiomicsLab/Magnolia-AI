"""M1: the front CLI on a scratch tree and a real control store."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from router_runner import front
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree

LANE = "talk"


def _setup(tmp_path: Path) -> Path:
    make_scratch_project(tmp_path, "front", agent_json=False)
    return make_scratch_project(
        tmp_path,
        LANE,
        agent_json={
            "enabled": True,
            "always_on": {"enabled": True, "delivery_dir": "inbox/always-on-outbox"},
        },
    )


def _send(
    text: str = "hello",
    *,
    wait: int = 0,
    thread: str | None = "t1",
    source_event_id: str | None = None,
    root: Path | None = None,
) -> dict:
    return front.send(
        LANE, text, thread=thread, source_event_id=source_event_id, wait=wait, root=root
    )


def _approve(result: dict, root: Path) -> dict:
    approval = result["approval"]
    assert approval and approval["required"]
    return front.approve(LANE, result["work_item"], approval["nonce"], root=root)


def _run_and_reply(root: Path, body: str = "FINAL ANSWER: hello\n") -> str:
    runtime, _ = front.open_runtime(root, LANE)
    try:
        run = runtime.pump()
        assert run, "expected a run"
        letter = Path(run["letter_path"])
        reply = Path(run["reply_path"])
        letter.write_text(
            letter.read_text(encoding="utf-8").replace("status: open", "status: done", 1),
            encoding="utf-8",
        )
        reply.write_text(body, encoding="utf-8")
        runtime.run_once()
        return run["run_id"]
    finally:
        runtime.close()


def _event_rows(root: Path) -> list[dict]:
    runtime, _ = front.open_runtime(root, LANE)
    try:
        return runtime.store.all("ao_events", "lane = ?", (LANE,))
    finally:
        runtime.close()


def test_say_twice_with_same_source_event_id_creates_one_event(tmp_path):
    lane = _setup(tmp_path)
    first = _send(source_event_id="evt-1", root=tmp_path)
    second = _send(source_event_id="evt-1", root=tmp_path)

    assert first["event_id"] == second["event_id"]
    files = list((lane / "inbox" / "always-on").glob("*.json"))
    assert len(files) == 1
    assert len(_event_rows(tmp_path)) == 1


def test_say_to_unknown_lane_writes_no_file_and_exits_3(tmp_path):
    _setup(tmp_path)
    with pytest.raises(front.FrontError) as error:
        front.send("nope", "hello", thread="t1", wait=0, root=tmp_path)
    assert error.value.code == 3
    assert not (tmp_path / "opencode_cc_mem" / "projects" / "nope").exists()


def test_say_with_blank_text_writes_no_file_and_exits_2(tmp_path):
    lane = _setup(tmp_path)
    with pytest.raises(front.FrontError) as error:
        _send("   \n\t", root=tmp_path)
    assert error.value.code == 2
    assert not (lane / "inbox" / "always-on").exists() or not list(
        (lane / "inbox" / "always-on").glob("*.json")
    )


def test_say_on_lane_without_always_on_is_refused(tmp_path):
    _setup(tmp_path)
    make_scratch_project(tmp_path, "builder", agent_json={"enabled": True})
    with pytest.raises(front.FrontError) as error:
        front.send("builder", "hello", thread="t1", wait=0, root=tmp_path)
    assert error.value.code == 3
    assert "always_on" in str(error.value)


def test_say_returns_pending_approval_with_nonce_and_scope(tmp_path):
    _setup(tmp_path)
    result = _send(root=tmp_path)

    assert result["state"] == "candidate"
    approval = result["approval"]
    assert approval and approval["required"]
    assert len(approval["nonce"]) == 32
    assert approval["scope"]
    assert result["reply"] is None


def test_approve_with_wrong_nonce_leaves_candidate_and_pending_approval(tmp_path):
    _setup(tmp_path)
    result = _send(root=tmp_path)
    with pytest.raises(front.FrontError) as error:
        front.approve(LANE, result["work_item"], "0" * 32, root=tmp_path)
    assert error.value.code == 3

    runtime, _ = front.open_runtime(tmp_path, LANE)
    try:
        work_item = runtime.store.get("work_items", "work_item_id", result["work_item"])
        pending = runtime.status()["pending_approvals"]
    finally:
        runtime.close()
    assert work_item["state"] == "candidate"
    assert any(row["work_item_id"] == result["work_item"] for row in pending)


def test_approve_then_say_continues_the_same_work_item(tmp_path):
    _setup(tmp_path)
    first = _send(root=tmp_path)
    _approve(first, tmp_path)
    second = _send(root=tmp_path)

    assert second["work_item"] == first["work_item"]
    assert second["approval"] is None


def test_wait_ignores_old_replies_and_returns_each_new_reply_once(tmp_path):
    _setup(tmp_path)
    first = _send(root=tmp_path)
    _approve(first, tmp_path)
    first_run = _run_and_reply(tmp_path)

    got = front.wait(LANE, "t1", first_run, timeout=5, root=tmp_path)
    assert got["reply"] and got["reply"]["kind"] == "reply"
    assert Path(got["reply"]["path"]).is_file()
    assert front.wait(LANE, "t1", first_run, timeout=0, root=tmp_path) == {"reply": None}

    second = _send(root=tmp_path)
    _approve(second, tmp_path)
    second_run = _run_and_reply(tmp_path, body="FINAL ANSWER: second\n")
    got2 = front.wait(LANE, "t1", first_run, timeout=5, root=tmp_path)
    assert got2["reply"] and got2["reply"]["run"] == second_run
    assert got2["reply"]["path"] != got["reply"]["path"]


def test_close_clears_focus_and_say_without_thread_is_refused(tmp_path):
    _setup(tmp_path)
    _send(thread="t1", root=tmp_path)
    assert front.load_focus(tmp_path)[LANE] == "t1"
    assert front.close(LANE, root=tmp_path) == {"closed": "t1"}
    assert LANE not in front.load_focus(tmp_path)
    with pytest.raises(front.FrontError) as error:
        _send(thread=None, root=tmp_path)
    assert error.value.code == 2


def test_focus_file_with_invalid_json_is_ignored(tmp_path):
    _setup(tmp_path)
    path = front.focus_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    assert front.load_focus(tmp_path) == {}
    assert front.lanes(tmp_path)
    _send(thread="t2", root=tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == {LANE: "t2"}


def test_event_file_is_complete_and_no_temp_file_remains(tmp_path):
    lane = _setup(tmp_path)
    _send(source_event_id="evt-complete", root=tmp_path)

    event_dir = lane / "inbox" / "always-on"
    files = list(event_dir.glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["source_event_id"] == "evt-complete"
    assert payload["thread_key"] == "t1"
    assert payload["text"] == "hello"
    assert not list(event_dir.glob("*.tmp"))


def test_say_changes_only_the_event_file_the_database_and_the_reply(tmp_path):
    lane = _setup(tmp_path)
    before = snapshot_tree(lane, exclude=["inbox/always-on/", ".magnolia/"])
    _send(root=tmp_path)
    after = snapshot_tree(lane, exclude=["inbox/always-on/", ".magnolia/"])
    assert after == before


def test_approve_command_refuses_without_a_tty(tmp_path, monkeypatch, capsys):
    _setup(tmp_path)
    result = _send(root=tmp_path)
    approval = result["approval"]
    assert approval and approval["required"]
    monkeypatch.setattr(front, "ROOT", tmp_path / "opencode_cc_mem")

    code = front.main(
        [
            "approve",
            "--lane",
            LANE,
            "--work-item",
            result["work_item"],
            "--nonce",
            approval["nonce"],
        ]
    )

    assert code == 3
    out = capsys.readouterr().out
    assert "approval requires a terminal" in out
    assert '"code": 3' in out

    runtime, _ = front.open_runtime(tmp_path, LANE)
    try:
        work_item = runtime.store.get("work_items", "work_item_id", result["work_item"])
    finally:
        runtime.close()
    assert work_item["state"] == "candidate"
