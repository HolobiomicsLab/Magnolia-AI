"""Scratch Magnolia trees for tests.

A scratch repo has the layout that campaign_runner and router_runner expect:
``<root>/opencode_cc_mem/projects/<name>/`` plus the ``.opencode/agents`` files
that OpenCode discovers from ancestor directories. Nothing here touches a live
tree, and nothing here writes outside ``root``.

Tests pass ``tmp_path`` as root. Helpers raise ``ValueError`` on a path that
tries to leave the project.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Mapping, Sequence

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_SUBDIRS = ("entries", "staging", "runs", "session-notes")
_AGENTS_SRC = Path(__file__).resolve().parents[2] / ".opencode" / "agents"


def make_scratch_repo(root: str | Path) -> Path:
    """Create ``<root>/opencode_cc_mem`` and return that path.

    Layout: ``projects/``, ``campaigns/`` and ``.opencode/agents/``. Every
    agent file of the real tree is copied, so a scratch project finds
    ``campaign-worker``, ``campaign-reviewer``, ``lane-reader`` and
    ``project-reader`` through its ancestors, exactly as a real project does.
    The call is idempotent.
    """

    opencode = Path(root) / "opencode_cc_mem"
    (opencode / "projects").mkdir(parents=True, exist_ok=True)
    (opencode / "campaigns").mkdir(parents=True, exist_ok=True)
    agents = opencode / ".opencode" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    if _AGENTS_SRC.is_dir():
        for path in sorted(_AGENTS_SRC.glob("*.md")):
            (agents / path.name).write_bytes(path.read_bytes())
    return opencode


def _safe_relative(path: str) -> Path:
    candidate = Path(path)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(f"path must stay inside the project: {path}")
    return candidate


def make_scratch_project(
    root: str | Path,
    name: str,
    files: Mapping[str, str | bytes] | None = None,
    *,
    agent_json: Mapping[str, object] | bool | None = None,
    goal: str | None = None,
) -> Path:
    """Create ``<root>/opencode_cc_mem/projects/<name>/`` and return it.

    ``agent_json=None`` writes the default lane config. ``agent_json=False``
    writes no file (the front home project is not a lane). ``files`` holds
    project-relative paths.
    """

    if not _NAME_RE.match(name):
        raise ValueError(f"invalid project name: {name}")
    opencode = make_scratch_repo(root)
    project = opencode / "projects" / name
    project.mkdir(parents=True, exist_ok=True)
    for sub in _SUBDIRS:
        (project / ".magnolia" / sub).mkdir(parents=True, exist_ok=True)
    goal_path = project / "GOAL.md"
    if not goal_path.exists():
        goal_path.write_text(goal or f"# Goal: {name}\n", encoding="utf-8")
    if agent_json is not False:
        payload: Mapping[str, object]
        if agent_json is None:
            payload = {"enabled": True, "model": "deepseek/deepseek-flash"}
        else:
            payload = agent_json
        (project / "agent.json").write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
    for relative, body in (files or {}).items():
        target = project / _safe_relative(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            target.write_bytes(body)
        else:
            target.write_text(body, encoding="utf-8")
    return project


def write_campaign_protocol(
    project: str | Path, name: str, protocol: Mapping[str, object]
) -> Path:
    """Write ``<project>/campaigns/<name>/protocol.json`` and return the path.

    ``CampaignStore.initialize`` canonicalizes the copy, so the source file may
    be pretty-printed.
    """

    path = Path(project) / "campaigns" / name / "protocol.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(protocol, indent=2) + "\n", encoding="utf-8")
    return path


def snapshot_tree(root: str | Path, *, exclude: Sequence[str] = ()) -> dict[str, str]:
    """SHA-256 of every file under ``root``, keyed by relative path.

    ``exclude`` holds relative prefixes such as ``"runs/"`` or
    ``".magnolia/always-on.db"``.
    """

    base = Path(root)
    out: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(base).as_posix()
        if any(relative == item or relative.startswith(item) for item in exclude):
            continue
        out[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out
