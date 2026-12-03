"""Apply a checked patch to the real project files, and roll it back.

The apply is a second task pack and a second Work Item (plan M4). The patch and
the plan come from the make campaign of the change Work Item. This module holds
the request, the plan, the scope string and the rendered campaign. It never
writes a project file: that is the ``apply`` command of ``change_tools``.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from campaign_runner.models import load_protocol, protocol_sha256

from .change_request import ChangeRequest, ChangeRequestError, check_verify_argv

APPLY_PROTOCOL = "apply-change-v0.1"
APPLY_RUN_MARKER = "_apply-change_"
MAKE_RUN_MARKER = "_bounded-change_"
CONFIRM_APPLY_STAGE = "confirm_apply"
APPLY_STAGE = "apply"
CONFIRM_ROLLBACK_STAGE = "confirm_rollback"
ROLLBACK_STAGE = "rollback"
APPLY_REQUEST = "request.json"
APPLY_CONTEXT = "apply-context.json"
APPLY_RECEIPT = "reports/apply-receipt.json"
ROLLBACK_RECEIPT = "reports/rollback-receipt.json"
BACKUP_DIR = "backup"
_WI = re.compile(r"wi_[0-9a-f]{12}")
_HEX = re.compile(r"[0-9a-f]{64}")
_MODES = ("apply", "rollback")
_REQUEST_KEYS = frozenset({"mode", "change_work_item", "verify"})
_CONTEXT_KEYS = frozenset({"apply_work_item", "change_work_item", "approver", "approval_hash", "mode"})


class ApplyError(ValueError):
    """A request, a plan or a context that must not become an apply."""


@dataclass(frozen=True)
class ApplyRequest:
    """The request of a second Work Item: apply or roll back one change."""

    mode: str
    change_work_item: str
    verify: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "change_work_item": self.change_work_item,
            "verify": list(self.verify),
        }

    @classmethod
    def from_dict(cls, value: Any) -> "ApplyRequest":
        if not isinstance(value, Mapping):
            raise ApplyError("request must be a JSON object")
        unknown = sorted(set(value) - _REQUEST_KEYS)
        if unknown:
            raise ApplyError(f"unknown field(s): {', '.join(unknown)}")
        mode = value.get("mode")
        if mode not in _MODES:
            raise ApplyError("mode must be 'apply' or 'rollback'")
        work_item = value.get("change_work_item")
        if not isinstance(work_item, str) or not _WI.fullmatch(work_item):
            raise ApplyError("change_work_item must be a Work Item id (wi_ + 12 hex)")
        verify = check_verify_argv(value.get("verify"))
        return cls(mode=mode, change_work_item=work_item, verify=verify)


@dataclass(frozen=True)
class PlanTarget:
    path: str
    base_sha256: str
    new_sha256: str
    bytes: int


@dataclass(frozen=True)
class ApplyPlan:
    """``reports/apply-plan.json`` of the make campaign, checked for shape."""

    patch: str
    patch_sha256: str
    verify_argv: tuple[str, ...]
    verify_exit: int
    targets: tuple[PlanTarget, ...]
    created_at: str


def load_apply_plan(make_run_dir: str | Path) -> ApplyPlan:
    """Read and shape-check the plan the ``check`` gate wrote.

    The plan is data. The apply tool checks its content again against the
    approved change (targets, patch hash, base hashes, new hashes).
    """

    path = Path(make_run_dir) / "reports" / "apply-plan.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ApplyError(f"cannot read the apply plan: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ApplyError(f"the apply plan is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise ApplyError("the apply plan must hold schema 1")
    if set(raw) != {"schema", "patch", "patch_sha256", "verify_argv", "verify_exit", "targets", "created_at"}:
        raise ApplyError("the apply plan holds unknown or missing fields")
    if raw["patch"] != "work/change.patch":
        raise ApplyError("the apply plan does not point at work/change.patch")
    if not isinstance(raw["patch_sha256"], str) or not _HEX.fullmatch(raw["patch_sha256"]):
        raise ApplyError("the apply plan holds no valid patch_sha256")
    if not isinstance(raw["verify_argv"], list) or not all(
        isinstance(token, str) and token for token in raw["verify_argv"]
    ):
        raise ApplyError("the apply plan holds no valid verify_argv")
    if not isinstance(raw["verify_exit"], int) or isinstance(raw["verify_exit"], bool):
        raise ApplyError("the apply plan holds no valid verify_exit")
    if not isinstance(raw["targets"], list) or not raw["targets"]:
        raise ApplyError("the apply plan holds no targets")
    targets: list[PlanTarget] = []
    for item in raw["targets"]:
        if not isinstance(item, dict) or set(item) != {"path", "base_sha256", "new_sha256", "bytes"}:
            raise ApplyError("the apply plan holds a malformed target")
        if not isinstance(item["path"], str) or not item["path"]:
            raise ApplyError("the apply plan holds a target without a path")
        if not all(isinstance(item[key], str) and _HEX.fullmatch(item[key]) for key in ("base_sha256", "new_sha256")):
            raise ApplyError(f"the apply plan holds an invalid hash for {item['path']}")
        if not isinstance(item["bytes"], int) or isinstance(item["bytes"], bool) or item["bytes"] < 0:
            raise ApplyError(f"the apply plan holds an invalid byte count for {item['path']}")
        targets.append(PlanTarget(item["path"], item["base_sha256"], item["new_sha256"], item["bytes"]))
    if not isinstance(raw["created_at"], str) or not raw["created_at"]:
        raise ApplyError("the apply plan holds no created_at")
    return ApplyPlan(
        patch=raw["patch"],
        patch_sha256=raw["patch_sha256"],
        verify_argv=tuple(raw["verify_argv"]),
        verify_exit=raw["verify_exit"],
        targets=tuple(targets),
        created_at=raw["created_at"],
    )


def find_make_campaign(project: str | Path, change_work_item: str) -> Path:
    """The one make campaign of the change Work Item that has a plan."""

    runs = Path(project).resolve() / "runs"
    found: list[Path] = []
    if runs.is_dir():
        for path in sorted(runs.glob(f"*{MAKE_RUN_MARKER}{change_work_item}")):
            if path.is_dir() and (path / "reports" / "apply-plan.json").is_file():
                found.append(path)
    if not found:
        raise ApplyError(
            f"no completed change campaign with an apply plan for {change_work_item}"
        )
    if len(found) > 1:
        raise ApplyError(
            f"Work Item {change_work_item} has {len(found)} campaign directories with a plan"
        )
    return found[0]


def find_apply_campaign(project: str | Path, change_work_item: str) -> Path:
    """The one apply campaign of the change Work Item that has a receipt."""

    runs = Path(project).resolve() / "runs"
    found: list[Path] = []
    if runs.is_dir():
        for path in sorted(runs.glob(f"*{APPLY_RUN_MARKER}*")):
            receipt = path / APPLY_RECEIPT
            if not receipt.is_file():
                continue
            try:
                data = json.loads(receipt.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if data.get("of_work_item") == change_work_item:
                found.append(path)
    if not found:
        raise ApplyError(f"no apply campaign with a receipt for {change_work_item}")
    if len(found) > 1:
        raise ApplyError(
            f"Work Item {change_work_item} has {len(found)} apply campaigns with a receipt"
        )
    return found[0]


def load_apply_request(run_dir: str | Path) -> ApplyRequest:
    path = Path(run_dir) / APPLY_REQUEST
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ApplyError(f"cannot read the apply request: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ApplyError(f"the apply request is not valid JSON: {exc}") from exc
    return ApplyRequest.from_dict(raw)


def load_apply_context(run_dir: str | Path) -> dict[str, str]:
    """The Work Item ids, the approver and the approval hash of this apply."""

    path = Path(run_dir) / APPLY_CONTEXT
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ApplyError(f"cannot read the apply context: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ApplyError(f"the apply context is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != _CONTEXT_KEYS:
        raise ApplyError("the apply context holds unknown or missing fields")
    for key in ("apply_work_item", "change_work_item"):
        if not isinstance(raw[key], str) or not _WI.fullmatch(raw[key]):
            raise ApplyError(f"the apply context holds no valid {key}")
    if raw["mode"] not in _MODES:
        raise ApplyError("the apply context holds an invalid mode")
    if not isinstance(raw["approver"], str) or not raw["approver"].strip():
        raise ApplyError("the apply context holds no approver")
    if not isinstance(raw["approval_hash"], str) or not _HEX.fullmatch(raw["approval_hash"]):
        raise ApplyError("the apply context holds no valid approval_hash")
    return {key: str(value) for key, value in raw.items()}


def write_apply_context(
    run_dir: str | Path,
    *,
    apply_work_item: str,
    change_work_item: str,
    approver: str,
    approval_hash: str,
    mode: str,
) -> Path:
    path = Path(run_dir) / APPLY_CONTEXT
    body = {
        "apply_work_item": apply_work_item,
        "change_work_item": change_work_item,
        "approver": approver,
        "approval_hash": approval_hash,
        "mode": mode,
    }
    path.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def compact_argv(argv: Any) -> str:
    return json.dumps(list(argv), sort_keys=True, separators=(",", ":"))


def apply_scope(change_work_item: str, plan: ApplyPlan, verify: Any) -> str:
    """Plan A.2: the scope of a second Work Item."""

    targets = ",".join(target.path for target in plan.targets)
    return (
        f"apply-change; of_work_item={change_work_item}; "
        f"patch_sha256={plan.patch_sha256}; targets={targets}; "
        f"verify={compact_argv(verify)}"
    )


@dataclass(frozen=True)
class ApplyRendered:
    campaign_dir: Path
    protocol_path: Path
    brief_path: Path
    protocol_sha256: str
    scope: str


def load_apply_pack() -> dict[str, Any]:
    path = Path(__file__).resolve().parent / "taskpacks" / "protocols" / f"{APPLY_PROTOCOL}.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApplyError(f"cannot read the apply pack: {exc}") from exc
    if not isinstance(raw, dict):
        raise ApplyError("the apply pack must be a JSON object")
    return raw


def render_apply(
    project: str | Path,
    apply_work_item: str,
    request: ApplyRequest,
    plan: ApplyPlan,
    *,
    change_request: ChangeRequest | None = None,
) -> ApplyRendered:
    """Write the fixed apply campaign under ``<project>/campaigns/<WI>/``.

    No request text goes into a command. The two commands are fixed argv; the
    apply tool reads the request and the context from the run directory.
    """

    project = Path(project).resolve()
    if not _WI.fullmatch(apply_work_item):
        raise ApplyError(f"invalid Work Item id: {apply_work_item}")
    pack = load_apply_pack()
    if change_request is None:
        make_dir = find_make_campaign(project, request.change_work_item)
        raw = json.loads((make_dir / "request.json").read_text(encoding="utf-8"))
        change_request = ChangeRequest.from_dict(raw, project)
    campaign = project / "campaigns" / apply_work_item
    campaign.mkdir(parents=True, exist_ok=True)
    if request.mode == "apply":
        stages = [
            {"id": CONFIRM_APPLY_STAGE, "type": "human"},
            {
                "id": APPLY_STAGE,
                "type": "script",
                "command": [sys.executable, "-m", "router_runner.change_tools", "apply"],
                "outputs": ["reports/apply-receipt.json"],
                "gate": [sys.executable, "-m", "router_runner.change_tools", "confirm"],
                "timeout_seconds": pack["apply"]["timeout_seconds"],
                "on_gate_fail": "human",
            },
        ]
        title = "Apply brief"
        rule = "The apply is checked by the gate. A rollback restores the backups byte for byte."
    else:
        stages = [
            {"id": CONFIRM_ROLLBACK_STAGE, "type": "human"},
            {
                "id": ROLLBACK_STAGE,
                "type": "script",
                "command": [sys.executable, "-m", "router_runner.change_tools", "rollback"],
                "outputs": ["reports/rollback-receipt.json"],
                "gate": [sys.executable, "-m", "router_runner.change_tools", "confirm-rollback"],
                "timeout_seconds": pack["apply"]["timeout_seconds"],
                "on_gate_fail": "human",
            },
        ]
        title = "Rollback brief"
        rule = "The rollback restores every target from the backups of the apply."
    protocol = {
        "schema": 1,
        "id": "apply-change-" + re.sub(r"[^A-Za-z0-9.-]", "-", apply_work_item),
        "project": project.name,
        "worker": {
            "model": pack["worker"]["model"],
            "agent": pack["worker"]["agent"],
            "max_steps": pack["worker"]["max_steps"],
            "timeout_seconds": pack["worker"]["timeout_seconds"],
        },
        "reviewer": {"enabled": False},
        "budget": {
            "max_tokens": change_request.max_tokens,
            "max_wall_hours": change_request.max_wall_minutes / 60,
            "max_core_hours": pack["budget"]["max_core_hours"],
            "max_attempts_per_stage": 1,
            "max_parallel_jobs": 1,
            "max_followups": 0,
            "max_cost_usd": change_request.max_cost_usd,
        },
        "stages": stages,
    }
    protocol_path = campaign / "protocol.json"
    protocol_path.write_text(json.dumps(protocol, indent=2) + "\n", encoding="utf-8")
    load_protocol(protocol_path)  # fail early on an invalid render
    digest = protocol_sha256(load_protocol(protocol_path))

    lines = [
        f"# {title}",
        "",
        f"Change Work Item: {request.change_work_item}",
        f"Apply Work Item: {apply_work_item}",
        f"Patch SHA-256: {plan.patch_sha256}",
        "",
        "## Targets (the only files the apply may change)",
        "",
    ]
    for target in plan.targets:
        lines.append(f"- `{target.path}`: `{target.base_sha256}` -> `{target.new_sha256}`")
    lines += [
        "",
        "## Verify (runs in the project after the apply)",
        "",
        "```text",
        json.dumps(list(request.verify)),
        "```",
        "",
        "## Rule",
        "",
        rule,
        "",
    ]
    brief_path = campaign / "brief.md"
    brief_path.write_text("\n".join(lines), encoding="utf-8")
    scope = apply_scope(request.change_work_item, plan, request.verify)
    return ApplyRendered(
        campaign_dir=campaign,
        protocol_path=protocol_path,
        brief_path=brief_path,
        protocol_sha256=digest,
        scope=scope,
    )
