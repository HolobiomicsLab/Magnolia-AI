"""G3: the goal backend over the existing front/task-pack change path.

The driver never runs a job. It asks a ``GoalBackend`` to create, approve and
start a Work Item, then polls it. This module implements that contract with
the depth-3b front (``router_runner.front``):

- make  -> ``change submit`` of the bounded-change request;
- apply -> ``change apply`` of the completed make;
- rollback -> ``change rollback`` of the completed apply.

The front's nonce is the same one the human approves in the goal door, so a
restart can re-read it from the engine when the in-memory map is empty.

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


STATUS_MAP = {
    "candidate": "queued",
    "authorized": "queued",
    "queued": "queued",
    "running": "running",
    "waiting_human": "running",
    "waiting_job": "running",
    "completed": "completed",
    "failed": "failed",
    "stopped": "failed",
    "ignored": "failed",
}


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
        return front.change_submit(
            lane, request_file, source_event_id=source_event_id, root=root
        )

    def approve(self, lane, work_item, nonce, *, root):
        return front.change_approve(lane, work_item, nonce, root=root)

    def run(self, lane, work_item, *, root):
        return front.change_run(lane, work_item, root=root)

    def status(self, lane, work_item, *, root):
        engine, _project = front.open_agentd(root, lane)
        try:
            item = engine.store.get("work_items", "work_item_id", work_item)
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
                "error": item.get("state_reason") or item.get("error"),
                "wall_minutes": _attempt_minutes(engine, work_item),
            }
        finally:
            engine.store.close()

    def stop(self, lane, work_item, *, root):
        engine, _project = front.open_agentd(root, lane)
        try:
            return engine.stop(work_item, by="goal")
        finally:
            engine.store.close()

    def apply(self, lane, change_work_item, *, root):
        return front.change_apply(lane, change_work_item, root=root)

    def rollback(self, lane, apply_work_item, *, root):
        return front.change_rollback(lane, apply_work_item, root=root)

    def pending_nonce(self, lane, work_item, *, root):
        engine, _project = front.open_agentd(root, lane)
        try:
            row = engine.store.find_one("approvals", "work_item_id = ?", (work_item,))
            return row["nonce"] if row else None
        finally:
            engine.store.close()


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
        path.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def _stored_approval(self, round_no: int, step: str) -> Approval | None:
        stored = self._item_map().get(f"{round_no}:{step}")
        if not stored:
            return None
        work_item = stored.get("work_item")
        nonce = stored.get("nonce")
        if not isinstance(work_item, str) or not isinstance(nonce, str):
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
        return self._approval(round_no, "apply", answer)

    def create_rollback(self, goal: Goal, apply: Approval, round_no: int) -> Approval:
        stored = self._stored_approval(round_no, "rollback")
        if stored is not None:
            return stored
        answer = self.gateway.rollback(self.lane, apply.work_item, root=self.root)
        return self._approval(round_no, "rollback", answer)

    # -- the job --------------------------------------------------------

    def _nonce(self, work_item: str) -> str:
        nonce = self._nonces.get(work_item)
        if nonce:
            return nonce
        nonce = self.gateway.pending_nonce(self.lane, work_item, root=self.root)
        if not nonce:
            raise BackendError(
                f"no approval nonce for {work_item}; it may be approved already"
            )
        self._nonces[work_item] = nonce
        return nonce

    def start(self, work_item: str) -> None:
        nonce = self._nonce(work_item)
        self.gateway.approve(self.lane, work_item, nonce, root=self.root)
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
    return FrontChangeBackend(project)
