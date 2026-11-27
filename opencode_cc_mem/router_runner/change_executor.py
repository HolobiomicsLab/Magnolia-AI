"""The change executor: one process per lane, one job at a time (plan M5).

The launcher starts it beside the always-on loops (kill switch
``MAGNOLIA_CHANGE_EXECUTOR=0``). It holds a lock on the lane, opens the control
engine **once**, and calls ``engine.execute()`` for every Work Item that is
``queued`` (approved, not started). A ``running`` Work Item whose owner is dead
is recovered at startup by ``engine.recover()``; the next ``execute()`` takes
the reconcile path and resumes the campaign. Nothing waits for a human here.

It does not copy the per-cycle ``get_engine()`` pattern of ``agentd.watch()``:
the store and the engine live as long as the process. The lock is a real
``flock`` on ``<P>/.magnolia/front/executor.lock``. A second executor for the
same lane exits at once (M5-2).

A one-shot mode is the bridge from the front: ``--work-item WI --once`` runs
one approved Work Item and exits. ``front change run`` starts it only when no
lane executor holds the lock. This replaces the detached ``agentd execute``
process of M3 with the same executor code.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .admission import AdmissionPolicy
from .agentd import operator
from .campaign_adapter import CompositeAdapter
from .engine import ControlEngine
from .job_service import FakeJobService
from .models import RouterError, WorkItemState
from .store import ControlStore

LOCK_NAME = "executor.lock"
PID_NAME = "executor.pid"
DEFAULT_INTERVAL = 2


def lock_path(project: str | Path) -> Path:
    return Path(project) / ".magnolia" / "front" / LOCK_NAME


def acquire_lock(project: str | Path):
    """Take the lane lock, or return ``None`` when another executor holds it.

    The returned file handle must stay open for the life of the process. The
    lock is released when the process exits, even after a ``SIGKILL``.
    """

    path = lock_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def lock_is_free(project: str | Path) -> bool:
    """True when no executor holds the lane lock. The probe releases at once."""

    handle = acquire_lock(project)
    if handle is None:
        return False
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()
    return True


def open_engine(project: str | Path) -> ControlEngine:
    """One control engine for the whole process. The store is not reopened."""

    project = Path(project).resolve()
    runs = project / "runs"
    engine = ControlEngine(
        ControlStore(project / ".magnolia" / "agentd.db"),
        AdmissionPolicy(
            allowed_senders=frozenset({operator()}),
            allowed_projects=frozenset({project.name}),
        ),
        CompositeAdapter(out_root=runs),
        job_service=FakeJobService(runs / "jobs"),
    )
    return engine


def pass_once(engine: ControlEngine, stop: threading.Event | None = None) -> dict[str, Any]:
    """Execute every queued Work Item, one at a time. Never two at once."""

    items = engine.store.all("work_items", "state = ?", (WorkItemState.QUEUED,))
    items.sort(key=lambda row: (str(row.get("created_at") or ""), row["work_item_id"]))
    ran: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for row in items:
        if stop is not None and stop.is_set():
            break
        work_item_id = row["work_item_id"]
        try:
            result = engine.execute(work_item_id)
        except RouterError as exc:
            errors.append({"work_item": work_item_id, "error": str(exc)})
            continue
        state = engine.store.get("work_items", "work_item_id", work_item_id) or {}
        ran.append(
            {
                "work_item": work_item_id,
                "state": state.get("state"),
                "outcome": state.get("outcome"),
                "reconciled": (result or {}).get("reconciled"),
            }
        )
    return {"scanned": len(items), "ran": ran, "errors": errors}


def run(
    project: str | Path,
    *,
    once: bool = False,
    work_item: str | None = None,
    interval: float = DEFAULT_INTERVAL,
) -> int:
    project = Path(project).resolve()
    if not project.is_dir():
        print(json.dumps({"error": f"project directory does not exist: {project}", "code": 2}))
        return 2
    lock = acquire_lock(project)
    if lock is None:
        print(
            json.dumps(
                {
                    "error": "another change executor already holds this lane",
                    "lane": project.name,
                    "code": 3,
                }
            )
        )
        return 3
    engine = open_engine(project)
    try:
        try:
            engine.recover()
        except RouterError as exc:
            # A live owner of another attempt: do not steal it. Queued work can
            # still run; the item with the live owner stays where it is.
            print(json.dumps({"recovered": False, "reason": str(exc)}))
        if work_item is not None:
            row = engine.store.get("work_items", "work_item_id", work_item)
            if row is None:
                print(json.dumps({"error": f"unknown work item: {work_item}", "code": 3}))
                return 3
            if row["state"] != WorkItemState.QUEUED:
                print(
                    json.dumps(
                        {
                            "work_item": work_item,
                            "state": row["state"],
                            "note": "not queued; nothing was started",
                        }
                    )
                )
                return 0
            try:
                result = engine.execute(work_item)
            except RouterError as exc:
                print(json.dumps({"work_item": work_item, "error": str(exc), "code": 3}))
                return 3
            print(json.dumps(result, indent=2, default=str))
            return 0

        stop = threading.Event()

        def _stop(signum, _frame):
            stop.set()

        for received in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(received, _stop)
        while not stop.is_set():
            summary = pass_once(engine, stop)
            if summary["ran"] or summary["errors"]:
                print(json.dumps(summary, default=str), flush=True)
            if once:
                break
            if stop.is_set():
                break
            time.sleep(max(0.05, interval))
        return 0
    finally:
        engine.store.close()
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        finally:
            lock.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", required=True, type=Path)
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    parser.add_argument("--once", action="store_true", help="one pass, then exit")
    parser.add_argument("--work-item", help="run only this approved Work Item, then exit")
    args = parser.parse_args(argv)
    return run(
        args.project_dir,
        once=args.once,
        work_item=args.work_item,
        interval=args.interval,
    )


if __name__ == "__main__":
    sys.exit(main())
