"""Strict change request for the bounded-change task pack.

The request is data for one human-approved change job. It names the files that
may change, the check to run, and the budget. Everything else is rejected.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

DEFINITION_NAMES = frozenset({"agent.json", "opencode.json", "GOAL.md"})
DEFINITION_DIRS = frozenset({".magnolia", "inbox"})
SHELL_TOKENS = (";", "|", "&", "$", "`", "\n", ">", "<")
CAPS = {"max_tokens": 200_000, "max_wall_minutes": 30, "max_cost_usd": 0.5}
_ALLOWED = frozenset({"title", "request", "targets", "read_only", "verify", "budget", "job"})
_BUDGET_KEYS = frozenset({"max_tokens", "max_wall_minutes", "max_cost_usd"})
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class ChangeRequestError(ValueError):
    """A request that must not become a Work Item."""


@dataclass(frozen=True)
class ChangeRequest:
    title: str
    request: str
    targets: tuple[str, ...]
    read_only: tuple[str, ...]
    verify: tuple[str, ...]
    max_tokens: int
    max_wall_minutes: int
    max_cost_usd: float
    job: str | None = None

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "title": self.title,
            "request": self.request,
            "targets": list(self.targets),
            "read_only": list(self.read_only),
            "verify": list(self.verify),
            "budget": {
                "max_tokens": self.max_tokens,
                "max_wall_minutes": self.max_wall_minutes,
                "max_cost_usd": self.max_cost_usd,
            },
        }
        if self.job is not None:
            value["job"] = self.job
        return value

    @classmethod
    def from_dict(cls, value: Any, project: Path) -> "ChangeRequest":
        if not isinstance(value, Mapping):
            raise ChangeRequestError("request must be a JSON object")
        unknown = sorted(set(value) - _ALLOWED)
        if unknown:
            raise ChangeRequestError(f"unknown field(s): {', '.join(unknown)}")
        title = _text(value.get("title"), "title")
        body = _text(value.get("request"), "request")

        raw_targets = value.get("targets")
        if not isinstance(raw_targets, list) or not raw_targets:
            raise ChangeRequestError("targets must be a non-empty list")
        targets = _one_order(
            (_check_target(project, item) for item in raw_targets), "targets"
        )

        raw_read_only = value.get("read_only", [])
        if not isinstance(raw_read_only, list):
            raise ChangeRequestError("read_only must be a list")
        read_only = _one_order(
            (_check_read_only(project, item) for item in raw_read_only), "read_only"
        )

        verify = _check_argv(value.get("verify"))

        budget = value.get("budget", {})
        if not isinstance(budget, Mapping):
            raise ChangeRequestError("budget must be an object")
        unknown_budget = sorted(set(budget) - _BUDGET_KEYS)
        if unknown_budget:
            raise ChangeRequestError(f"unknown budget field(s): {', '.join(unknown_budget)}")
        max_tokens = _int_cap(budget.get("max_tokens", CAPS["max_tokens"]), "max_tokens")
        max_wall_minutes = _int_cap(
            budget.get("max_wall_minutes", CAPS["max_wall_minutes"]), "max_wall_minutes"
        )
        max_cost_usd = _float_cap(budget.get("max_cost_usd", CAPS["max_cost_usd"]), "max_cost_usd")

        job = value.get("job")
        if job is not None and (
            not isinstance(job, str) or not _JOB_ID.fullmatch(job)
        ):
            raise ChangeRequestError("job must be a job template id (letters, digits, '.', '_', '-')")

        return cls(
            title=title,
            request=body,
            targets=targets,
            read_only=read_only,
            verify=verify,
            max_tokens=max_tokens,
            max_wall_minutes=max_wall_minutes,
            max_cost_usd=max_cost_usd,
            job=job,
        )

    def check_against_pack(self, pack: Mapping[str, Any]) -> None:
        caps = pack.get("budget_caps") or {}
        for field, value in (
            ("max_tokens", self.max_tokens),
            ("max_wall_minutes", self.max_wall_minutes),
            ("max_cost_usd", self.max_cost_usd),
        ):
            limit = caps.get(field)
            if isinstance(limit, (int, float)) and value > limit:
                raise ChangeRequestError(f"{field}={value} exceeds the pack cap {limit}")


def load_request(path: str | Path, project: str | Path) -> ChangeRequest:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ChangeRequestError(f"cannot read request: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ChangeRequestError(f"request is not valid JSON: {exc}") from exc
    return ChangeRequest.from_dict(raw, Path(project).resolve())


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ChangeRequestError(f"{name} must be a non-empty string")
    return value.strip()


def _one_order(paths: Iterator[str], name: str) -> tuple[str, ...]:
    """Sorted, with no repeated path.

    The scope string lists the targets (plan A.2). One order for the same set
    of paths keeps that string stable.
    """

    ordered = tuple(sorted(paths))
    repeated = sorted({item for item in ordered if ordered.count(item) > 1})
    if repeated:
        raise ChangeRequestError(f"{name} repeats a path: {', '.join(repeated)}")
    return ordered


def is_definition_path(relative: str) -> bool:
    parts = Path(relative).parts
    if not parts:
        return True
    if Path(relative).name in DEFINITION_NAMES:
        return True
    if parts[0] in DEFINITION_DIRS:
        return True
    if parts[0] == "runs" and len(parts) >= 3 and parts[2] in {"control", "work"}:
        return True
    return False


def has_symlink_component(project: Path, relative: str) -> bool:
    """True when any part of ``project/relative`` below ``project`` is a symlink.

    ``resolve()`` hides a symlink that points inside the project. A target must
    be a real file at its literal path, so every part is checked by name.
    """

    current = Path(project)
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def check_path(project: Path, value: Any) -> tuple[str, Path]:
    """The path rule of a request. The ``check`` gate applies it a second time."""

    if not isinstance(value, str) or not value.strip():
        raise ChangeRequestError("path must be a non-empty string")
    relative = value.strip()
    # Path.parts drops a lone "." and collapses "//". So the parts are checked
    # on the raw text, where a ".", a ".." or an empty part cannot hide.
    unclean = any(part in ("", ".", "..") for part in relative.split("/"))
    if relative.startswith("/") or "\\" in relative or unclean:
        raise ChangeRequestError(f"path must be a clean relative path: {relative}")
    if any(ch in relative for ch in (" ", ",", ";", "\n", "\t")):
        raise ChangeRequestError(f"path may not contain spaces or separators: {relative}")
    resolved = (project / relative).resolve()
    try:
        resolved.relative_to(project)
    except ValueError as exc:
        raise ChangeRequestError(f"path escapes the project: {relative}") from exc
    if is_definition_path(relative):
        raise ChangeRequestError(f"path defines the project or its permissions: {relative}")
    return relative, resolved


def _check_target(project: Path, value: Any) -> str:
    relative, resolved = check_path(project, value)
    if has_symlink_component(project, relative):
        raise ChangeRequestError(f"target may not go through a symlink: {relative}")
    if not resolved.is_file():
        raise ChangeRequestError(f"target must be an existing regular file: {relative}")
    return relative


def _check_read_only(project: Path, value: Any) -> str:
    relative, resolved = check_path(project, value)
    if not resolved.exists():
        raise ChangeRequestError(f"read_only path does not exist: {relative}")
    return relative


def _check_argv(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ChangeRequestError("verify must be a non-empty argv array")
    argv: list[str] = []
    for token in value:
        if not isinstance(token, str) or not token:
            raise ChangeRequestError("verify tokens must be non-empty strings")
        if ".." in token:
            raise ChangeRequestError(f"verify token may not contain '..': {token}")
        if any(mark in token for mark in SHELL_TOKENS):
            raise ChangeRequestError(f"verify token holds shell syntax: {token}")
        argv.append(token)
    return tuple(argv)


def check_verify_argv(value: Any) -> tuple[str, ...]:
    """The verify rule of a request, for apply and rollback requests too."""

    return _check_argv(value)


def _int_cap(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ChangeRequestError(f"{name} must be a positive integer")
    if value > CAPS[name]:
        raise ChangeRequestError(f"{name}={value} exceeds the cap {CAPS[name]}")
    return value


def _float_cap(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        raise ChangeRequestError(f"{name} must be a non-negative number")
    if float(value) > CAPS[name]:
        raise ChangeRequestError(f"{name}={value} exceeds the cap {CAPS[name]}")
    return float(value)
