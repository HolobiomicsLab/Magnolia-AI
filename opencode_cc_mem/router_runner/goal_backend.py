"""G3: the goal backend over the existing front/task-pack change path.

The driver never runs a job, and it never approves one. The human door (G4)
approves the Work Item; the driver only starts an already-approved item:

- make  -> ``change submit`` of the bounded-change request;
- apply -> ``change apply`` of the completed make;
- rollback -> ``change rollback`` of the completed apply;
- start -> ``change run`` (the item must be ``queued`` already);
- status -> the engine Work Item state, mapped;
- usage -> tokens and cost from the receipt, wall time from the assignment rows;
- stop -> ``change stop`` (halts the campaign and the executor).

The front nonce is the same one the goal door shows. A restart re-reads a
pending nonce, but only a human approves with it.

The gateway is injectable: the tests use an in-memory fake, so no model runs
and no quota is spent.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Protocol

from router_runner import front
from router_runner.goal_driver import Approval, JobStatus, Usage
from router_runner.goal_schema import Goal, GoalError


class BackendError(GoalError):
    """A Work Item could not be created, started or read."""


TERMINAL_STATES = frozenset({"completed", "failed", "stopped", "ignored"})
STATUS_MAP = {
    "candidate": "queued",
    "authorized": "queued",
    "queued": "queued",
    "running": "running",
    "waiting_job": "running",
    # A bounded-change campaign does not pause for a human in the pilot: a
    # Work Item that does is a failed round, not an endless poll.
    "waiting_human": "failed",
    "completed": "completed",
    "failed": "failed",
    "stopped": "failed",
    "ignored": "failed",
}


def _front(call, *args, **kwargs):
    """Call a front function; a FrontError becomes a BackendError."""

    try:
        return call(*args, **kwargs)
    except front.FrontError as exc:
        raise BackendError(str(exc)) from exc


class Gateway(Protocol):
    """The front operations the backend needs, one call each."""

    def submit(
        self, lane: str, request_file: Path, *, source_event_id: str, root: Any
    ) -> Mapping[str, Any]: ...

    def approve(
        self, lane: str, work_item: str, nonce: str, *, root: Any
    ) -> Mapping[str, Any]: ...

    def run(self, lane: str, work_item: str, *, root: Any) -> Mapping[str, Any]: ...

    def status(self, lane: str, work_item: str, *, root: Any) -> Mapping[str, Any]: ...

    def stop(self, lane: str, work_item: str, *, root: Any) -> Mapping[str, Any]: ...

    def apply(
        self, lane: str, change_work_item: str, *, root: Any
    ) -> Mapping[str, Any]: ...

    def rollback(
        self, lane: str, apply_work_item: str, *, root: Any
    ) -> Mapping[str, Any]: ...

    def pending_nonce(self, lane: str, work_item: str, *, root: Any) -> str | None: ...


class FrontGateway:
    """The real gateway. Every method delegates to ``router_runner.front``."""

    def submit(self, lane, request_file, *, source_event_id, root):
        return _front(
            front.change_submit,
            lane,
            request_file,
            source_event_id=source_event_id,
            root=root,
        )

    def approve(self, lane, work_item, nonce, *, root):
        return _front(front.change_approve, lane, work_item, nonce, root=root)

    def run(self, lane, work_item, *, root):
        return _front(front.change_run, lane, work_item, root=root)

    def status(self, lane, work_item, *, root):
        engine, _project = front.open_agentd(root, lane)
        try:
            item = engine.store.get("work_items", "work_item_id", work_item)
            if item is None:
                raise BackendError(f"unknown Work Item: {work_item}")
            effect = engine.store.find_one(
                "effects", "work_item_id = ? AND kind = ?", (work_item, "campaign_run")
            )
            receipt = None
            if effect and effect.get("receipt"):
                try:
                    receipt = json.loads(effect["receipt"])
                except ValueError:
                    receipt = None
            return {
                "state": item["state"],
                "receipt": receipt,
                "error": _receipt_error(receipt),
                "wall_minutes": _attempt_minutes(engine, work_item),
            }
        finally:
            engine.store.close()

    def stop(self, lane, work_item, *, root):
        try:
            return front.change_stop(lane, work_item, root=root)
        except front.FrontError as exc:
            # Already terminal: there is nothing left to halt.
            answer = self.status(lane, work_item, root=root)
            if answer.get("state") in TERMINAL_STATES:
                return {"work_item": answer.get("state"), "campaign": None}
            raise BackendError(str(exc)) from exc

    def apply(self, lane, change_work_item, *, root):
        return _front(front.change_apply, lane, change_work_item, root=root)

    def rollback(self, lane, apply_work_item, *, root):
        return _front(front.change_rollback, lane, apply_work_item, root=root)

    def pending_nonce(self, lane, work_item, *, root):
        engine, _project = front.open_agentd(root, lane)
        try:
            row = engine.store.find_one(
                "approvals",
                "work_item_id = ? AND state = ?",
                (work_item, "pending"),
            )
            return row["nonce"] if row else None
        finally:
            engine.store.close()


def _receipt_error(receipt: Mapping[str, Any] | None) -> str | None:
    if not isinstance(receipt, Mapping):
        return None
    reason = receipt.get("reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    errors = receipt.get("errors")
    if isinstance(errors, list) and errors:
        return "; ".join(str(item) for item in errors)
    return None


def _attempt_minutes(engine: Any, work_item: str) -> float:
    """The wall minutes of the finished attempts, from the engine rows."""

    total = 0.0
    for row in engine.store.all("assignments", "work_item_id = ?", (work_item,)):
        start = row.get("created_at")
        end = row.get("ended_at")
        if not start or not end:
            continue
        try:
            seconds = (
                datetime.fromisoformat(end) - datetime.fromisoformat(start)
            ).total_seconds()
        except ValueError:
            continue
        total += max(0.0, seconds / 60.0)
    return round(total, 6)


def _usage_from_receipt(receipt: Mapping[str, Any] | None) -> Usage:
    """The tokens and cost the worker reported, summed over the categories."""

    if not isinstance(receipt, Mapping):
        return Usage()
    usage = receipt.get("usage")
    if not isinstance(usage, Mapping):
        return Usage()
    tokens = int(
        sum(
            float(usage.get(key, 0.0) or 0.0)
            for key in (
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "cache_read_tokens",
                "cache_write_tokens",
            )
        )
    )
    cost = float(usage.get("cost_usd", 0.0) or 0.0)
    return Usage(tokens=tokens, cost_usd=cost)


class FrontChangeBackend:
    """GoalBackend over the front. Idempotent per (round, step)."""

    def __init__(
        self,
        project: str | Path,
        *,
        lane: str | None = None,
        gateway: Gateway | None = None,
        root: Any = None,
        store_root: str | Path | None = None,
    ):
        self.project = Path(project)
        self.lane = lane or self.project.name
        self.gateway = gateway or FrontGateway()
        self.root = root
        self.store_root = (
            Path(store_root)
            if store_root is not None
            else _default_store_root(self.project)
        )
        self._nonces: dict[str, str] = {}

    # -- the human door -------------------------------------------------

    def approve_work_item(self, work_item: str, nonce: str | None = None) -> None:
        """Approve one Work Item with the front nonce.

        This is the human action. The driver must never call it as part of
        ``start``: G1 says no job without an approval, and the engine's
        ``queued`` state is the barrier that enforces it.
        """

        answer = self.gateway.status(self.lane, work_item, root=self.root)
        state = str(answer.get("state"))
        if state in {"queued", "running", "completed"}:
            return  # already approved (or finished): idempotent
        if state != "candidate":
            raise BackendError(f"the Work Item is {state}; it cannot be approved")
        token = (
            nonce
            or self._nonces.get(work_item)
            or self.gateway.pending_nonce(self.lane, work_item, root=self.root)
        )
        if not token:
            raise BackendError(f"no pending approval for {work_item}")
        self.gateway.approve(self.lane, work_item, token, root=self.root)
        self._nonces[work_item] = token

    # -- creation -------------------------------------------------------

    def _item_map(self) -> dict[str, dict[str, Any]]:
        path = self.store_root / "backend" / "work-items.json"
        if not path.is_file():
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def _remember(self, round_no: int, step: str, answer: Mapping[str, Any]) -> None:
        path = self.store_root / "backend" / "work-items.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        value = self._item_map()
        value[f"{round_no}:{step}"] = {
            "work_item": answer["work_item"],
            "nonce": answer.get("nonce"),
            "content_hash": answer.get("content_hash"),
        }
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(path)

    def _terminal(self, work_item: str) -> bool:
        try:
            answer = self.gateway.status(self.lane, work_item, root=self.root)
        except Exception:
            return True  # unknown: never reuse it
        return str(answer.get("state")) in TERMINAL_STATES

    def _stored_approval(self, round_no: int, step: str) -> Approval | None:
        stored = self._item_map().get(f"{round_no}:{step}")
        if not stored:
            return None
        work_item = stored.get("work_item")
        nonce = stored.get("nonce")
        if not isinstance(work_item, str) or not isinstance(nonce, str):
            return None
        if self._terminal(work_item):
            # A retried step (a rollback after a mismatch) needs a new item.
            return None
        self._nonces[work_item] = nonce
        return Approval(
            work_item=work_item,
            nonce=nonce,
            content_hash=str(stored.get("content_hash") or ""),
            step=step,
        )

    def _approval(
        self, round_no: int, step: str, answer: Mapping[str, Any]
    ) -> Approval:
        work_item = answer.get("work_item")
        nonce = answer.get("nonce")
        if not isinstance(work_item, str) or not work_item:
            raise BackendError("the front returned no Work Item")
        if not isinstance(nonce, str) or not nonce:
            raise BackendError("the front returned no approval nonce")
        self._nonces[work_item] = nonce
        self._remember(round_no, step, answer)
        content_hash = answer.get("content_hash")
        return Approval(
            work_item=work_item,
            nonce=nonce,
            content_hash=str(content_hash or ""),
            step=step,
        )

    def _request_file(
        self, round_no: int, step: str, request: Mapping[str, Any]
    ) -> Path:
        path = self.store_root / "rounds" / str(round_no) / f"{step}-request.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(request, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return path

    def create_make(
        self, goal: Goal, proposal: Mapping[str, Any], round_no: int
    ) -> Approval:
        stored = self._stored_approval(round_no, "make")
        if stored is not None:
            return stored
        request = proposal.get("request") if isinstance(proposal, Mapping) else None
        if not isinstance(request, Mapping):
            raise BackendError("the proposal holds no request object")
        path = self._request_file(round_no, "make", request)
        answer = self.gateway.submit(
            self.lane,
            path,
            source_event_id=f"goal:{self.store_root.name}:{round_no}:make",
            root=self.root,
        )
        return self._approval(round_no, "make", answer)

    def create_apply(
        self,
        goal: Goal,
        make: Approval,
        patch_sha256: str | None,
        round_no: int,
    ) -> Approval:
        stored = self._stored_approval(round_no, "apply")
        if stored is not None:
            return stored
        answer = self.gateway.apply(self.lane, make.work_item, root=self.root)
        returned = answer.get("patch_sha256")
        if patch_sha256 and returned and patch_sha256 != returned:
            raise BackendError(
                "the apply covers a different patch: " f"{returned} != {patch_sha256}"
            )
        return self._approval(round_no, "apply", answer)

    def create_rollback(self, goal: Goal, apply: Approval, round_no: int) -> Approval:
        stored = self._stored_approval(round_no, "rollback")
        if stored is not None:
            return stored
        answer = self.gateway.rollback(self.lane, apply.work_item, root=self.root)
        return self._approval(round_no, "rollback", answer)

    # -- the job --------------------------------------------------------

    def start(self, work_item: str) -> None:
        """Start an already-approved Work Item. It never approves one."""

        answer = self.gateway.status(self.lane, work_item, root=self.root)
        state = str(answer.get("state"))
        if state in {"running", "completed"}:
            return
        if state in {"candidate", "authorized"}:
            raise BackendError(
                "the Work Item is not queued; the human must approve it first"
            )
        self.gateway.run(self.lane, work_item, root=self.root)

    def status(self, work_item: str) -> JobStatus:
        answer = self.gateway.status(self.lane, work_item, root=self.root)
        state = STATUS_MAP.get(str(answer.get("state")), "failed")
        receipt = answer.get("receipt")
        patch = receipt.get("patch_sha256") if isinstance(receipt, Mapping) else None
        return JobStatus(
            state=state,
            outcome=str(answer.get("state") or ""),
            patch_sha256=patch if isinstance(patch, str) else None,
            error=answer.get("error") if state == "failed" else None,
        )

    def stop(self, work_item: str) -> None:
        self.gateway.stop(self.lane, work_item, root=self.root)

    def usage(self, work_item: str) -> Usage:
        answer = self.gateway.status(self.lane, work_item, root=self.root)
        usage = _usage_from_receipt(
            answer.get("receipt") if isinstance(answer, Mapping) else None
        )
        wall = (
            float(answer.get("wall_minutes") or 0.0)
            if isinstance(answer, Mapping)
            else 0.0
        )
        return Usage(tokens=usage.tokens, cost_usd=usage.cost_usd, wall_minutes=wall)


def _default_store_root(project: Path) -> Path:
    goal_id = os.environ.get("MAGNOLIA_GOAL_ID", "").strip()
    if not goal_id:
        raise BackendError(
            "MAGNOLIA_GOAL_ID is not set; the goal backend cannot find its store"
        )
    return Path(project) / ".magnolia" / "goals" / goal_id


def build_backend(project: str | Path) -> FrontChangeBackend:
    # The spawn passes --root through this variable; a plain call uses the
    # default code root.
    root = os.environ.get("MAGNOLIA_GOAL_ROOT") or None
    return FrontChangeBackend(project, root=root)
