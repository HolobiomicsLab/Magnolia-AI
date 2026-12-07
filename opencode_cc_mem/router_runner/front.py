"""The deterministic hands of the front session. No LLM here.

The front agent decides *what* to do. This module only does the mechanics:
send a talk event, wait for a reply, approve with a one-time code, read the
status of a lane. Every command prints one JSON object (Appendix A of the plan).

The front never writes into a project by hand; it writes one event file into
``<project>/inbox/always-on/`` and lets the always-on loop and the mailbox
daemon do the rest.

Change jobs (depth 3b) use the same rule with another door, the agentd path:

- ``change submit`` validates a request and renders its campaign under
  ``<P>/campaigns/<WI>/``. Nothing runs. The human approves in a terminal.
- ``change run`` starts one detached executor (``agentd execute``). The worker
  writes a patch and a gate proves it. No real project file changes.
- ``change status`` and ``change stop`` read and stop that job.
- ``change report`` posts the end of the job into the talk thread.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # Linux/WSL; the front runs there. A missing flock only loses the guard.
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

from campaign_runner.factory import build_runner
from campaign_runner.models import CampaignError
from campaign_runner.state import CampaignStore

from .admission import AdmissionPolicy
from .agentd import operator
from .always_on import AlwaysOnRuntime
from .always_on_loops import find_running_loop, projects_dir
from .bounded_change import RenderError, latest_thread_reply, render
from .campaign_adapter import CompositeAdapter
from .change_request import ChangeRequest, ChangeRequestError
from .engine import ControlEngine
from .job_service import FakeJobService
from .models import RouterError, TriggerSpec, WorkItemState, WorkSpec, new_id
from .store import ControlStore
from .change_executor import lock_is_free
from .apply_change import (
    APPLY_PROTOCOL,
    APPLY_RUN_MARKER,
    ApplyError,
    ApplyRequest,
    apply_scope,
    find_make_campaign,
    load_apply_plan,
)
from .taskpacks import (
    BOUNDED_CHANGE_PROTOCOL,
    RUN_MARKER,
    campaign_directories,
    parse_scope,
)

ROOT = Path(__file__).resolve().parents[1]
FOCUS_NAME = "front-focus.json"
# The front must return to the user immediately (2026-12-07 review). A caller
# that really wants to block passes --wait 90 explicitly.
WAIT_DEFAULT = 0
WAIT_EXPLICIT_DEFAULT = 90
WAIT_MAX = 100
POLL_SECONDS = 2.0
# front inbox: metadata projection for the boot digest. Keep it small.
DIGEST_NAME = "front-inbox-digest.md"
DIGEST_MAX_BYTES = 2048
DIGEST_MAX_LINES = 40
BOOTSTRAP_CAP = 20  # historical replies shown per lane on a cold seen file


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
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    )
    try:
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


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


def inbox_lock_path(root: str | Path | None = None) -> Path:
    return front_home(root) / ".magnolia" / "front-inbox.lock"


@contextmanager
def _inbox_lock(root: str | Path | None):
    """One lock for front-seen.json + the digest. `front inbox` (ack) and the
    digest reducer are the writers; the boot plugin only reads the digest."""
    path = inbox_lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _mark_seen_locked(root: str | Path | None, lane: str, message_id: str) -> None:
    data = _seen(root)
    ids = data.setdefault(lane, [])
    if message_id not in ids:
        ids.append(message_id)
    _write_atomic(seen_path(root), json.dumps(data, indent=2, sort_keys=True) + "\n")


def _mark_seen(root: str | Path | None, lane: str, message_id: str) -> None:
    with _inbox_lock(root):
        _mark_seen_locked(root, lane, message_id)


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
        # Outbox/approval changed -> rebuild the boot-context digest after the
        # lane DB is closed (no nested connection while the digest reducer
        # opens every lane).
        refresh_digest(root)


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
    timeout: int = WAIT_EXPLICIT_DEFAULT,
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
        reply = _wait_for_reply(
            runtime, project, work_item_id, since_at, timeout, root
        )
        return {"reply": reply}
    finally:
        runtime.close()
        refresh_digest(root)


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
        refresh_digest(root)  # an approved item leaves the [approval] list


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


# ---------------------------------------------------------------------------
# change jobs, depth 3b (plan M3, deliverable 7; interfaces A.1, A.7, A.8)
# ---------------------------------------------------------------------------

CODE_ROOT = Path(__file__).resolve().parents[1]
REPORT_SOURCE = "front:change-report"
_ENDED = (WorkItemState.COMPLETED, WorkItemState.FAILED, WorkItemState.STOPPED)
_REASON_CHARS = 600
_START_WAIT_SECONDS = 5.0
_STOP_WAIT_SECONDS = 5.0
_FORCE_WAIT_SECONDS = 10.0
_TERM_WAIT_SECONDS = 2.0
_KILL_WAIT_SECONDS = 3.0


def agentd_database(root: str | Path | None, lane: str) -> Path:
    """The control database of the agentd path of a lane."""

    return _change_lane(root, lane) / ".magnolia" / "agentd.db"


def _change_lane(root: str | Path | None, lane: str) -> Path:
    """The project folder of a lane that may receive a change job."""

    project = lane_project(root, lane)
    config = lane_config(project)
    if config.get("enabled") is False:
        raise FrontError(f"lane is disabled: {lane}", 3)
    return project


def open_agentd(root: str | Path | None, lane: str) -> tuple[ControlEngine, Path]:
    """The control engine of the agentd path of one lane.

    The control database of a lane is ``<P>/.magnolia/agentd.db``. The policy
    admits that lane only. No recovery sweep runs here: a status read must
    work while a job runs. The detached executor runs the sweep when it
    starts. The caller closes ``engine.store``.
    """

    project = _change_lane(root, lane)
    database = project / ".magnolia" / "agentd.db"
    try:
        database.parent.mkdir(parents=True, exist_ok=True)
        engine = ControlEngine(
            ControlStore(database),
            AdmissionPolicy(
                allowed_senders=frozenset({operator()}),
                allowed_projects=frozenset({lane}),
            ),
            CompositeAdapter(out_root=str(project / "runs")),
            FakeJobService(project / "runs" / "jobs"),
        )
    except (OSError, RouterError) as exc:
        raise FrontError(f"cannot open the control database of {lane}: {exc}", 5) from exc
    return engine, project


def _change_item(
    engine: ControlEngine,
    work_item_id: str,
    protocols: tuple[str, ...] = (BOUNDED_CHANGE_PROTOCOL, APPLY_PROTOCOL),
) -> dict:
    work_item = engine.store.get("work_items", "work_item_id", work_item_id)
    if work_item is None:
        raise FrontError(f"unknown work item: {work_item_id}", 3)
    if work_item["protocol"] not in protocols:
        raise FrontError(f"work item {work_item_id} is not a change job", 3)
    return work_item


def _marker_for(work_item: dict) -> str:
    """The run-directory marker of the campaign of a Work Item."""

    return APPLY_RUN_MARKER if work_item["protocol"] == APPLY_PROTOCOL else RUN_MARKER


def _item_of_event(engine: ControlEngine, source_id: str, event_id: str) -> dict | None:
    """The Work Item that an event id already produced, if there is one."""

    trigger = engine.store.find_one(
        "triggers", "source_id = ? AND source_event_id = ?", (source_id, event_id)
    )
    if trigger is None:
        return None
    return engine.store.find_one("work_items", "trigger_id = ?", (trigger["trigger_id"],))


def _payload(engine: ControlEngine, work_item: dict) -> dict:
    trigger = engine.store.get("triggers", "trigger_id", work_item["trigger_id"]) or {}
    try:
        payload = json.loads(trigger.get("payload") or "{}")
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _read_request(request_file: str | Path, project: Path) -> ChangeRequest:
    try:
        raw = json.loads(Path(request_file).read_text(encoding="utf-8"))
    except OSError as exc:
        raise FrontError(f"cannot read the request file: {exc}", 2) from exc
    except json.JSONDecodeError as exc:
        raise FrontError(f"the request file is not valid JSON: {exc}", 2) from exc
    try:
        return ChangeRequest.from_dict(raw, project.resolve())
    except ChangeRequestError as exc:
        raise FrontError(f"invalid change request: {exc}", 2) from exc


def _budget_line(request: ChangeRequest) -> str:
    return (
        f"{request.max_tokens} tokens, {request.max_wall_minutes} minutes, "
        f"{request.max_cost_usd} USD"
    )


def _scope_summary(work_item: dict) -> tuple[dict[str, Any], dict[str, str]]:
    scope = parse_scope(work_item["scope"])
    try:
        verify = json.loads(scope.get("verify") or "[]")
    except ValueError:
        verify = []
    summary = {
        "targets": [item for item in scope.get("targets", "").split(",") if item],
        "verify": verify,
        "budget": work_item["budget"],
        "thread_context_sha256": scope.get("thread_context_sha256", "none"),
    }
    if "of_work_item" in scope:
        summary["of_work_item"] = scope["of_work_item"]
        summary["patch_sha256"] = scope.get("patch_sha256")
    return summary, scope


def _change_answer(engine: ControlEngine, project: Path, work_item: dict) -> dict[str, Any]:
    """What ``change submit`` prints (plan A.1), with what the human reads."""

    work_item_id = work_item["work_item_id"]
    summary, scope = _scope_summary(work_item)
    approval = engine.store.find_one("approvals", "work_item_id = ?", (work_item_id,))
    pending = approval is not None and approval["state"] == "pending"
    thread = _payload(engine, work_item).get("thread_key")
    bundle = project / "campaigns" / work_item_id
    answer: dict[str, Any] = {
        "work_item": work_item_id,
        "state": work_item["state"],
        "nonce": approval["nonce"] if pending else None,
        "content_hash": approval["content_hash"] if approval else None,
        "campaign_protocol_sha256": scope.get("campaign_protocol_sha256"),
        "targets_sha256": scope.get("targets_sha256"),
        "bundle_sha256": scope.get("bundle_sha256"),
        "campaign_dir": str(bundle),
        "brief": str(bundle / "brief.md"),
        "thread": thread,
        "scope": work_item["scope"],
        "summary": summary,
    }
    if "of_work_item" in scope:
        answer["of_work_item"] = scope["of_work_item"]
        answer["patch_sha256"] = scope.get("patch_sha256")
    if thread:
        # The human reads the discussion at the approval (plan H7). The text is
        # shown only while it is still the text that the approved hash was
        # made from.
        text = latest_thread_reply(project, thread)
        digest = (
            hashlib.sha256(text.encode("utf-8")).hexdigest()
            if text and text.strip()
            else "none"
        )
        shown = bool(text) and digest == summary["thread_context_sha256"]
        summary["thread_context"] = text if shown else None
    return answer


def change_submit(
    lane: str,
    request_file: str | Path,
    *,
    thread: str | None = None,
    source_event_id: str | None = None,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """Validate a change request, render its campaign, and ask for an approval.

    Nothing runs here. The human approves in a terminal; ``change run`` starts
    the job. The campaign bundle is written under ``<P>/campaigns/<WI>/``. The
    scope holds the hash of that bundle, so the approval covers exactly what
    the worker reads (plan P3). With a thread, the newest reply of the thread
    is copied into the brief, and the hash of that text is in the scope too
    (plan H7). The text can never add a target or change the check.
    """

    project = _change_lane(root, lane)
    request = _read_request(request_file, project)
    source_id = f"front:{operator()}"
    event_id = source_event_id or f"change-{_stamp()}-{secrets.token_hex(4)}"
    engine, project = open_agentd(root, lane)
    try:
        existing = _item_of_event(engine, source_id, event_id)
        if existing is not None:
            if _payload(engine, existing).get("request") != request.to_dict():
                raise FrontError(
                    "this source event id was used for another request; use a new id", 2
                )
            return _change_answer(engine, project, existing)
        work_item_id = new_id("wi")
        try:
            context = latest_thread_reply(project, thread) if thread else None
        except RenderError as exc:
            raise FrontError(f"cannot read thread {thread}: {exc}", 3) from exc
        try:
            rendered = render(request, project, work_item_id, thread_context=context)
        except (RenderError, ChangeRequestError) as exc:
            raise FrontError(f"cannot render the campaign: {exc}", 2) from exc
        payload: dict[str, Any] = {"request": request.to_dict()}
        if thread:
            payload["thread_key"] = thread
        try:
            trigger, _created = engine.ingest(
                TriggerSpec(
                    source_id=source_id,
                    source_event_id=event_id,
                    actor=operator(),
                    project_hint=lane,
                    payload=payload,
                )
            )
            engine.request_work(
                trigger["trigger_id"],
                WorkSpec(
                    project=lane,
                    protocol=BOUNDED_CHANGE_PROTOCOL,
                    scope=rendered.scope,
                    budget=_budget_line(request),
                ),
                work_item_id=work_item_id,
            )
        except RouterError as exc:
            # The bundle belongs to a Work Item that was not admitted.
            shutil.rmtree(rendered.campaign_dir, ignore_errors=True)
            raise FrontError(f"the change request was not admitted: {exc}", 3) from exc
        return _change_answer(
            engine, project, engine.store.get("work_items", "work_item_id", work_item_id)
        )
    finally:
        engine.store.close()


def change_apply(
    lane: str, change_work_item: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    """Submit the apply of a completed change as a second Work Item (plan M4).

    The verify command is the one of the approved change. It runs in the real
    project after the apply, so the human sees the same check twice: once in
    the gate's copy, once on the real files.
    """

    engine, project = open_agentd(root, lane)
    try:
        change = _change_item(engine, change_work_item, protocols=(BOUNDED_CHANGE_PROTOCOL,))
        if change["state"] != WorkItemState.COMPLETED:
            raise FrontError(f"the change is {change['state']}, not completed", 3)
        try:
            make_dir = find_make_campaign(project.resolve(), change_work_item)
            plan = load_apply_plan(make_dir)
            verify = json.loads((make_dir / "request.json").read_text(encoding="utf-8"))["verify"]
        except (ApplyError, OSError, ValueError, KeyError) as exc:
            raise FrontError(f"cannot apply this change: {exc}", 3) from exc
        request = ApplyRequest(
            mode="apply", change_work_item=change_work_item, verify=tuple(verify)
        )
        scope = apply_scope(change_work_item, plan, request.verify)
        work_item_id = new_id("wi")
        event_id = f"apply-{_stamp()}-{secrets.token_hex(4)}"
        try:
            trigger, _created = engine.ingest(
                TriggerSpec(
                    source_id=f"front:{operator()}",
                    source_event_id=event_id,
                    actor=operator(),
                    project_hint=lane,
                    payload={"request": request.to_dict()},
                )
            )
            engine.request_work(
                trigger["trigger_id"],
                WorkSpec(
                    project=lane,
                    protocol=APPLY_PROTOCOL,
                    scope=scope,
                    budget="0 tokens, 1 minutes, 0 USD",
                ),
                work_item_id=work_item_id,
            )
        except RouterError as exc:
            raise FrontError(f"the apply was not admitted: {exc}", 3) from exc
        return _change_answer(
            engine, project, engine.store.get("work_items", "work_item_id", work_item_id)
        )
    finally:
        engine.store.close()


def change_rollback(
    lane: str, apply_work_item: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    """Submit the rollback of a completed apply as a third Work Item (plan M4)."""

    engine, project = open_agentd(root, lane)
    try:
        apply_item = _change_item(engine, apply_work_item, protocols=(APPLY_PROTOCOL,))
        if apply_item["state"] != WorkItemState.COMPLETED:
            raise FrontError(f"the apply is {apply_item['state']}, not completed", 3)
        payload = _payload(engine, apply_item)
        apply_request = payload.get("request") if isinstance(payload, dict) else None
        if not isinstance(apply_request, dict):
            raise FrontError("the apply Work Item holds no request", 3)
        change_work_item = apply_request.get("change_work_item")
        verify = apply_request.get("verify")
        if not isinstance(change_work_item, str) or not isinstance(verify, list):
            raise FrontError("the apply Work Item holds no change Work Item or verify", 3)
        request = ApplyRequest(
            mode="rollback", change_work_item=change_work_item, verify=tuple(verify)
        )
        try:
            make_dir = find_make_campaign(project.resolve(), change_work_item)
            plan = load_apply_plan(make_dir)
        except ApplyError as exc:
            raise FrontError(f"cannot roll back this change: {exc}", 3) from exc
        scope = apply_scope(change_work_item, plan, request.verify)
        work_item_id = new_id("wi")
        event_id = f"rollback-{_stamp()}-{secrets.token_hex(4)}"
        try:
            trigger, _created = engine.ingest(
                TriggerSpec(
                    source_id=f"front:{operator()}",
                    source_event_id=event_id,
                    actor=operator(),
                    project_hint=lane,
                    payload={"request": request.to_dict()},
                )
            )
            engine.request_work(
                trigger["trigger_id"],
                WorkSpec(
                    project=lane,
                    protocol=APPLY_PROTOCOL,
                    scope=scope,
                    budget="0 tokens, 1 minutes, 0 USD",
                ),
                work_item_id=work_item_id,
            )
        except RouterError as exc:
            raise FrontError(f"the rollback was not admitted: {exc}", 3) from exc
        return _change_answer(
            engine, project, engine.store.get("work_items", "work_item_id", work_item_id)
        )
    finally:
        engine.store.close()


def change_approve(
    lane: str, work_item_id: str, nonce: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    """Approve a change with the one-time code. The command line needs a terminal."""

    engine, _project = open_agentd(root, lane)
    try:
        _change_item(engine, work_item_id)
        try:
            work_item = engine.approve(work_item_id, nonce, f"operator:{operator()}")
        except RouterError as exc:
            raise FrontError(f"not approved: {exc}", 3) from exc
        return {"state": work_item["state"], "mandate": work_item["mandate_id"]}
    finally:
        engine.store.close()


def _executor_environment(lane: str) -> dict[str, str]:
    """The environment of the detached executor.

    ``MAGNOLIA_AGENTD_PROJECTS`` is exactly the lane, so the executor admits
    no other project. ``PYTHONPATH`` holds the code tree, so the gate and a
    worker double can import.
    """

    environment = dict(os.environ)
    environment["MAGNOLIA_AGENTD_PROJECTS"] = lane
    parts = [item for item in (environment.get("PYTHONPATH") or "").split(os.pathsep) if item]
    environment["PYTHONPATH"] = os.pathsep.join([str(CODE_ROOT), *parts])
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _running(pid: int) -> bool:
    """Is the process alive? A process that ended and was not reaped is not."""

    try:
        body = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return body.rsplit(")", 1)[-1].split()[0] != "Z"


def _executor_pid(project: Path, work_item_id: str) -> int | None:
    """The pid of the executor of a Work Item, while that executor runs.

    The pid comes from the file that ``change run`` wrote. Another process
    can reuse a pid. So the command line must name the executor and the Work
    Item, or the pid is not taken for it.
    """

    pid_file = project / ".magnolia" / "front" / f"{work_item_id}.pid"
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return None
    executor_modules = (b"router_runner.agentd", b"router_runner.change_executor")
    if (
        any(module in command for module in executor_modules)
        and work_item_id.encode() in command
        and _running(pid)
    ):
        return pid
    return None


def change_run(lane: str, work_item_id: str, *, root: str | Path | None = None) -> dict[str, Any]:
    """Hand an approved change to the change executor (plan M5).

    The Work Item must be ``queued``, the state after the approval. When the
    lane executor holds the lane lock, the item is already queued for it and
    this returns at once. Otherwise a one-shot executor runs this one item:
    it writes its output to ``<P>/.magnolia/front/<WI>.log`` and its pid to the
    file beside it. This never waits for the job.
    """

    engine, project = open_agentd(root, lane)
    try:
        work_item = _change_item(engine, work_item_id)
        if work_item["state"] != WorkItemState.QUEUED:
            raise FrontError(
                f"the Work Item is {work_item['state']}, not queued; approve it first", 3
            )
        front_dir = project / ".magnolia" / "front"
        executor_log = front_dir / "executor.log"
        if not lock_is_free(project):
            return {
                "started": False,
                "queued": True,
                "executor": "lane",
                "log": str(executor_log),
            }
        log = front_dir / f"{work_item_id}.log"
        try:
            front_dir.mkdir(parents=True, exist_ok=True)
            with log.open("ab") as handle:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "router_runner.change_executor",
                        "--project-dir",
                        str(project),
                        "--work-item",
                        work_item_id,
                    ],
                    cwd=str(CODE_ROOT),
                    env=_executor_environment(lane),
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
            (front_dir / f"{work_item_id}.pid").write_text(f"{process.pid}\n", encoding="utf-8")
        except OSError as exc:
            raise FrontError(f"cannot start the job: {exc}", 5) from exc
        return {"started": True, "pid": process.pid, "log": str(log)}
    finally:
        engine.store.close()


def _receipt_of(engine: ControlEngine, work_item_id: str) -> dict | None:
    effect = engine.store.find_one(
        "effects", "work_item_id = ? AND kind = ?", (work_item_id, "campaign_run")
    )
    if not effect or not effect["receipt"]:
        return None
    try:
        return json.loads(effect["receipt"])
    except ValueError:
        return None


def _campaigns_of(project: Path, work_item_id: str, marker: str = RUN_MARKER) -> list[Path]:
    """The campaign directories of a Work Item that were completely made.

    A directory is not a campaign yet. The executor writes its state file
    last, so a directory counts only once ``control/campaign.json`` is there.
    """

    return [
        path
        for path in campaign_directories(project, work_item_id, marker)
        if (path / "control" / "campaign.json").is_file()
    ]


def change_status(
    lane: str, work_item_id: str, *, root: str | Path | None = None
) -> dict[str, Any]:
    """The Work Item, its campaign and its receipt (plan A.1)."""

    engine, project = open_agentd(root, lane)
    try:
        work_item = _change_item(engine, work_item_id)
        marker = _marker_for(work_item)
        made = campaign_directories(project.resolve(), work_item_id, marker)
        if len(made) > 1:
            raise FrontError(f"the Work Item has {len(made)} campaign directories", 5)
        campaign = None
        receipt = None
        if made:
            run_dir = made[0]
            if run_dir in _campaigns_of(project, work_item_id, marker):
                try:
                    state = json.loads(
                        (run_dir / "control" / "campaign.json").read_text(encoding="utf-8")
                    )
                except (OSError, ValueError) as exc:
                    raise FrontError(f"cannot read the campaign state: {exc}", 5) from exc
                campaign = {
                    "dir": str(run_dir),
                    "state": state["state"],
                    "stage": state["stage"],
                    "attempt": state["attempt"],
                }
                receipt = _receipt_of(engine, work_item_id)
            else:
                # The executor made the directory and did not finish the campaign (yet).
                starting = work_item["state"] not in _ENDED
                campaign = {
                    "dir": str(run_dir),
                    "state": "starting" if starting else "incomplete",
                    "stage": None,
                    "attempt": None,
                }
        return {
            "work_item": {
                "state": work_item["state"],
                "outcome": work_item["outcome"],
                "protocol": work_item["protocol"],
                "scope": work_item["scope"],
            },
            "campaign": campaign,
            "receipt": receipt,
            "report": (receipt or {}).get("report"),
            "patch": (receipt or {}).get("patch"),
        }
    finally:
        engine.store.close()


def _halt_campaign(run_dir: Path, reason: str, executor_pid: int | None) -> str:
    """End the campaign of a stopped Work Item. A human stop wins (plan P7).

    1. The campaign is asked to stop. The HALT file is written first. The
       executor sees it on its next pass, stops its own worker and writes its
       receipt. The state change can fail here, because the executor may hold
       the campaign lock for a moment. That is fine: the file is what counts.
    2. The executor gets a few seconds to end.
    3. An executor that still runs gets what ``magnolia-campaign halt`` does
       at once: its attempt processes are stopped the hard way. It writes no
       receipt then, which is why the gentle way comes first.
    4. The campaign must be terminal now that nobody holds it.
    """

    try:
        runner = build_runner(CampaignStore(run_dir), start_service=False).runner
        runner.request_stop(reason, stop_processes=False)
        if executor_pid is not None:
            _wait_for_end(executor_pid, _STOP_WAIT_SECONDS)
            if _running(executor_pid):
                runner.request_stop(f"{reason}; forced", stop_processes=True)
                _wait_for_end(executor_pid, _FORCE_WAIT_SECONDS)
                if _running(executor_pid):
                    raise FrontError(
                        f"the executor (pid {executor_pid}) did not stop", 5
                    )
        state, errors = runner.request_stop(reason, stop_processes=False)
    except CampaignError as exc:
        raise FrontError(f"cannot halt the campaign: {exc}", 5) from exc
    if errors:
        raise FrontError(f"the campaign did not halt cleanly: {errors}", 5)
    return state.state


def _wait_for_end(pid: int, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while _running(pid) and time.monotonic() < deadline:
        time.sleep(0.1)


def change_stop(lane: str, work_item_id: str, *, root: str | Path | None = None) -> dict[str, Any]:
    """Stop a change. A human stop wins (plan P7).

    First the Work Item is stopped, so no later step can start. Then the
    campaign is halted, if there is one. An executor that is still starting
    its campaign is given a moment to write its directory, so that the
    campaign is halted too.
    """

    engine, project = open_agentd(root, lane)
    try:
        work_item = _change_item(engine, work_item_id)
        was_running = work_item["state"] == WorkItemState.RUNNING
        try:
            engine.stop(work_item_id, operator())
        except RouterError as exc:
            raise FrontError(f"cannot stop: {exc}", 3) from exc
    finally:
        engine.store.close()
    marker = _marker_for(work_item)
    directories = _campaigns_of(project, work_item_id, marker)
    if not directories and was_running:
        # The executor may be between its start and the end of its first
        # write of the campaign. Give it a moment, so that its campaign is
        # halted too.
        deadline = time.monotonic() + _START_WAIT_SECONDS
        while time.monotonic() < deadline:
            directories = _campaigns_of(project, work_item_id, marker)
            if directories or _executor_pid(project, work_item_id) is None:
                break
            time.sleep(0.05)
    if not directories:
        # No campaign exists. An executor that is still alive was starting
        # one. After a human stop it must not start it now and run its worker.
        starting = _executor_pid(project, work_item_id)
        if starting is not None:
            _end_executor(starting)
        return {"work_item": "stopped", "campaign": None}
    return {
        "work_item": "stopped",
        "campaign": _halt_campaign(
            directories[0],
            f"stopped from the front by {operator()}",
            _executor_pid(project, work_item_id),
        ),
    }


def _end_executor(pid: int) -> None:
    """End an executor that was still starting its campaign when its Work Item
    was stopped.

    It has no campaign yet, so there is nothing to halt. It is asked to end,
    then made to end.
    """

    for received, seconds in (
        (signal.SIGTERM, _TERM_WAIT_SECONDS),
        (signal.SIGKILL, _KILL_WAIT_SECONDS),
    ):
        try:
            os.kill(pid, received)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + seconds
        while _running(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if not _running(pid):
            return
    raise FrontError(f"the executor (pid {pid}) did not end", 5)


def _report_text(work_item: dict, receipt: dict | None) -> str:
    """The talk event of plan A.8."""

    receipt = receipt or {}
    outcome = work_item["outcome"] or work_item["state"]
    lines = [f"Change job {work_item['work_item_id']} ended: {outcome}."]
    if outcome != "completed":
        reason = receipt.get("reason") or "; ".join(receipt.get("errors") or [])
        if reason:
            reason = str(reason)
            if len(reason) > _REASON_CHARS:
                # Keep both ends: the start names the cause, the end holds the gate output.
                reason = reason[:_REASON_CHARS // 2] + " ... " + reason[-_REASON_CHARS // 2:]
            lines.append(f"Reason: {reason}")
    lines += [
        f"Report: {receipt.get('report') or 'none'}",
        f"Patch: {receipt.get('patch') or 'none'}",
        f"Read the files that exist and tell {operator()} what you think.",
    ]
    return "\n".join(lines)


def _report_row(runtime: AlwaysOnRuntime, event_id: str) -> dict | None:
    return runtime.store.find_one(
        "ao_events",
        "lane = ? AND source_id = ? AND source_event_id = ?",
        (runtime.lane, REPORT_SOURCE, event_id),
    )


def change_report(
    lane: str, work_item_id: str, *, thread: str | None = None, root: str | Path | None = None
) -> dict[str, Any]:
    """Post the end of a change job into the talk thread (plan H7 and A.8).

    The event asks the lane agent to read the report and the patch, and to
    comment. There is one event per job: a second call writes nothing. The
    thread is the one the change came from, unless one is given.
    """

    engine, _project = open_agentd(root, lane)
    try:
        work_item = _change_item(engine, work_item_id)
        if work_item["state"] not in _ENDED:
            raise FrontError(
                f"the job has not ended; the Work Item is {work_item['state']}", 3
            )
        receipt = _receipt_of(engine, work_item_id)
        thread = thread or _payload(engine, work_item).get("thread_key")
        thread = thread or load_focus(root).get(lane)
    finally:
        engine.store.close()
    if not thread:
        raise FrontError("no thread for the report; pass --thread", 2)
    source_event_id = f"change-report:{work_item_id}"
    runtime, _project = open_runtime(root, lane)
    try:
        event_file = runtime.event_dir / f"{_safe(source_event_id)}.json"
        posted = False
        if _report_row(runtime, source_event_id) is None:
            if not event_file.exists():
                letter = {
                    "source_id": REPORT_SOURCE,
                    "source_event_id": source_event_id,
                    "thread_key": thread,
                    "text": _report_text(work_item, receipt),
                }
                _write_atomic(event_file, json.dumps(letter, indent=2) + "\n")
                posted = True
            for result in runtime.scan_letters():
                if result.get("letter") == event_file.name and result.get("error"):
                    raise FrontError(f"the report event was refused: {result['error']}", 3)
        row = _report_row(runtime, source_event_id)
        if row is None:
            raise FrontError(
                "the report event was not ingested; check the loop log of the lane", 5
            )
        talk_item = row.get("work_item_id")
        return {
            "posted": posted,
            "event_id": row["event_id"],
            "source_event_id": source_event_id,
            "event_file": str(event_file),
            "work_item": talk_item,
            "approval": _approval(runtime, talk_item) if talk_item else None,
        }
    finally:
        runtime.close()


def _change_command(args: argparse.Namespace) -> dict[str, Any]:
    if args.change == "submit":
        return change_submit(
            args.lane, args.request, thread=args.thread, source_event_id=args.source_event_id
        )
    if args.change == "approve":
        _require_terminal()
        return change_approve(args.lane, args.work_item, args.nonce)
    if args.change == "apply":
        return change_apply(args.lane, args.change_work_item)
    if args.change == "rollback":
        return change_rollback(args.lane, args.apply_work_item)
    if args.change == "run":
        return change_run(args.lane, args.work_item)
    if args.change == "status":
        return change_status(args.lane, args.work_item)
    if args.change == "stop":
        return change_stop(args.lane, args.work_item)
    return change_report(args.lane, args.work_item, thread=args.thread)


def digest_path(root: str | Path | None = None) -> Path:
    return front_home(root) / ".magnolia" / DIGEST_NAME


def _entry(
    *,
    entry_id: str,
    category: str,
    lane: str,
    work_item: str | None,
    run: str | None,
    thread: str | None,
    at: str | None,
    path: str | None,
    kind: str | None = None,
) -> dict[str, Any]:
    return {
        "id": entry_id,
        "category": category,
        "lane": lane,
        "thread": thread or "",
        "work_item": work_item or "",
        "run": run or "",
        "at": at or "",
        "path": path or "",
        "kind": kind or "",
    }


def _reply_path(runtime: AlwaysOnRuntime, row: dict[str, Any]) -> str:
    """Same fallback as _reply_payload: delivery file, else run reply_path."""
    path = row.get("destination")
    if path and Path(path).exists():
        return str(path)
    run = runtime.store.get(
        "ao_runs", "run_id", row.get("run_id") or ""
    ) or {}
    return str(run.get("reply_path") or path or "")


def _work_thread(
    runtime: AlwaysOnRuntime, work_item: dict[str, Any], run_id: str | None
) -> str:
    """Thread key for a work item. `work_items.thread_id` is empty for the
    first work item of a thread, so read the run or event key first."""
    if run_id:
        run = runtime.store.get("ao_runs", "run_id", run_id) or {}
        if run.get("thread_key"):
            return str(run["thread_key"])
    work_item_id = (work_item or {}).get("work_item_id")
    if work_item_id:
        for event in runtime.store.all(
            "ao_events",
            "work_item_id = ? ORDER BY created_at DESC",
            (work_item_id,),
        ):
            if event.get("thread_key"):
                return str(event["thread_key"])
    return str((work_item or {}).get("thread_id") or "")


def _lane_inbox_entries(
    root: str | Path | None, lane: str, seen: set[str]
) -> list[dict[str, Any]]:
    """Unread metadata for one lane. Bodies are never copied: the digest is a
    pointer list, the full reply stays in its file (untrusted content)."""
    runtime, _project = open_runtime(root, lane)
    entries: list[dict[str, Any]] = []
    try:
        rows = runtime.store.all(
            "ao_outbox",
            "lane = ? AND state IN ('pending','sent') ORDER BY created_at DESC",
            (lane,),
        )
        # A work item with ANY outbox row is already represented by that reply
        # (question/error/reply), whether the row is unread or already acked.
        # Using "unread only" made a waiting_human/failed item reappear as
        # [blocked] immediately after its reply was acked (P0-B5, 2026-12-07).
        covered_work_items = {
            row.get("work_item_id") for row in rows if row.get("work_item_id")
        }
        replies = 0
        for row in rows:
            message_id = row.get("message_id") or ""
            if not message_id or message_id in seen:
                continue
            if replies >= BOOTSTRAP_CAP:
                break  # cold seen file: show the newest page, not history
            replies += 1
            work_item = runtime.store.get(
                "work_items", "work_item_id", row.get("work_item_id") or ""
            ) or {}
            entries.append(
                _entry(
                    entry_id=message_id,
                    category="reply",
                    lane=lane,
                    work_item=row.get("work_item_id"),
                    run=row.get("run_id"),
                    thread=_work_thread(runtime, work_item, row.get("run_id")),
                    at=row.get("created_at"),
                    path=_reply_path(runtime, row),
                    kind=row.get("kind"),
                )
            )
        for approval in runtime.status().get("pending_approvals", []):
            entry_id = f"approval:{approval['work_item_id']}"
            if entry_id in seen:
                continue
            work_item = runtime.store.get(
                "work_items", "work_item_id", approval["work_item_id"]
            ) or {}
            entries.append(
                _entry(
                    entry_id=entry_id,
                    category="approval",
                    lane=lane,
                    work_item=approval["work_item_id"],
                    run=work_item.get("job_run_id"),
                    thread=_work_thread(
                        runtime, work_item, work_item.get("job_run_id")
                    ),
                    at=work_item.get("updated_at") or work_item.get("created_at"),
                    path=None,
                    kind="approval",
                )
            )
        blocked = runtime.store.all(
            "work_items",
            "project = ? AND state IN ('failed','waiting_human')",
            (lane,),
        )
        for work_item in blocked:
            work_item_id = work_item["work_item_id"]
            if work_item_id in covered_work_items:
                continue  # its reply/question/error already covers it
            stamp = work_item.get("updated_at") or work_item.get("created_at") or ""
            entry_id = f"blocked:{work_item_id}:{stamp}"
            if entry_id in seen:
                continue
            entries.append(
                _entry(
                    entry_id=entry_id,
                    category="blocked",
                    lane=lane,
                    work_item=work_item_id,
                    run=work_item.get("job_run_id"),
                    thread=_work_thread(
                        runtime, work_item, work_item.get("job_run_id")
                    ),
                    at=stamp,
                    path=None,
                    kind=work_item.get("state"),
                )
            )
    finally:
        runtime.close()
    return entries


def _collect_inbox(
    root: str | Path | None, lane: str | None = None
) -> list[dict[str, Any]]:
    if lane:
        names = [lane]
    else:
        names = [row["name"] for row in lanes(root)]
    entries: list[dict[str, Any]] = []
    for name in names:
        try:
            entries.extend(_lane_inbox_entries(root, name, _seen_ids(root, name)))
        except FrontError:
            if lane:
                raise  # an explicit lane that cannot be opened is an error
            continue  # discovered lane without always_on: nothing to report
    entries.sort(key=lambda row: row.get("at") or "", reverse=True)
    return entries


def _digest_text(entries: list[dict[str, Any]]) -> str:
    def build(limit: int) -> str:
        # No volatile timestamp: each entry carries its own `at=`. This keeps
        # the text stable when nothing changed, so the file (and its mtime)
        # is only rewritten on a real inbox change.
        lines = [
            "# Front inbox digest",
            f"unread: {len(entries)}",
            "",
        ]
        for row in entries[:limit]:
            lines.append(
                "- [{category}] lane={lane} id={id} thread={thread} "
                "work_item={work_item} run={run} at={at} path={path}".format(**row)
            )
        if len(entries) > limit:
            lines.append(f"- ... {len(entries) - limit} more (run: front inbox)")
        lines.append("")
        lines.append("ack: python3 -m router_runner.front inbox --ack <id>")
        return "\n".join(lines) + "\n"

    limit = min(DIGEST_MAX_LINES, len(entries))
    text = build(limit)
    while len(text.encode("utf-8")) > DIGEST_MAX_BYTES and limit > 1:
        limit -= 1
        text = build(limit)
    return text


def _refresh_digest_locked(root: str | Path | None = None) -> Path:
    """Caller holds `_inbox_lock`: collect + render + write/unlink is atomic
    against another lane's refresh (no empty snapshot deleting a newer file)."""
    path = digest_path(root)
    entries = _collect_inbox(root)
    if not entries:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return path
    text = _digest_text(entries)
    try:
        current = path.read_text(encoding="utf-8")
    except OSError:
        current = ""
    if current != text:
        _write_atomic(path, text)
    return path


def refresh_digest(root: str | Path | None = None) -> Path:
    """Deterministic metadata projection for magnolia-boot-context.ts.
    No reply prose. Empty inbox -> no file, so the next turn injects nothing."""
    with _inbox_lock(root):
        return _refresh_digest_locked(root)


def inbox(
    *,
    lane: str | None = None,
    ack: list[str] | None = None,
    ack_all: bool = False,
    root: str | Path | None = None,
) -> dict[str, Any]:
    """List unread completions/proposals/blocked items across lanes.
    Read-only by default: seen state changes only on an explicit ack."""
    ack = list(ack or [])
    entries = _collect_inbox(root, lane)
    live = {row["id"] for row in entries}
    acked: list[str] = []
    if ack_all or ack:
        todo = live if ack_all else ack
        unknown = [entry_id for entry_id in todo if entry_id not in live]
        if unknown:
            raise FrontError(
                "unknown inbox id(s): " + ", ".join(sorted(unknown)), 2
            )
        by_lane: dict[str, list[str]] = {}
        for row in entries:
            if row["id"] in todo:
                by_lane.setdefault(row["lane"], []).append(row["id"])
        with _inbox_lock(root):
            for name, ids in by_lane.items():
                for entry_id in ids:
                    _mark_seen_locked(root, name, entry_id)
            _refresh_digest_locked(root)  # same critical section as the ack
        acked = sorted(todo)
        entries = [row for row in entries if row["id"] not in todo]
    else:
        refresh_digest(root)
    return {
        "ok": True,
        "lane": lane or "",
        "unread": len(entries),
        "entries": entries,
        "acked": acked,
        "digest": str(digest_path(root)),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m router_runner.front")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("lanes")

    inbox_cmd = sub.add_parser("inbox")
    inbox_cmd.add_argument("--lane")
    inbox_cmd.add_argument("--ack", action="append", default=[], metavar="ID")
    inbox_cmd.add_argument(
        "--all", action="store_true", dest="ack_all", help="ack every listed item"
    )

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
    # Blocking is explicit for `wait`; only `say` defaults to no wait.
    wait_cmd.add_argument("--timeout", type=int, default=WAIT_EXPLICIT_DEFAULT)

    approve_cmd = sub.add_parser("approve")
    approve_cmd.add_argument("--lane", required=True)
    approve_cmd.add_argument("--work-item", required=True)
    approve_cmd.add_argument("--nonce", required=True)

    status_cmd = sub.add_parser("status")
    status_cmd.add_argument("--lane", required=True)

    close_cmd = sub.add_parser("close")
    close_cmd.add_argument("--lane")

    change = sub.add_parser("change")
    change_sub = change.add_subparsers(dest="change", required=True)

    submit = change_sub.add_parser("submit", help="validate a change request; ask for an approval")
    submit.add_argument("--lane", required=True)
    submit.add_argument("--thread")
    submit.add_argument("--request", required=True, type=Path)
    submit.add_argument("--source-event-id")

    approve_change = change_sub.add_parser("approve", help="approve a change; needs a terminal")
    approve_change.add_argument("--lane", required=True)
    approve_change.add_argument("--work-item", required=True)
    approve_change.add_argument("--nonce", required=True)

    apply_change = change_sub.add_parser(
        "apply", help="submit the apply of a completed change; ask for an approval"
    )
    apply_change.add_argument("--lane", required=True)
    apply_change.add_argument("--change-work-item", required=True)

    rollback_change = change_sub.add_parser(
        "rollback", help="submit the rollback of a completed apply; ask for an approval"
    )
    rollback_change.add_argument("--lane", required=True)
    rollback_change.add_argument("--apply-work-item", required=True)

    for name in ("run", "status", "stop", "report"):
        command = change_sub.add_parser(name)
        command.add_argument("--lane", required=True)
        command.add_argument("--work-item", required=True)
        if name == "report":
            command.add_argument("--thread")

    goal = sub.add_parser("goal", help="goal-mode human door")
    goal_sub = goal.add_subparsers(dest="goal_command", required=True)

    goal_start_cmd = goal_sub.add_parser("start", help="create the store and run Round 0")
    goal_start_cmd.add_argument("--lane", required=True)
    goal_start_cmd.add_argument("--goal", required=True, type=Path)
    goal_start_cmd.add_argument("--goal-id")
    goal_start_cmd.add_argument("--force", action="store_true")

    goal_status_cmd = goal_sub.add_parser("status", help="the goal summary")
    goal_status_cmd.add_argument("--lane", required=True)
    goal_status_cmd.add_argument("--goal-id", required=True)

    goal_approve_cmd = goal_sub.add_parser("approve", help="approve a step; needs a terminal")
    goal_approve_cmd.add_argument("--lane", required=True)
    goal_approve_cmd.add_argument("--goal-id", required=True)
    goal_approve_cmd.add_argument("--round", required=True, type=int)
    goal_approve_cmd.add_argument("--step", required=True, choices=("make", "apply", "rollback"))
    goal_approve_cmd.add_argument("--nonce", required=True)

    goal_reject_cmd = goal_sub.add_parser("reject", help="reject a step; the goal continues")
    goal_reject_cmd.add_argument("--lane", required=True)
    goal_reject_cmd.add_argument("--goal-id", required=True)
    goal_reject_cmd.add_argument("--round", required=True, type=int)
    goal_reject_cmd.add_argument("--step", choices=("make", "apply", "rollback"))
    goal_reject_cmd.add_argument("--reason", default="")

    for name in ("resume", "stop", "log"):
        command = goal_sub.add_parser(name)
        command.add_argument("--lane", required=True)
        command.add_argument("--goal-id", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "lanes":
            result: Any = {"lanes": lanes()}
        elif args.command == "inbox":
            result = inbox(
                lane=args.lane, ack=args.ack, ack_all=args.ack_all
            )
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
        elif args.command == "change":
            result = _change_command(args)
        elif args.command == "goal":
            from router_runner import front_goal

            try:
                result = front_goal.dispatch(args)
            except front_goal.GoalFrontError as exc:
                print(json.dumps({"error": str(exc), "code": exc.code}))
                print(str(exc), file=sys.stderr)
                return exc.code
        else:
            result = close(args.lane)
    except FrontError as exc:
        print(json.dumps({"error": str(exc), "code": exc.code}))
        print(str(exc), file=sys.stderr)
        return exc.code
    except Exception as exc:  # plan A.1: a failure of the tool itself is exit 5
        traceback.print_exc()
        print(json.dumps({"error": f"internal error: {exc}", "code": 5}))
        return 5
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
