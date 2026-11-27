"""Task packs: real, executable stages the always-on system can run.

A task pack is a pre-registered narrow execution interface — never arbitrary
shell. The core knows a pack only by its id, kind, protocol hash and adapter;
manifests live in router_runner/taskpacks/ and are loaded by taskpack_registry.py.

PROVISIONAL: the registry shape is subject to change.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

from campaign_runner.factory import BuiltRunner, build_runner
from campaign_runner.security import redact_secrets
from campaign_runner.state import CampaignState, CampaignStore, StateError

from .apply_change import (
    APPLY_PROTOCOL,
    APPLY_RECEIPT,
    APPLY_REQUEST,
    APPLY_RUN_MARKER,
    APPLY_STAGE,
    CONFIRM_APPLY_STAGE,
    CONFIRM_ROLLBACK_STAGE,
    ROLLBACK_RECEIPT,
    ROLLBACK_STAGE,
    ApplyError,
    ApplyRequest,
    apply_scope,
    find_apply_campaign,
    find_make_campaign,
    load_apply_plan,
    load_apply_request,
    render_apply,
    write_apply_context,
)
from .bounded_change import (
    CONFIRM_STAGE,
    MAKE_STAGE,
    Rendered,
    RenderError,
    latest_thread_reply,
    load_pack,
    render,
    stage_inputs,
)
from .change_request import ChangeRequest, ChangeRequestError
from .change_tools import PATCH, PLAN
from .models import RouterError, WorkSpec
from .taskpack_registry import TaskPackManifest, default_registry

DREAMING_PROTOCOL = "memory-dreaming-v0.1"
DEFAULT_OUT_ROOT = Path("/tmp/agentd-runs")
REPO_ROOT = Path(__file__).resolve().parents[1]


def task_pack_hash(name: str) -> str:
    """Bind the protocol to the exact content of its protocol file."""
    pack = default_registry().get(name)
    if pack is None:
        raise RouterError(f"unknown task pack: {name}")
    return pack.protocol_hash


def _load_dreaming():
    """Import the memory-server dreaming module.

    compchem_memory is a separate uv project under mcp-servers/; when it is not
    already importable (e.g. the router test suite), add its src/ to sys.path.
    """
    try:
        from compchem_memory import dreaming
        return dreaming
    except ImportError:
        src = REPO_ROOT / "mcp-servers" / "compchem-memory" / "src"
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from compchem_memory import dreaming
        return dreaming


def _result_from_record(work_item: dict, mandate: dict, out_dir: Path) -> dict:
    record = json.loads((out_dir / "run-record.json").read_text())
    candidate_file = out_dir / "ranked_candidates.csv"
    return {
        "run_id": out_dir.name,
        "protocol": work_item["protocol"],
        "protocol_hash": task_pack_hash(work_item["protocol"]),
        "outcome": "completed" if all(record["acceptance"].values()) else "failed",
        "gate_report": {
            "acceptance": record["acceptance"],
            "calibration_passed": record["stages"]["calibrate"]["passed"],
            "note": record["stages"]["calibrate"]["note"],
        },
        "receipt": {
            "work_item_id": work_item["work_item_id"],
            "mandate_id": mandate["mandate_id"],
            "run_id": out_dir.name,
            "scope": mandate["scope"],
            "selected": record["stages"]["rank"]["selected"],
            "generator_shares": record["stages"]["rank"]["generator_shares"],
        },
        "candidate_file": str(candidate_file),
    }


def _result_from_dreaming_record(work_item: dict, mandate: dict, out_dir: Path) -> dict:
    record = json.loads((out_dir / "run-record.json").read_text())
    summary = record["summary"]
    acceptance = summary["acceptance"]
    verdicts = summary["verdicts"]
    return {
        "run_id": out_dir.name,
        "protocol": work_item["protocol"],
        "protocol_hash": task_pack_hash(work_item["protocol"]),
        "outcome": "completed" if all(acceptance.values()) else "failed",
        "gate_report": {
            "acceptance": acceptance,
            "checked": summary["checked"],
            "verdicts": verdicts,
            "applied": summary["applied"],
        },
        "receipt": {
            "work_item_id": work_item["work_item_id"],
            "mandate_id": mandate["mandate_id"],
            "run_id": out_dir.name,
            "scope": mandate["scope"],
            "checked": summary["checked"],
            "confirmed": verdicts.get("confirmed", 0),
            "stale": verdicts.get("stale", 0),
            "corrected": verdicts.get("wrong", 0),
            "unverifiable": verdicts.get("unverifiable", 0),
            "mutations": summary["applied"],
            "proposal_path": summary["proposal_path"],
            "log_path": summary["log_path"],
        },
        "candidate_file": str(out_dir / "dreaming-report.md"),
    }


def run_dreaming(
    work_item: dict, mandate: dict, out_root: Path | None = None, attempt: int = 1,
    protocol_file: Path | None = None,
) -> dict:
    """Execute one bounded dreaming pass against the project memory store.

    The project directory is resolved from out_root (out_root = <project>/runs),
    and the pass fails closed when that directory has no .magnolia store — a
    dreaming run must never create or guess a memory store.
    """
    if protocol_file is None:
        pack = default_registry().get(work_item["protocol"])
        if pack is None or pack.manifest.protocol_file is None:
            raise RouterError("dreaming requires the protocol file of its task-pack manifest")
        protocol_file = pack.manifest.protocol_file
    out_root = Path(out_root) if out_root else DEFAULT_OUT_ROOT
    out_dir = out_root / work_item["work_item_id"] / f"attempt-{attempt}"
    out_dir.mkdir(parents=True, exist_ok=True)

    project_dir = Path(out_root).parent
    if not (project_dir / ".magnolia").is_dir():
        raise RouterError(
            f"dreaming requires a project directory containing .magnolia; got {project_dir}"
        )

    dreaming = _load_dreaming()
    config = dreaming.DreamingConfig.from_protocol(json.loads(Path(protocol_file).read_text()))
    summary = dreaming.run_dreaming(project_dir, config=config)

    (out_dir / "run-record.json").write_text(
        json.dumps({"summary": summary, "protocol": DREAMING_PROTOCOL}, indent=2)
    )
    (out_dir / "dreaming-report.md").write_text(dreaming.render_dreaming_report(summary))
    return _result_from_dreaming_record(work_item, mandate, out_dir)


def run_dreaming_reconcile(
    work_item: dict, mandate: dict, attempt: int, out_root: Path | None = None,
) -> dict | None:
    """Finalize from an existing run record; never re-execute a finished pass."""
    out_root = Path(out_root) if out_root else DEFAULT_OUT_ROOT
    out_dir = out_root / work_item["work_item_id"] / f"attempt-{attempt}"
    if not (out_dir / "run-record.json").exists():
        return None
    return _result_from_dreaming_record(work_item, mandate, out_dir)


class DemoTaskPack:
    """A generic task pack with a real run/reconcile path and no project."""

    def __init__(self, manifest: TaskPackManifest) -> None:
        self.manifest = manifest

    def run(
        self, work_item: dict, mandate: dict, out_root: Path | None, attempt: int = 1,
    ) -> dict:
        out_root = Path(out_root) if out_root else DEFAULT_OUT_ROOT
        out_dir = out_root / work_item["work_item_id"] / f"attempt-{attempt}"
        out_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "acceptance": {"demo_completed": True},
            "stages": {
                "calibrate": {"passed": True, "note": "demo"},
                "rank": {"selected": 3, "generator_shares": {"demo": 1.0}},
            },
        }
        (out_dir / "run-record.json").write_text(json.dumps(record, indent=2))
        (out_dir / "ranked_candidates.csv").write_text(
            "id,score\ndemo-1,1\ndemo-2,2\ndemo-3,3\n"
        )
        return _result_from_record(work_item, mandate, out_dir)

    def reconcile(
        self, work_item: dict, mandate: dict, attempt: int, out_root: Path | None,
    ) -> dict | None:
        out_root = Path(out_root) if out_root else DEFAULT_OUT_ROOT
        out_dir = out_root / work_item["work_item_id"] / f"attempt-{attempt}"
        if not (out_dir / "run-record.json").exists():
            return None
        return _result_from_record(work_item, mandate, out_dir)


class DreamingTaskPack:
    def __init__(self, manifest: TaskPackManifest) -> None:
        self.manifest = manifest

    def run(
        self, work_item: dict, mandate: dict, out_root: Path | None, attempt: int = 1,
    ) -> dict:
        return run_dreaming(
            work_item, mandate, out_root, attempt=attempt, protocol_file=self.manifest.protocol_file,
        )

    def reconcile(
        self, work_item: dict, mandate: dict, attempt: int, out_root: Path | None,
    ) -> dict | None:
        return run_dreaming_reconcile(work_item, mandate, attempt, out_root)


def run_task_pack(
    name: str, work_item: dict, mandate: dict, out_root: Path | None = None, attempt: int = 1,
) -> dict:
    pack = default_registry().get(name)
    if pack is None:
        raise RouterError(f"unknown task pack: {name}")
    if pack.adapter is None:
        raise RouterError(f"task pack is retired: {name}")
    return pack.adapter.run(work_item, mandate, out_root, attempt=attempt)


def reconcile_task_pack(
    name: str, work_item: dict, mandate: dict, attempt: int, out_root: Path | None = None,
) -> dict | None:
    pack = default_registry().get(name)
    if pack is None:
        raise RouterError(f"unknown task pack: {name}")
    if pack.adapter is None:
        raise RouterError(f"task pack is retired: {name}")
    return pack.adapter.reconcile(work_item, mandate, attempt, out_root)


# --------------------------------------------------------------------------
# bounded change (plan M3): one approved patch, proved by a gate
# --------------------------------------------------------------------------

BOUNDED_CHANGE_PROTOCOL = "bounded-change-v0.1"
RUN_MARKER = "_bounded-change_"
WORKER_DOUBLE_ENV = "MAGNOLIA_CHANGE_WORKER_FACTORY"
REVIEW = "needs human review"
_SCOPE_FIELDS = (
    "bundle_sha256",
    "campaign_protocol_sha256",
    "targets_sha256",
    "targets",
    "verify",
    "thread_context_sha256",
)
_TERMINAL = frozenset({"completed", "failed", "halted"})
_MAX_PASSES = 360
_BUSY_RETRIES = 5
_WORK_ITEM_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def parse_scope(scope: str) -> dict[str, str]:
    """The fields of a scope string of plan A.2, as a dict."""

    kind, _separator, rest = scope.partition("; ")
    fields = {"kind": kind}
    for item in rest.split("; "):
        key, _separator, value = item.partition("=")
        fields[key] = value
    return fields


def worker_double_from_environment() -> Any:
    """A test double for the worker, named by ``WORKER_DOUBLE_ENV``.

    The value is ``module:callable``. The callable takes ``(model, timeout)``
    and returns an object with the ``run`` method of a worker executor. Like
    the fake job back end, it needs ``MAGNOLIA_TESTING=1``: a real run never
    uses it. It exists for tests that start the real executor process.
    """

    named = os.environ.get(WORKER_DOUBLE_ENV)
    if not named:
        return None
    if os.environ.get("MAGNOLIA_TESTING") != "1":
        raise RouterError("a worker double requires MAGNOLIA_TESTING=1")
    module_name, _separator, attribute = named.partition(":")
    try:
        factory = getattr(importlib.import_module(module_name), attribute)
    except (ImportError, AttributeError) as exc:
        raise RouterError(f"cannot import the worker double {named}: {exc}") from exc
    if not callable(factory):
        raise RouterError(f"the worker double {named} is not callable")
    return factory


def project_of(out_root: str | Path | None, project_name: str) -> Path:
    """The project directory of a bounded change. It is never guessed."""

    if not out_root:
        raise RouterError("a bounded change needs out_root = <project>/runs")
    runs = Path(out_root)
    project = runs.parent
    if runs.name != "runs" or project.name != project_name or not project.is_dir():
        raise RouterError(
            f"out_root is not the runs folder of project '{project_name}': {runs}"
        )
    return project.resolve()


def campaign_directories(
    project: Path, work_item_id: str, marker: str = RUN_MARKER
) -> list[Path]:
    """Every campaign directory of one Work Item. There is at most one."""

    if not _WORK_ITEM_ID.match(work_item_id):
        raise RouterError(f"invalid work item id: {work_item_id!r}")
    return sorted(
        path
        for path in (project / "runs").glob(f"*{marker}{work_item_id}")
        if path.is_dir()
    )


def stored_request(work_item: Mapping[str, Any], project: Path) -> ChangeRequest:
    """The request that was admitted with the Work Item, checked again."""

    trigger = work_item.get("trigger")
    if not isinstance(trigger, Mapping):
        raise RouterError("the Work Item carries no trigger; the request cannot be read")
    try:
        payload = json.loads(trigger["payload"])
        request = ChangeRequest.from_dict(payload["request"], project)
    except (KeyError, TypeError, ValueError) as exc:
        raise RouterError(f"the stored request is not valid: {exc}") from exc
    return request


def stored_thread(work_item: Mapping[str, Any]) -> str | None:
    """The talk thread whose last reply went into the brief, if there was one."""

    trigger = work_item.get("trigger")
    payload = json.loads(trigger["payload"]) if isinstance(trigger, Mapping) else {}
    thread_key = payload.get("thread_key") if isinstance(payload, Mapping) else None
    if thread_key is None:
        return None
    if not isinstance(thread_key, str) or not thread_key.strip():
        raise RouterError("the stored thread_key is not a thread name")
    return thread_key


def rendered_for(work_item: Mapping[str, Any], mandate: Mapping[str, Any], project: Path) -> Rendered:
    """Render the campaign again and refuse when it is not the approved one.

    This is plan P3: the approval covers the exact campaign. The scope string
    holds the hashes of everything the worker reads. A request, a target or a
    thread reply that changed after the approval stops the job here, before a
    campaign directory exists.
    """

    work_item_id = work_item["work_item_id"]
    request = stored_request(work_item, project)
    thread_key = stored_thread(work_item)
    try:
        context = latest_thread_reply(project, thread_key) if thread_key else None
        rendered = render(request, project, work_item_id, thread_context=context)
    except (RenderError, ChangeRequestError) as exc:
        raise RouterError(f"the campaign cannot be rendered again: {exc}") from exc
    approved = str(mandate["scope"])
    if rendered.scope == approved:
        return rendered
    was, now = parse_scope(approved), parse_scope(rendered.scope)
    differs = [name for name in _SCOPE_FIELDS if was.get(name) != now.get(name)]
    raise RouterError(
        "the approved scope does not match the campaign rendered from the stored "
        f"request (differs: {', '.join(differs) or 'kind'}); submit again and approve again"
    )


def approval_note(work_item: Mapping[str, Any], mandate: Mapping[str, Any]) -> str:
    """The text that ties a campaign approval to the Work Item approval."""

    spec = WorkSpec(
        project=work_item["project"],
        protocol=work_item["protocol"],
        scope=work_item["scope"],
        budget=work_item["budget"],
    )
    return (
        f"work item {work_item['work_item_id']}, "
        f"mandate {mandate['mandate_id']}, approval {spec.content_hash()}"
    )


def _last_reason(store: CampaignStore) -> str:
    events = store.read_events()
    return str(events[-1].get("reason", "")) if events else "no journal event"


def _halt(store: CampaignStore, reason: str) -> CampaignState:
    try:
        return store.halt(reason)
    except StateError:
        # The campaign became terminal on its way here (a stop, a budget).
        return store.load()


def drive(
    store: CampaignStore,
    built: BuiltRunner,
    approver: str,
    note: str,
    *,
    fresh: bool,
    confirm_stage: str = CONFIRM_STAGE,
) -> CampaignState:
    """Advance the campaign to its end. Nothing waits for a human.

    ``fresh`` is a new run: the human stage ``confirm_request`` (or
    ``confirm_apply`` for the apply pack) is passed with the Work Item
    approval. Any other wait for a human halts the campaign with
    ``needs human review``. Without ``fresh`` (after a crash) the supervisor
    gets one pass and the campaign must end there.
    """

    busy_seen = 0
    confirmed = False
    protocol = store.verify_protocol()
    has_job = any(stage.type == "job" for stage in protocol.stages)
    poll_seconds = 0.0
    if has_job:
        try:
            poll_seconds = float(load_pack().get("job_poll_seconds", 10))
        except (OSError, ValueError, TypeError):
            poll_seconds = 10.0
    for _pass in range(_MAX_PASSES):
        outcome = built.runner.run_once()
        state = outcome["state"]
        name = state["state"]
        if name in _TERMINAL:
            return store.load()
        if any(action.startswith("busy:") for action in outcome["actions"]):
            busy_seen += 1
            if busy_seen >= _BUSY_RETRIES:
                raise RouterError(
                    "the campaign is locked by another process; "
                    "nothing was halted and nothing was duplicated"
                )
            time.sleep(0.5)
            continue
        if name == "waiting_human":
            if fresh and state["stage"] == confirm_stage and not confirmed:
                store.approve(approver, f"covered by the Work Item approval: {note}")
                confirmed = True
                continue
            return _halt(store, f"{REVIEW}: {_last_reason(store)}")
        if name == "paused":
            return _halt(store, f"{REVIEW}: the campaign is paused")
        if name == "waiting_job":
            # A long job is not a reason to halt, also after a restart. Wait
            # for the next poll; the job stage timeout cancels a stuck job.
            if poll_seconds > 0:
                time.sleep(poll_seconds)
            continue
        if not fresh:
            return _halt(
                store,
                f"{REVIEW}: the executor stopped while the campaign was "
                f"{name} at stage {state['stage']}",
            )
    return _halt(store, f"{REVIEW}: the campaign did not reach a terminal state")


def _stage_report(run_dir: Path, stage: str = MAKE_STAGE) -> dict[str, Any]:
    """What a stage did, from the receipt of its last attempt."""

    folder = run_dir / "attempts" / stage
    receipts = sorted(folder.glob("*/receipt.json")) if folder.is_dir() else []
    if not receipts:
        return {"id": stage, "status": "not_run", "gate_exit": None, "errors": []}
    try:
        data = json.loads(receipts[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"id": stage, "status": "unknown", "gate_exit": None, "errors": []}
    gate = data.get("gate") if isinstance(data.get("gate"), dict) else {}
    errors = data.get("errors") if isinstance(data.get("errors"), list) else []
    return {
        "id": stage,
        "status": "passed" if data.get("status") == "passed" else "failed",
        "gate_exit": gate.get("exit_code"),
        "errors": [str(item) for item in errors],
    }


def _worker_session(run_dir: Path) -> str | None:
    folder = run_dir / "attempts" / MAKE_STAGE
    results = sorted(folder.glob("*/worker_result.json")) if folder.is_dir() else []
    if not results:
        return None
    try:
        data = json.loads(results[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    session = data.get("session_id")
    return str(session) if session else None


_WORKER_OUTPUT_DIRS = ("work", "attempts", "reports")


def redact_run(run_dir: Path, *, keep_patch: bool) -> int:
    """Redact secrets in the text files the worker and the gate wrote.

    The supervisor redacts what it writes itself. A worker double does not.
    Only ``work/``, ``attempts/`` and ``reports/`` are touched. ``control/`` is
    never touched: its protocol copy must stay byte for byte canonical. The
    patch of a completed job is left as it is: the gate checked it and its hash
    is in the plan. Returns the number of files changed.
    """

    changed = 0
    patch = run_dir / PATCH
    for name in _WORKER_OUTPUT_DIRS:
        folder = run_dir / name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if keep_patch and path == patch:
                continue
            try:
                text = path.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            redacted = redact_secrets(text)
            if redacted != text:
                temporary = path.with_name(f".{path.name}.redact")
                temporary.write_text(redacted, encoding="utf-8")
                temporary.replace(path)
                changed += 1
    return changed


def result_for(
    store: CampaignStore,
    run_dir: Path,
    work_item: Mapping[str, Any],
    mandate: Mapping[str, Any],
    rendered: Rendered,
    state: CampaignState,
) -> dict[str, Any]:
    """The task pack result of plan A.6, from the files of the campaign."""

    completed = state.state == "completed"
    redact_run(run_dir, keep_patch=completed)
    patch = run_dir / PATCH
    report = run_dir / "work" / "report.md"
    plan = run_dir / PLAN
    plan_targets = None
    if completed and plan.is_file():
        try:
            plan_targets = json.loads(plan.read_text(encoding="utf-8"))["targets"]
        except (OSError, KeyError, TypeError, json.JSONDecodeError):
            plan_targets = None
    stage = _stage_report(run_dir)
    usage = state.usage
    events = store.read_events()
    receipt = {
        "work_item_id": work_item["work_item_id"],
        "mandate_id": mandate["mandate_id"],
        "campaign_dir": str(run_dir),
        "campaign_state": state.state,
        "campaign_protocol_sha256": rendered.protocol_sha256,
        "patch": str(patch) if completed and patch.is_file() else None,
        "patch_sha256": (
            hashlib.sha256(patch.read_bytes()).hexdigest()
            if completed and patch.is_file()
            else None
        ),
        "report": str(report) if report.is_file() else None,
        "apply_plan": str(plan) if plan_targets is not None else None,
        # Base and new hash of every file the patch changes (plan A.4).
        "targets": plan_targets,
        "approver": mandate["issuer"],
        "worker_session_id": _worker_session(run_dir),
        "usage": {
            "input_tokens": usage.get("input_tokens", 0),
            "output_tokens": usage.get("output_tokens", 0),
            "reasoning_tokens": usage.get("reasoning_tokens", 0),
            "cost_usd": usage.get("cost_usd", 0),
        },
        "reason": None if completed or not events else str(events[-1].get("reason", "")),
        "errors": [] if completed else stage["errors"],
    }
    return {
        "run_id": run_dir.name,
        "protocol": work_item["protocol"],
        "protocol_hash": task_pack_hash(work_item["protocol"]),
        "outcome": "completed" if completed else "failed",
        "gate_report": {
            "campaign_state": state.state,
            "stages": [stage],
            "usage": dict(receipt["usage"]),
        },
        "receipt": receipt,
        "candidate_file": str(patch) if completed and patch.is_file() else None,
    }


class BoundedChangeTaskPack:
    """One bounded change: the campaign of one approved Work Item (plan M3).

    ``run`` starts one campaign and drives it to its end. ``reconcile`` ends a
    campaign that a crash left behind. One Work Item has one campaign
    directory, and it runs once: a retry is a new request and a new approval.
    """

    def __init__(
        self,
        manifest: TaskPackManifest,
        *,
        worker_factory: Any = None,
        job_backend: Any = "compchem",
    ) -> None:
        self.manifest = manifest
        self.worker_factory = worker_factory
        self.job_backend = job_backend

    def _worker(self) -> Any:
        if self.worker_factory is not None:
            return self.worker_factory
        return worker_double_from_environment()

    def _build(self, store: CampaignStore, project: Path) -> BuiltRunner:
        return build_runner(
            store,
            project,
            worker_factory=self._worker(),
            job_backend=self.job_backend,
        )

    def run(
        self,
        work_item: Mapping[str, Any],
        mandate: Mapping[str, Any],
        out_root: Path | None = None,
        attempt: int = 1,
    ) -> dict[str, Any]:
        if attempt != 1:
            raise RouterError(
                f"a bounded change runs once per Work Item, not attempt {attempt}; "
                "a retry is a new request and a new approval"
            )
        project = project_of(out_root, work_item["project"])
        rendered = rendered_for(work_item, mandate, project)
        work_item_id = work_item["work_item_id"]
        existing = campaign_directories(project, work_item_id)
        if existing:
            raise RouterError(
                f"the campaign directory of this Work Item already exists: {existing[0]}; "
                "a retry is a new request and a new approval"
            )
        run_dir = project / "runs" / (
            time.strftime("%Y-%m-%d", time.gmtime()) + RUN_MARKER + work_item_id
        )
        store = CampaignStore(run_dir)
        store.initialize(rendered.protocol_path, rendered.brief_path)
        _check_staged(stage_inputs(rendered, run_dir), rendered)
        approver = str(mandate["issuer"])
        note = approval_note(work_item, mandate)
        store.approve_start(approver, note)
        with _repo_on_pythonpath():
            state = drive(store, self._build(store, project), approver, note, fresh=True)
        return result_for(store, run_dir, work_item, mandate, rendered, state)

    def reconcile(
        self,
        work_item: Mapping[str, Any],
        mandate: Mapping[str, Any],
        attempt: int,
        out_root: Path | None = None,
    ) -> dict[str, Any] | None:
        if attempt != 1:
            raise RouterError(
                f"a bounded change runs once per Work Item, not attempt {attempt}; "
                "a retry is a new request and a new approval"
            )
        project = project_of(out_root, work_item["project"])
        existing = campaign_directories(project, work_item["work_item_id"])
        if not existing:
            # Nothing was started. The control engine may start a fresh attempt.
            return None
        if len(existing) > 1:
            raise RouterError(f"Work Item has {len(existing)} campaign directories")
        run_dir = existing[0]
        rendered = rendered_for(work_item, mandate, project)
        store = CampaignStore(run_dir)
        store.reconcile()
        with _repo_on_pythonpath():
            state = drive(
                store,
                self._build(store, project),
                str(mandate["issuer"]),
                approval_note(work_item, mandate),
                fresh=False,
            )
        return result_for(store, run_dir, work_item, mandate, rendered, state)


def _change_row(project: Path, work_item_id: str, project_name: str) -> dict:
    """The change Work Item, read from the control database of this project."""

    path = project / ".magnolia" / "agentd.db"
    if not path.is_file():
        raise RouterError(f"the project has no control database: {project}")
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT work_item_id, project, protocol, state FROM work_items"
            " WHERE work_item_id = ?",
            (work_item_id,),
        ).fetchone()
    if row is None:
        raise RouterError(
            f"change Work Item {work_item_id} is not in project {project_name}"
        )
    return dict(row)


def _approval_hash(project: Path, work_item_id: str) -> str:
    """The content hash of the used approval of this Work Item."""

    path = project / ".magnolia" / "agentd.db"
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
        row = connection.execute(
            "SELECT content_hash FROM approvals WHERE work_item_id = ? AND state = 'used'"
            " ORDER BY approved_at DESC LIMIT 1",
            (work_item_id,),
        ).fetchone()
    if row is None or not row[0]:
        raise RouterError(f"Work Item {work_item_id} has no used approval")
    return str(row[0])


class ApplyChangeTaskPack:
    """The second Work Item of a change: apply the checked patch (plan M4).

    The make campaign stays where it is. This pack reads its plan and its
    patch, checks them again, and starts one fixed campaign: a human stage
    and a script stage with the ``confirm`` gate. No worker runs.
    """

    def __init__(self, manifest: TaskPackManifest, *, worker_factory: Any = None) -> None:
        self.manifest = manifest
        self.worker_factory = worker_factory

    def _no_worker(self, model: str, timeout: int) -> Any:
        raise RouterError("the apply campaign has no worker stage")

    def _build(self, store: CampaignStore, project: Path) -> BuiltRunner:
        return build_runner(store, project, worker_factory=self._no_worker)

    def validate(self, work_item: Mapping[str, Any]) -> None:
        if work_item.get("protocol") != APPLY_PROTOCOL:
            raise RouterError(
                f"this Work Item is {work_item.get('protocol')!r}, not {APPLY_PROTOCOL}"
            )

    def run(
        self,
        work_item: Mapping[str, Any],
        mandate: Mapping[str, Any],
        out_root: Path | None = None,
        attempt: int = 1,
    ) -> dict[str, Any]:
        if attempt != 1:
            raise RouterError(
                f"an apply runs once per Work Item, not attempt {attempt}; "
                "a retry is a new request and a new approval"
            )
        self.validate(work_item)
        project = project_of(out_root, work_item["project"])
        trigger = work_item.get("trigger")
        if not isinstance(trigger, Mapping):
            raise RouterError("the Work Item carries no trigger; the request cannot be read")
        try:
            payload = json.loads(trigger["payload"])
            request = ApplyRequest.from_dict(payload["request"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RouterError(f"the stored request is not valid: {exc}") from exc
        if request.mode not in ("apply", "rollback"):
            raise RouterError(f"the request is a {request.mode}, not an apply or a rollback")
        row = _change_row(project, request.change_work_item, work_item["project"])
        if row.get("project") != work_item["project"]:
            raise RouterError(
                f"change Work Item {request.change_work_item} belongs to project "
                f"{row.get('project')!r}, not {work_item['project']!r}"
            )
        if row.get("protocol") != "bounded-change-v0.1":
            raise RouterError(
                f"change Work Item {request.change_work_item} has protocol "
                f"{row.get('protocol')!r}, not bounded-change-v0.1"
            )
        if row.get("state") != "completed":
            raise RouterError(
                f"change Work Item {request.change_work_item} is {row.get('state')!r}, "
                "not completed; only a completed change can be applied"
            )
        try:
            make_dir = find_make_campaign(project, request.change_work_item)
            plan = load_apply_plan(make_dir)
        except ApplyError as exc:
            raise RouterError(str(exc)) from exc
        apply_work_item = work_item["work_item_id"]
        if request.mode == "rollback":
            try:
                apply_dir = find_apply_campaign(project, request.change_work_item)
                apply_receipt = json.loads(
                    (apply_dir / APPLY_RECEIPT).read_text(encoding="utf-8")
                )
            except (ApplyError, OSError, json.JSONDecodeError) as exc:
                raise RouterError(f"cannot read the apply of this change: {exc}") from exc
            if apply_receipt.get("status") != "applied":
                raise RouterError(
                    f"the apply is {apply_receipt.get('status')!r}, not applied; "
                    "nothing to roll back"
                )
            apply_work_item = str(apply_receipt.get("apply_work_item") or apply_work_item)
        scope = apply_scope(request.change_work_item, plan, request.verify)
        if scope != str(mandate["scope"]):
            raise RouterError(
                "the approved scope does not match the apply rendered from the stored "
                "request; submit again and approve again"
            )

        work_item_id = work_item["work_item_id"]
        if campaign_directories(project, work_item_id, APPLY_RUN_MARKER):
            raise RouterError(
                f"the campaign directory of Work Item {work_item_id} already exists; "
                "a retry is a new request and a new approval"
            )
        run_dir = project / "runs" / (
            time.strftime("%Y-%m-%d", time.gmtime()) + APPLY_RUN_MARKER + work_item_id
        )
        try:
            change_request = ChangeRequest.from_dict(
                json.loads((make_dir / "request.json").read_text(encoding="utf-8")), project
            )
            rendered = render_apply(
                project, work_item_id, request, plan, change_request=change_request
            )
        except (OSError, json.JSONDecodeError, ChangeRequestError, ApplyError) as exc:
            raise RouterError(f"the apply campaign cannot be rendered: {exc}") from exc
        store = CampaignStore(run_dir)
        store.initialize(rendered.protocol_path, rendered.brief_path)
        (run_dir / APPLY_REQUEST).write_text(
            json.dumps(request.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        approval_hash = _approval_hash(project, work_item_id)
        write_apply_context(
            run_dir,
            apply_work_item=apply_work_item,
            change_work_item=request.change_work_item,
            approver=str(mandate["issuer"]),
            approval_hash=approval_hash,
            mode=request.mode,
        )
        approver = str(mandate["issuer"])
        note = f"work item {work_item_id}, mandate {mandate['mandate_id']}, approval {approval_hash}"
        store.approve_start(approver, note)
        confirm_stage = (
            CONFIRM_APPLY_STAGE if request.mode == "apply" else CONFIRM_ROLLBACK_STAGE
        )
        with _repo_on_pythonpath():
            state = drive(
                store,
                self._build(store, project),
                approver,
                note,
                fresh=True,
                confirm_stage=confirm_stage,
            )
        return result_for_apply(store, run_dir, work_item, mandate, request, state)

    def reconcile(
        self,
        work_item: Mapping[str, Any],
        mandate: Mapping[str, Any],
        attempt: int,
        out_root: Path | None = None,
    ) -> dict[str, Any] | None:
        if attempt != 1:
            raise RouterError(
                f"an apply runs once per Work Item, not attempt {attempt}; "
                "a retry is a new request and a new approval"
            )
        project = project_of(out_root, work_item["project"])
        existing = campaign_directories(project, work_item["work_item_id"], APPLY_RUN_MARKER)
        if not existing:
            # Nothing was started. The control engine may start a fresh attempt.
            return None
        if len(existing) > 1:
            raise RouterError(f"Work Item has {len(existing)} campaign directories")
        run_dir = existing[0]
        request = load_apply_request(run_dir)
        store = CampaignStore(run_dir)
        store.reconcile()
        confirm_stage = (
            CONFIRM_APPLY_STAGE if request.mode == "apply" else CONFIRM_ROLLBACK_STAGE
        )
        with _repo_on_pythonpath():
            state = drive(
                store,
                self._build(store, project),
                str(mandate["issuer"]),
                approval_note(work_item, mandate),
                fresh=False,
                confirm_stage=confirm_stage,
            )
        return result_for_apply(store, run_dir, work_item, mandate, request, state)


def result_for_apply(
    store: CampaignStore,
    run_dir: Path,
    work_item: Mapping[str, Any],
    mandate: Mapping[str, Any],
    request: ApplyRequest,
    state: CampaignState,
) -> dict[str, Any]:
    """The task pack result of an apply, from the files of the campaign."""

    completed = state.state == "completed"
    is_apply = request.mode == "apply"
    receipt_path = run_dir / (APPLY_RECEIPT if is_apply else ROLLBACK_RECEIPT)
    stage = _stage_report(run_dir, APPLY_STAGE if is_apply else ROLLBACK_STAGE)
    receipt: dict[str, Any] | None = None
    if receipt_path.is_file():
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            receipt = None
    errors = [] if completed else [str(item) for item in stage["errors"]]
    if not completed and not errors:
        errors = [f"the apply campaign is {state.state}"]
    receipt_fields: dict[str, Any] = {
        "work_item_id": work_item["work_item_id"],
        "mandate_id": mandate["mandate_id"],
        "campaign_dir": str(run_dir),
        "of_work_item": request.change_work_item,
        "apply_work_item": work_item["work_item_id"],
        "status": receipt.get("status") if receipt else None,
        "approver": receipt.get("approver") if receipt else str(mandate["issuer"]),
        "outcome": "completed" if completed else "failed",
        "errors": errors,
    }
    if is_apply:
        receipt_fields["apply_receipt"] = str(receipt_path) if receipt else None
    else:
        receipt_fields["rollback_receipt"] = str(receipt_path) if receipt else None
    return {
        "run_id": run_dir.name,
        "protocol": APPLY_PROTOCOL,
        "protocol_hash": task_pack_hash(APPLY_PROTOCOL),
        "outcome": "completed" if completed else "failed",
        "gate_report": {
            "campaign_state": state.state,
            "stages": [stage],
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "reasoning_tokens": 0,
                "cost_usd": 0.0,
            },
        },
        "receipt": receipt_fields,
        "candidate_file": str(receipt_path) if receipt else None,
    }


def _check_staged(staged: list[Path], rendered: Rendered) -> None:
    """The gate reads the inputs from the run directory. They must be the bundle."""

    for copied, source in zip(staged, (rendered.request_path, rendered.targets_path)):
        if copied.read_bytes() != source.read_bytes():
            raise RouterError(f"{copied.name} in the run directory is not the approved bundle")


@contextmanager
def _repo_on_pythonpath() -> Iterator[None]:
    """Put the code tree on ``PYTHONPATH`` while the campaign runs.

    The gate is its own process (``python -m router_runner.change_tools``),
    started in the run directory. The executor may have been started from
    another directory, with the code reachable only through its working
    directory. Without the code tree on ``PYTHONPATH`` the gate cannot import.
    The variable is restored when the campaign ends.
    """

    root = str(REPO_ROOT)
    previous = os.environ.get("PYTHONPATH")
    parts = [part for part in (previous or "").split(os.pathsep) if part]
    if root not in parts:
        os.environ["PYTHONPATH"] = os.pathsep.join([root, *parts])
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = previous
