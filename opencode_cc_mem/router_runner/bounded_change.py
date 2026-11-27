"""Deterministic renderer for one bounded-change campaign.

The renderer turns a validated :class:`ChangeRequest` into a campaign protocol
and its inputs, under ``<project>/campaigns/<work_item_id>/``. Rendering the
same request twice produces byte-identical files, so the approval can bind a
hash.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from campaign_runner.models import load_protocol, protocol_sha256

from .change_request import ChangeRequest

PACK_PATH = (
    Path(__file__).resolve().parent
    / "taskpacks"
    / "protocols"
    / "bounded-change-v0.1.json"
)
PACK_ENV = "MAGNOLIA_CHANGE_PACK"
MAX_CORE_HOURS = 1
BUNDLE_FILES = ("protocol.json", "brief.md", "prompts/worker.md", "request.json", "targets.json")
_WI_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class RenderError(ValueError):
    """A request that cannot become a campaign."""


@dataclass(frozen=True)
class Rendered:
    campaign_dir: Path
    protocol_path: Path
    brief_path: Path
    prompt_path: Path
    request_path: Path
    targets_path: Path
    protocol_sha256: str
    targets_sha256: str
    bundle_sha256: str
    scope: str


def pack_path() -> Path:
    """The pack descriptor in use: the shipped file, or the one ``PACK_ENV`` names.

    The renderer (at submit and at run), the adapter and the ``check`` gate must
    all read the same file. A process that sets ``MAGNOLIA_CHANGE_PACK`` to a
    copy changes all three together; a pack that differs between submit and run
    changes the rendered bytes, and the adapter refuses the hash mismatch.
    """

    override = os.environ.get(PACK_ENV)
    return Path(override) if override else PACK_PATH


def load_pack(path: str | Path | None = None) -> dict[str, Any]:
    return json.loads(Path(path or pack_path()).read_text(encoding="utf-8"))


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


STAGED_INPUTS = ("request.json", "targets.json")


def stage_inputs(rendered: Rendered, run_dir: str | Path) -> list[Path]:
    """Copy the inputs of the ``make_change`` stage into the run directory.

    The protocol lists them as stage ``inputs``, and the supervisor expects an
    input at ``<run_dir>/<name>``. The worker and the gate read them there. The
    worker may write only under ``work/``, so these copies stay as written.
    """

    run_dir = Path(run_dir)
    sources = (rendered.request_path, rendered.targets_path)
    return [_copy_bytes(source, run_dir / name) for source, name in zip(sources, STAGED_INPUTS)]


def _copy_bytes(source: Path, target: Path) -> Path:
    target.write_bytes(source.read_bytes())
    return target


CONFIRM_STAGE = "confirm_request"
MAKE_STAGE = "make_change"


def latest_thread_reply(project: str | Path, thread_key: str) -> str | None:
    """The text of the newest reply of a talk thread. ``None`` when it has none.

    A reply is the ``*_reply.md`` file of a run of the always-on runtime of the
    project. The database of that runtime is opened read-only.
    """

    project = Path(project)
    database = project / ".magnolia" / "always-on.db"
    if not database.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
        try:
            rows = connection.execute(
                "SELECT reply_path FROM ao_runs "
                "WHERE lane = ? AND thread_key = ? ORDER BY created_at DESC",
                (project.name, thread_key),
            ).fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise RenderError(f"cannot read thread {thread_key!r} of {project.name}: {exc}") from exc
    for (reply_path,) in rows:
        path = Path(reply_path)
        if path.is_file():
            return path.read_text(encoding="utf-8")
    return None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha(path.read_bytes())


def _protocol_id(work_item_id: str) -> str:
    if not _WI_RE.match(work_item_id):
        raise RenderError(f"invalid work item id: {work_item_id}")
    return "bounded-change-" + re.sub(r"[^A-Za-z0-9.-]", "-", work_item_id)


def _targets(project: Path, request: ChangeRequest) -> list[dict[str, Any]]:
    result = []
    for relative in request.targets:
        path = project / relative
        body = path.read_bytes()
        result.append({"path": relative, "sha256": _sha(body), "bytes": len(body)})
    return result


def _bundle(campaign: Path) -> str:
    digest = hashlib.sha256()
    for name in BUNDLE_FILES:
        digest.update(name.encode("utf-8") + b"\0" + _sha_file(campaign / name).encode() + b"\0")
    return digest.hexdigest()


def _brief(request: ChangeRequest, targets: list[dict], thread_context: str | None) -> str:
    lines = [
        "# Change brief",
        "",
        f"Title: {request.title}",
        "",
        "## Request",
        "",
        request.request,
        "",
        "## Targets (the only files the patch may touch)",
        "",
    ]
    for item in targets:
        lines.append(f"- `{item['path']}` (sha256 {item['sha256'][:12]}, {item['bytes']} bytes)")
    lines += ["", "## Read-only context", ""]
    if request.read_only:
        lines += [f"- `{item}`" for item in request.read_only]
    else:
        lines.append("- (none named)")
    lines += [
        "",
        "## Check",
        "",
        "The gate runs this argv on a temporary copy of the targets:",
        "",
        "```text",
        " ".join(request.verify),
        "```",
        "",
        f"Budget: {request.max_tokens} tokens, {request.max_wall_minutes} minutes, "
        f"{request.max_cost_usd} USD.",
        "",
        "## Context from the discussion",
        "",
        thread_context.strip() if thread_context and thread_context.strip() else "(none)",
        "",
        "## Rules",
        "",
        "- The worker writes only `work/change.patch` and `work/report.md`.",
        "- The patch is a unified diff with project-relative paths and touches only the targets above.",
        "- The gate applies the patch to a temporary copy and runs the check. Nothing touches the real files.",
        "",
    ]
    return "\n".join(lines)


def _worker_prompt() -> str:
    return (
        (Path(__file__).resolve().parent / "taskpacks" / "protocols"
         / "bounded-change-v0.1" / "worker.md").read_text(encoding="utf-8")
    )


def render(
    request: ChangeRequest,
    project: str | Path,
    work_item_id: str,
    *,
    thread_context: str | None = None,
    pack: dict[str, Any] | None = None,
) -> Rendered:
    project = Path(project).resolve()
    pack = pack or load_pack()
    request.check_against_pack(pack)
    campaign = project / "campaigns" / work_item_id
    campaign.mkdir(parents=True, exist_ok=True)
    (campaign / "prompts").mkdir(exist_ok=True)

    targets = _targets(project, request)
    targets_body = json.dumps({"schema": 1, "targets": targets}, indent=2, sort_keys=True) + "\n"
    (campaign / "targets.json").write_text(targets_body, encoding="utf-8")
    (campaign / "request.json").write_bytes(_canonical(request.to_dict()) + b"\n")

    protocol = {
        "schema": 1,
        "id": _protocol_id(work_item_id),
        "project": project.name,
        "worker": {
            "model": pack["worker"]["model"],
            "agent": pack["worker"]["agent"],
            "max_steps": pack["worker"]["max_steps"],
            "timeout_seconds": pack["worker"]["timeout_seconds"],
        },
        "reviewer": {"enabled": False},
        "budget": {
            "max_tokens": request.max_tokens,
            "max_wall_hours": request.max_wall_minutes / 60,
            # Must be above zero. The supervisor halts a campaign whose usage
            # reaches a cap, and usage starts at zero. A change in M3 and M4
            # runs no compute job; this is a guard for a stray one.
            "max_core_hours": MAX_CORE_HOURS,
            "max_attempts_per_stage": 1,
            "max_parallel_jobs": 1,
            "max_followups": 0,
            "max_cost_usd": request.max_cost_usd,
        },
        "stages": [
            {"id": "confirm_request", "type": "human"},
            {
                "id": "make_change",
                "type": "opencode",
                "prompt": "prompts/worker.md",
                "inputs": ["request.json", "targets.json"],
                "outputs": ["work/change.patch", "work/report.md"],
                "gate": [sys.executable, "-m", "router_runner.change_tools", "check"],
                "timeout_seconds": pack["worker"]["timeout_seconds"],
                "on_gate_fail": "human",
            },
        ],
    }
    protocol_path = campaign / "protocol.json"
    protocol_path.write_text(json.dumps(protocol, indent=2) + "\n", encoding="utf-8")
    load_protocol(protocol_path)  # fail early on an invalid render

    brief_path = campaign / "brief.md"
    brief_path.write_text(_brief(request, targets, thread_context), encoding="utf-8")
    prompt_path = campaign / "prompts" / "worker.md"
    prompt_path.write_text(_worker_prompt(), encoding="utf-8")

    protocol = load_protocol(protocol_path)
    protocol_hash = protocol_sha256(protocol)
    targets_hash = _sha_file(campaign / "targets.json")
    bundle_hash = _bundle(campaign)
    context_hash = _sha(thread_context.encode("utf-8")) if thread_context and thread_context.strip() else "none"
    scope = (
        f"bounded-change; bundle_sha256={bundle_hash}; "
        f"campaign_protocol_sha256={protocol_hash}; targets_sha256={targets_hash}; "
        f"targets={','.join(request.targets)}; "
        f"verify={json.dumps(list(request.verify), separators=(',', ':'))}; "
        f"thread_context_sha256={context_hash}"
    )
    return Rendered(
        campaign_dir=campaign,
        protocol_path=protocol_path,
        brief_path=brief_path,
        prompt_path=prompt_path,
        request_path=campaign / "request.json",
        targets_path=campaign / "targets.json",
        protocol_sha256=protocol_hash,
        targets_sha256=targets_hash,
        bundle_sha256=bundle_hash,
        scope=scope,
    )
