"""The deterministic hands of the front session. No LLM here.

The front agent decides *what* to do. This module only does the mechanics:
send a talk event, wait for a reply, approve with a one-time code, read the
status of a lane. Every command prints one JSON object (Appendix A of the plan).

The front never writes into a project by hand; it writes one event file into
``<project>/inbox/always-on/`` and lets the always-on loop and the mailbox
daemon do the rest.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agentd import operator
from .always_on import AlwaysOnRuntime
from .always_on_loops import find_running_loop, projects_dir
from .models import RouterError

ROOT = Path(__file__).resolve().parents[1]
FOCUS_NAME = "front-focus.json"
WAIT_DEFAULT = 90
WAIT_MAX = 100
POLL_SECONDS = 2.0


class FrontError(Exception):
    """A refused command. ``code`` follows Appendix A.1."""

    def __init__(self, message: str, code: int = 3) -> None:
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _safe(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "._:-" else "-" for ch in value)
    return cleaned.strip("-.:")[:96] or "event"


def front_home(root: str | Path | None = None) -> Path:
    name = os.environ.get("MAGNOLIA_FRONT_PROJECT", "front")
    return projects_dir(root or ROOT) / name


def focus_path(root: str | Path | None = None) -> Path:
    return front_home(root) / ".magnolia" / FOCUS_NAME


def load_focus(root: str | Path | None = None) -> dict[str, str]:
    try:
        data = json.loads(focus_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def save_focus(root: str | Path | None, data: dict[str, str]) -> None:
    _write_atomic(focus_path(root), json.dumps(data, indent=2, sort_keys=True) + "\n")


def seen_path(root: str | Path | None = None) -> Path:
    return front_home(root) / ".magnolia" / "front-seen.json"


def _seen(root: str | Path | None) -> dict[str, list[str]]:
    try:
        data = json.loads(seen_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): [str(x) for x in v] for k, v in data.items() if isinstance(v, list)}


def _seen_ids(root: str | Path | None, lane: str) -> set[str]:
    return set(_seen(root).get(lane, []))


def _mark_seen(root: str | Path | None, lane: str, message_id: str) -> None:
    data = _seen(root)
    ids = data.setdefault(lane, [])
    if message_id not in ids:
        ids.append(message_id)
    _write_atomic(seen_path(root), json.dumps(data, indent=2, sort_keys=True) + "\n")


def lane_project(root: str | Path | None, lane: str) -> Path:
    project = projects_dir(root or ROOT) / lane
    if not project.is_dir():
        raise FrontError(f"unknown lane: {lane}", 3)
    return project


def lane_config(project: Path) -> dict[str, Any]:
    try:
        data = json.loads((project / "agent.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FrontError(f"lane is not registered: {project / 'agent.json'} is absent", 3) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise FrontError(f"lane config is unreadable: {exc}", 3) from exc
    if not isinstance(data, dict):
        raise FrontError("lane config must be a JSON object", 3)
    return data


def open_runtime(root: str | Path | None, lane: str) -> tuple[AlwaysOnRuntime, Path]:
    project = lane_project(root, lane)
    config = lane_config(project)
    if config.get("enabled") is False:
        raise FrontError(f"lane is disabled: {lane}", 3)
    always_on = config.get("always_on") or {}
    if not isinstance(always_on, dict) or not always_on.get("enabled"):
        raise FrontError(
            f"lane has no always_on.enabled: {project / 'agent.json'}", 3
        )
    db = project / ".magnolia" / "always-on.db"
    try:
        runtime = AlwaysOnRuntime.from_project(str(db), project)
    except RouterError as exc:
        raise FrontError(str(exc), 3) from exc
    return runtime, project


def lanes(root: str | Path | None = None) -> list[dict[str, Any]]:
    base = projects_dir(root or ROOT)
    result: list[dict[str, Any]] = []
    if not base.is_dir():
        return result
    for project in sorted(base.iterdir()):
        config_path = project / "agent.json"
        if not config_path.is_file():
            continue
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(config, dict) or config.get("enabled") is False:
            continue
        always_on = config.get("always_on") or {}
        enabled = bool(isinstance(always_on, dict) and always_on.get("enabled"))
        pid = find_running_loop(project)
        result.append(
            {
                "name": project.name,
                "always_on": enabled,
                "auto_execute": bool(always_on.get("auto_execute")) if enabled else False,
                "loop_running": pid is not None,
                "loop_pid": pid,
            }
        )
    return result


def _event_row(runtime: AlwaysOnRuntime, lane: str, event_id: str) -> dict[str, Any] | None:
    return runtime.store.find_one(
        "ao_events",
        "lane = ? AND source_id = ? AND source_event_id = ?",
        (lane, f"front:{operator()}", event_id),
    )


def _approval(runtime: AlwaysOnRuntime, work_item_id: str) -> dict[str, Any] | None:
    for row in runtime.status().get("pending_approvals", []):
        if row.get("work_item_id") != work_item_id:
            continue
        work_item = runtime.store.get("work_items", "work_item_id", work_item_id)
        return {
            "required": True,
            "work_item": work_item_id,
            "nonce": row["nonce"],
            "scope": (work_item or {}).get("scope", ""),
            "content_hash": row["content_hash"],
        }
    return None


def send(
    lane: str,
    text: str,
    *,
    thread: str | None = None,
    source_event_id: str | None = None,
    wait: int = WAIT_DEFAULT,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Write one talk event, ingest it now, and return its state."""

    if not text.strip():
        raise FrontError("text is empty", 2)
    runtime, project = open_runtime(root, lane)
    try:
        focus = load_focus(root)
        thread_key = thread or focus.get(lane)
        if not thread_key:
            raise FrontError("no thread in focus; pass --thread", 2)
        event_id = source_event_id or f"say-{_stamp()}-{secrets.token_hex(4)}"
        event_file = runtime.event_dir / f"{_safe(event_id)}.json"
        if not event_file.exists() and _event_row(runtime, lane, event_id) is None:
            payload = {
                "source_id": f"front:{operator()}",
                "source_event_id": event_id,
                "thread_key": thread_key,
                "text": text,
            }
            _write_atomic(event_file, json.dumps(payload, indent=2) + "\n")
        sent_at = _now()
        runtime.scan_letters()
        row = _event_row(runtime, lane, event_id)
        if row is None:
            raise FrontError("the event was not ingested; check the loop log", 5)
        work_item_id = row.get("work_item_id") or ""
        work_item = runtime.store.get("work_items", "work_item_id", work_item_id) or {}
        approval = _approval(runtime, work_item_id) if work_item_id else None
        reply = None
        if approval is None and work_item.get("state") not in (None, "candidate") and wait > 0:
            reply = _wait_for_reply(runtime, project, work_item_id, sent_at, wait, root)
        focus[lane] = thread_key
        save_focus(root, focus)
        return {
            "lane": lane,
            "thread": thread_key,
            "event_id": row["event_id"],
            "event_file": str(event_file),
            "work_item": work_item_id,
            "state": work_item.get("state"),
            "approval": approval,
            "reply": reply,
        }
    finally:
        runtime.close()


def _reply_row(
    runtime: AlwaysOnRuntime,
    lane: str,
    work_item_id: str,
    since: str,
    seen: set[str],
) -> dict[str, Any] | None:
    rows = runtime.store.all(
        "ao_outbox",
        "lane = ? AND work_item_id = ? AND created_at > ? "
        "AND state IN ('pending','sent') ORDER BY created_at DESC",
        (lane, work_item_id, since),
    )
    for row in rows:
        if row.get("message_id") not in seen:
            return row
    return None


def _reply_payload(runtime: AlwaysOnRuntime, row: dict[str, Any]) -> dict[str, Any]:
    path = row.get("destination")
    if not path or not Path(path).exists():
        run = runtime.store.get("ao_runs", "run_id", row.get("run_id") or "")
        path = (run or {}).get("reply_path")
    return {
        "path": path,
        "kind": row.get("kind"),
        "run": row.get("run_id"),
        "created_at": row.get("created_at"),
    }


def _wait_for_reply(
    runtime: AlwaysOnRuntime,
    project: Path,
    work_item_id: str,
    since: str,
    wait: int,
    root: str | Path | None = None,
) -> dict[str, Any] | None:
    deadline = time.monotonic() + max(0, min(wait, WAIT_MAX))
    while True:
        seen = _seen_ids(root, project.name)
        row = _reply_row(runtime, project.name, work_item_id, since, seen)
        if row is not None:
            _mark_seen(root, project.name, row["message_id"])
            return _reply_payload(runtime, row)
        if time.monotonic() >= deadline:
            return None
        time.sleep(POLL_SECONDS)


def wait(
    lane: str,
    thread: str,
    since: str,
    *,
    timeout: int = WAIT_DEFAULT,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Wait for the next reply of a thread, after ``since`` (a run or message id)."""

    runtime, project = open_runtime(root, lane)
    try:
        since_at = _since_timestamp(runtime, since)
        events = runtime.store.all(
            "ao_events",
            "lane = ? AND thread_key = ? AND work_item_id IS NOT NULL "
            "ORDER BY created_at DESC",
            (lane, thread),
        )
        if not events:
            raise FrontError(f"no work item for thread {thread}", 3)
        work_item_id = events[0]["work_item_id"]
        return {
            "reply": _wait_for_reply(
                runtime, project, work_item_id, since_at, timeout, root
            )
        }
    finally:
        runtime.close()


def _since_timestamp(runtime: AlwaysOnRuntime, since: str) -> str:
    if since.startswith("aor_"):
        run = runtime.store.get("ao_runs", "run_id", since)
        if run:
            return run["created_at"]
    if since.startswith("aom_"):
        message = runtime.store.get("ao_outbox", "message_id", since)
        if message:
            return message["created_at"]
    return since


def approve(
    lane: str, work_item_id: str, nonce: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    runtime, _ = open_runtime(root, lane)
    try:
        try:
            work_item = runtime.approve(work_item_id, nonce)
        except RouterError as exc:
            raise FrontError(str(exc), 3) from exc
        return {"state": work_item["state"], "mandate": work_item.get("mandate_id")}
    finally:
        runtime.close()


def _require_terminal() -> None:
    """Approval is a human step. A headless agent shell is not a terminal.

    The front agent runs shell commands without a TTY. The human runs the
    approve command in their own terminal. This check makes the rule real:
    an agent cannot approve, even if a prompt tells it to.
    """

    if not sys.stdin.isatty():
        raise FrontError(
            "approval requires a terminal: run this command yourself in your own "
            "terminal; the front agent must not approve for you",
            3,
        )


def status(lane: str, *, root: str | Path | None = None) -> dict[str, Any]:
    runtime, _ = open_runtime(root, lane)
    try:
        return runtime.status()
    finally:
        runtime.close()


def close(lane: str | None = None, *, root: str | Path | None = None) -> dict[str, Any]:
    focus = load_focus(root)
    if lane is None:
        save_focus(root, {})
        return {"closed": None}
    closed = focus.pop(lane, None)
    save_focus(root, focus)
    return {"closed": closed}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m router_runner.front")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("lanes")

    say = sub.add_parser("say")
    say.add_argument("--lane", required=True)
    say.add_argument("--thread")
    say.add_argument("--text-file", required=True, type=Path)
    say.add_argument("--source-event-id")
    say.add_argument("--wait", type=int, default=WAIT_DEFAULT)

    wait_cmd = sub.add_parser("wait")
    wait_cmd.add_argument("--lane", required=True)
    wait_cmd.add_argument("--thread", required=True)
    wait_cmd.add_argument("--since", required=True)
    wait_cmd.add_argument("--timeout", type=int, default=WAIT_DEFAULT)

    approve_cmd = sub.add_parser("approve")
    approve_cmd.add_argument("--lane", required=True)
    approve_cmd.add_argument("--work-item", required=True)
    approve_cmd.add_argument("--nonce", required=True)

    status_cmd = sub.add_parser("status")
    status_cmd.add_argument("--lane", required=True)

    close_cmd = sub.add_parser("close")
    close_cmd.add_argument("--lane")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "lanes":
            result: Any = {"lanes": lanes()}
        elif args.command == "say":
            text = args.text_file.read_text(encoding="utf-8")
            result = send(
                args.lane,
                text,
                thread=args.thread,
                source_event_id=args.source_event_id,
                wait=args.wait,
            )
        elif args.command == "wait":
            result = wait(args.lane, args.thread, args.since, timeout=args.timeout)
        elif args.command == "approve":
            _require_terminal()
            result = approve(args.lane, args.work_item, args.nonce)
        elif args.command == "status":
            result = status(args.lane)
        else:
            result = close(args.lane)
    except FrontError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}))
        print(str(exc), file=sys.stderr)
        return exc.code
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
