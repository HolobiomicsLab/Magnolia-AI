"""Per-request project binding for the shared compchem-tools daemon.

The shared daemon serves every Magnolia project of one tree from one HTTP
port. A request names the project it acts on, in this order:

1. the ``X-Magnolia-Project-Dir`` header (absolute path; the default route);
2. the ``/p/<name>/mcp`` fallback route (for clients without header support);
3. the ``MAGNOLIA_PROJECT_DIR`` environment variable (legacy single-project
   daemon, only when ``MAGNOLIA_TOOLS_SHARED`` is not ``1``).

The bound project lives in a :mod:`contextvars` ContextVar for the lifetime of
the request. Tool handlers call :func:`resolve_project_dir` to validate an
explicit ``project_dir`` argument against the bound project; a foreign path is
refused.

A project entry is a direct child of ``opencode_cc_mem/projects/``. It may be
a symlink to a store outside the tree (the data-root layout), so both the
entry path and its canonical target are accepted and compare equal.
"""

from __future__ import annotations

import os
import re
from contextvars import ContextVar
from pathlib import Path

PROJECT_HEADER = "X-Magnolia-Project-Dir"
PROJECT_HEADER_BYTES = PROJECT_HEADER.lower().encode("latin-1")

PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_bound_project: ContextVar[Path | None] = ContextVar("magnolia_bound_project", default=None)


class ProjectBindingError(ValueError):
    """A request or tool argument names a project that cannot be bound."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def shared_mode() -> bool:
    """True when this server process is the shared multi-project daemon."""
    return os.environ.get("MAGNOLIA_TOOLS_SHARED", "") == "1"


def projects_root() -> Path:
    """The tree's project directory: ``<repo>/opencode_cc_mem/projects``."""
    explicit = os.environ.get("MAGNOLIA_PROJECTS_ROOT", "")
    if explicit:
        return Path(explicit)
    root = os.environ.get("MAGNOLIA_ROOT", "")
    if root:
        return Path(root) / "opencode_cc_mem" / "projects"
    # .../opencode_cc_mem/mcp-servers/compchem-tools/src/compchem_tools/project_context.py
    return Path(__file__).resolve().parents[4] / "projects"


def _resolve_env_project(raw: str) -> Path:
    """Resolve the legacy ``MAGNOLIA_PROJECT_DIR`` value against the cwd."""
    return Path(raw).resolve()


def _project_entry(name: str) -> Path | None:
    if not PROJECT_NAME_RE.fullmatch(name):
        return None
    entry = projects_root() / name
    if not entry.is_dir():
        return None
    return entry


def find_project(name: str) -> Path:
    """Resolve a project name to its canonical directory.

    Raises :class:`ProjectBindingError` (404) when the name is unknown.
    """
    entry = _project_entry(name)
    if entry is None:
        raise ProjectBindingError(f"unknown project: {name}", status_code=404)
    try:
        return entry.resolve(strict=True)
    except OSError:
        raise ProjectBindingError(f"unknown project: {name}", status_code=404) from None


def resolve_project_path(raw: str) -> Path:
    """Resolve an absolute project path to a known project's canonical dir.

    Accepts the project entry path (for example
    ``<tree>/opencode_cc_mem/projects/gui``) or the canonical target of a
    symlinked entry. Rejects relative, missing, non-directory and foreign
    paths with 400.
    """
    if not raw or not raw.strip():
        raise ProjectBindingError("empty project path", status_code=400)
    value = raw.strip()
    if "\x00" in value:
        raise ProjectBindingError("invalid project path", status_code=400)
    path = Path(value)
    if not path.is_absolute():
        raise ProjectBindingError("project path must be absolute", status_code=400)
    try:
        real = path.resolve(strict=True)
    except OSError:
        raise ProjectBindingError(f"project path does not exist: {value}", status_code=400) from None
    if not real.is_dir():
        raise ProjectBindingError(f"project path is not a directory: {value}", status_code=400)
    root = projects_root()
    try:
        entries = list(root.iterdir())
    except OSError:
        entries = []
    for entry in entries:
        try:
            if (entry.is_dir() and PROJECT_NAME_RE.fullmatch(entry.name)
                    and entry.resolve() == real):
                return real
        except OSError:
            continue
    raise ProjectBindingError(f"not a project directory under {root}: {value}", status_code=400)


def resolve_request_binding(header: str | None, route_name: str | None) -> Path | None:
    """Project bound to one HTTP request, or ``None`` when none applies.

    ``header`` is the raw ``X-Magnolia-Project-Dir`` value (or ``None``);
    ``route_name`` is the ``<name>`` of a ``/p/<name>/mcp`` route (or ``None``).
    In legacy mode without header or route, the process's pinned project is
    returned. In shared mode a request must name its project.
    """
    header_path = None
    if header is not None:
        if not header.strip():
            raise ProjectBindingError("empty X-Magnolia-Project-Dir header", status_code=400)
        header_path = resolve_project_path(header)
    route_path = find_project(route_name) if route_name else None
    if header_path is not None and route_path is not None and header_path != route_path:
        raise ProjectBindingError(
            "X-Magnolia-Project-Dir and the /p/<name> route name different projects",
            status_code=400,
        )
    path = header_path if header_path is not None else route_path
    env_raw = os.environ.get("MAGNOLIA_PROJECT_DIR", "")
    if env_raw and not shared_mode():
        env_path = _resolve_env_project(env_raw)
        if path is None:
            return env_path
        if path != env_path:
            raise ProjectBindingError("this daemon is pinned to another project", status_code=400)
        return path
    if path is None:
        if shared_mode():
            raise ProjectBindingError(
                "missing X-Magnolia-Project-Dir header or /p/<name>/mcp route",
                status_code=400,
            )
        return None
    return path


def bind(project: Path | None):
    """Bind ``project`` to the current context; returns the reset token."""
    # Re-register on every bind: a module reload (tests, or a fresh process
    # importing this module again) would otherwise leave capture pointing at an
    # older module instance's ContextVar.
    _register_capture_resolver()
    return _bound_project.set(project)


def reset(token) -> None:
    _bound_project.reset(token)


def bound_project() -> Path | None:
    return _bound_project.get()


def poller_project_dir() -> str | None:
    """Project for the background poller: None in shared mode (sweep all)."""
    if shared_mode():
        return None
    return os.environ.get("MAGNOLIA_PROJECT_DIR", ".")


def active_project_dir() -> Path:
    """The project a call acts on when none is given explicitly."""
    bound = _bound_project.get()
    if bound is not None:
        return bound
    if shared_mode():
        raise ProjectBindingError("no project is bound to this request", status_code=400)
    return _resolve_env_project(os.environ.get("MAGNOLIA_PROJECT_DIR", "."))


def _register_capture_resolver() -> None:
    """Let ``@captured`` use the request-bound project in the shared daemon."""
    try:
        from compchem_memory import capture
    except Exception:  # pragma: no cover - compchem-memory absent
        return
    setter = getattr(capture, "set_active_project_resolver", None)
    if setter is None:
        return

    def _bound() -> str | None:
        bound = _bound_project.get()
        return str(bound) if bound is not None else None

    setter(_bound)


def resolve_project_dir(project_dir: str | None) -> Path | None:
    """Validate a tool's ``project_dir`` argument.

    Returns the bound project when ``project_dir`` is omitted (so shared-mode
    calls default to the request's project). An explicit argument is resolved
    and, when a project is bound, must equal it. Returns ``None`` in legacy
    mode when no argument was given (preserves the old "no project" behavior).
    """
    bound = _bound_project.get()
    if project_dir is None or str(project_dir).strip() == "":
        return bound
    path = Path(str(project_dir)).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if bound is not None and path != bound:
        raise ProjectBindingError(
            f"project_dir {path} is outside the bound project {bound}",
            status_code=403,
        )
    return path


_register_capture_resolver()
