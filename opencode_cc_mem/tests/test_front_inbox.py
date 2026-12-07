"""Phase 0: front say no longer blocks; front inbox is read-only until ack;
the boot digest is metadata-only and disappears when the inbox is empty."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from router_runner import front
from router_runner.testing.scratch_project import make_scratch_project

LANE = "talk"
SECRET = "TOPSECRET-REPLY-BODY"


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


def _reply(root: Path, body: str = f"FINAL ANSWER: {SECRET}\n") -> str:
    runtime, _ = front.open_runtime(root, LANE)
    try:
        run = runtime.pump()
        assert run, "expected a run"
        letter = Path(run["letter_path"])
        reply = Path(run["reply_path"])
        letter.write_text(
            letter.read_text(encoding="utf-8").replace(
                "status: open", "status: done", 1
            ),
            encoding="utf-8",
        )
        reply.write_text(body, encoding="utf-8")
        runtime.run_once()
        return run["run_id"]
    finally:
        runtime.close()


def _send_and_approve(root: Path, text: str = "please work") -> dict:
    result = front.send(LANE, text, thread="t1", root=root)
    approval = result.get("approval")
    if approval:
        front.approve(LANE, result["work_item"], approval["nonce"], root=root)
    return result


def _make_reply(root: Path) -> dict:
    result = _send_and_approve(root)
    _reply(root)
    return result


def test_say_defaults_to_no_wait_and_wait_stays_explicit():
    parser = front._parser()
    args = parser.parse_args(
        ["say", "--lane", LANE, "--text-file", "x.txt", "--thread", "t1"]
    )
    assert args.wait == 0
    explicit = parser.parse_args(
        ["say", "--lane", LANE, "--text-file", "x.txt", "--thread", "t1",
         "--wait", "90"]
    )
    assert explicit.wait == 90
    wait_args = parser.parse_args(
        ["wait", "--lane", LANE, "--thread", "t1", "--since", "aor_x"]
    )
    assert wait_args.timeout == front.WAIT_EXPLICIT_DEFAULT


def test_inbox_is_read_only_until_ack_and_digest_has_no_prose(tmp_path):
    _setup(tmp_path)
    _make_reply(tmp_path)

    first = front.inbox(root=tmp_path)
    assert first["unread"] == 1
    entry = first["entries"][0]
    assert entry["category"] == "reply"
    assert entry["lane"] == LANE
    assert entry["id"].startswith("aom_")
    assert entry["thread"] == "t1"           # P0-B4: first work item has no thread_id
    assert entry["path"]

    # A second read must not consume anything.
    second = front.inbox(root=tmp_path)
    assert [row["id"] for row in second["entries"]] == [entry["id"]]
    assert front._seen(tmp_path) == {}

    digest_file = front.digest_path(tmp_path)
    digest = digest_file.read_text(encoding="utf-8")
    assert entry["id"] in digest
    assert SECRET not in digest
    assert "FINAL ANSWER" not in digest
    assert "inbox --ack" in digest          # P0-B2: the hint must be runnable
    assert len(digest.encode("utf-8")) <= front.DIGEST_MAX_BYTES

    acked = front.inbox(ack=[entry["id"]], root=tmp_path)
    assert acked["unread"] == 0
    assert acked["acked"] == [entry["id"]]
    assert entry["id"] in front._seen(tmp_path)[LANE]
    assert not digest_file.exists()          # empty inbox -> no injection

    with pytest.raises(front.FrontError):
        front.inbox(ack=["aom_does_not_exist"], root=tmp_path)


def test_inbox_bootstrap_cap_and_ack_all(tmp_path, monkeypatch):
    _setup(tmp_path)
    _make_reply(tmp_path)
    _send_and_approve(tmp_path, "second")
    _reply(tmp_path, "FINAL ANSWER: second\n")
    monkeypatch.setattr(front, "BOOTSTRAP_CAP", 1)

    capped = front.inbox(root=tmp_path)
    assert capped["unread"] == 1             # only the newest page on a cold file
    assert capped["entries"][0]["path"].endswith(".md")
    assert "always-on-outbox" in capped["entries"][0]["path"]

    acked = front.inbox(ack_all=True, root=tmp_path)
    assert acked["unread"] == 0
    # The remaining older reply is now the newest unread one.
    nxt = front.inbox(root=tmp_path)
    assert nxt["unread"] == 1
    assert nxt["entries"][0]["id"] != capped["entries"][0]["id"]


def test_inbox_lane_filter_and_unknown_lane(tmp_path):
    _setup(tmp_path)
    _make_reply(tmp_path)
    assert front.inbox(lane=LANE, root=tmp_path)["unread"] == 1
    with pytest.raises(front.FrontError):
        front.inbox(lane="missing", root=tmp_path)


def test_acking_a_waiting_human_reply_does_not_resurrect_blocked(tmp_path):
    """P0-B5: the reply and the blocked state describe one event. Acking the
    reply must clear the inbox, not create a [blocked] item for a second ack."""
    _setup(tmp_path)
    _send_and_approve(tmp_path)
    _reply(tmp_path, "FINAL ANSWER: need input\nalways-on-status: waiting-human\n")

    first = front.inbox(root=tmp_path)
    assert first["unread"] == 1
    assert first["entries"][0]["category"] == "reply"
    entry_id = first["entries"][0]["id"]

    acked = front.inbox(ack=[entry_id], root=tmp_path)
    assert acked["unread"] == 0
    assert front.inbox(root=tmp_path)["unread"] == 0
    assert not front.digest_path(tmp_path).exists()


def test_lane_completion_refreshes_digest_without_a_front_command(tmp_path):
    """P0-B1: when the always-on runtime finalizes a run, the digest must
    appear even if the front never calls inbox/send again."""
    _setup(tmp_path)
    result = front.send(LANE, "please work", thread="t1", root=tmp_path)
    approval = result["approval"]
    front.approve(LANE, result["work_item"], approval["nonce"], root=tmp_path)

    runtime, _ = front.open_runtime(tmp_path, LANE)
    try:
        run = runtime.pump()
        assert run, "expected a run"
        letter = Path(run["letter_path"])
        reply = Path(run["reply_path"])
        letter.write_text(
            letter.read_text(encoding="utf-8").replace(
                "status: open", "status: done", 1
            ),
            encoding="utf-8",
        )
        reply.write_text("FINAL ANSWER: lane finished\n", encoding="utf-8")

        digest_file = front.digest_path(tmp_path)
        if digest_file.exists():
            digest_file.unlink()
        runtime.run_once()      # reconciliation + delivery, no front command
    finally:
        runtime.close()

    assert digest_file.exists()
    text = digest_file.read_text(encoding="utf-8")
    assert "aom_" in text
    assert "unread: 1" in text
    assert "FINAL ANSWER" not in text


def test_digest_mtime_is_stable_when_nothing_changes(tmp_path):
    """P0-B3: no volatile timestamp -> a plain read must not rewrite the file."""
    _setup(tmp_path)
    _make_reply(tmp_path)
    front.inbox(root=tmp_path)
    digest_file = front.digest_path(tmp_path)
    before = digest_file.stat().st_mtime_ns
    front.inbox(root=tmp_path)
    assert digest_file.stat().st_mtime_ns == before


def test_inbox_ack_cli_roundtrip(tmp_path, monkeypatch, capsys):
    """P0-B2: the digest's own ack command must be valid CLI syntax."""
    _setup(tmp_path)
    _make_reply(tmp_path)
    monkeypatch.setattr(front, "ROOT", tmp_path)
    entry_id = front.inbox(root=tmp_path)["entries"][0]["id"]
    capsys.readouterr()
    assert front.main(["inbox", "--ack", entry_id]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["acked"] == [entry_id]
    assert front.inbox(root=tmp_path)["unread"] == 0


def test_digest_is_refreshed_by_send(tmp_path):
    _setup(tmp_path)
    _make_reply(tmp_path)                    # one unread reply exists
    digest_file = front.digest_path(tmp_path)
    if digest_file.exists():
        digest_file.unlink()                 # prove send() rebuilds it
    front.send(LANE, "another message", thread="t1", root=tmp_path)
    assert digest_file.exists()
    text = digest_file.read_text(encoding="utf-8")
    assert "another message" not in text     # metadata only
    assert "unread:" in text
