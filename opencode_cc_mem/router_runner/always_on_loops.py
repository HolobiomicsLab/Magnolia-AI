"""Start one always-on loop per enabled lane. Deterministic; no LLM.

The ``magnolia`` launcher calls this after the agents daemon. It starts a loop
for every project whose ``agent.json`` has ``enabled`` and
``always_on.enabled`` true. It never kills a process and never uses
``pkill -f``. A hand-started loop is detected by scanning ``/proc/*/cmdline``
for ``router_runner.always_on`` and the exact ``--project-dir``.

Kill switch: ``MAGNOLIA_ALWAYS_ON=0``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

MODULE = "router_runner.always_on"
DEFAULT_INTERVAL = 5
PID_NAME = "always-on.pid"
LOG_NAME = "always-on.log"
_OFF = frozenset({"0", "false", "no", "off"})


def _enabled() -> bool:
    return os.environ.get("MAGNOLIA_ALWAYS_ON", "").strip().lower() not in _OFF


def _norm(path: str | Path) -> str:
    return str(Path(path).resolve())


def projects_dir(root: str | Path) -> Path:
    """Accept the repo root or the opencode_cc_mem root."""

    base = Path(root)
    nested = base / "opencode_cc_mem" / "projects"
    if nested.is_dir():
        return nested
    direct = base / "projects"
    if direct.is_dir():
        return direct
    return nested


def lane_dirs(root: str | Path) -> list[Path]:
    """Projects under ``root`` whose lane wants the always-on loop."""

    projects = projects_dir(root)
    if not projects.is_dir():
        return []
    lanes: list[Path] = []
    for project in sorted(projects.iterdir()):
        config = project / "agent.json"
        if not config.is_file():
            continue
        try:
            data = json.loads(config.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("enabled") is False:
            continue
        always_on = data.get("always_on") or {}
        if isinstance(always_on, dict) and always_on.get("enabled"):
            lanes.append(project)
    return lanes


def _cmdline(pid: int) -> list[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def find_running_loop(project: str | Path) -> int | None:
    """PID of a loop for this project. Finds hand-started loops without a pid file."""

    target = _norm(project)
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        tokens = _cmdline(int(entry.name))
        if not tokens:
            continue
        if not any(token == MODULE or token.endswith("/" + MODULE) for token in tokens):
            continue
        for index, token in enumerate(tokens):
            if token == "--project-dir" and index + 1 < len(tokens):
                if _norm(tokens[index + 1]) == target:
                    return int(entry.name)
    return None


def read_pid_file(project: str | Path) -> int | None:
    path = Path(project) / ".magnolia" / PID_NAME
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_pid_file(project: str | Path, pid: int) -> None:
    path = Path(project) / ".magnolia" / PID_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{PID_NAME}.tmp")
    temporary.write_text(f"{pid}\n", encoding="utf-8")
    temporary.replace(path)


def _alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def ensure_loop(
    project: str | Path,
    *,
    root: str | Path,
    interval: int = DEFAULT_INTERVAL,
    python: str | None = None,
    env: dict[str, str] | None = None,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Start one loop for the lane unless a loop already runs. Never kills."""

    project = Path(project)
    running = find_running_loop(project)
    if running:
        _write_pid_file(project, running)
        return {"lane": project.name, "started": False, "pid": running}

    mag = project / ".magnolia"
    mag.mkdir(parents=True, exist_ok=True)
    log_path = mag / LOG_NAME
    argv = [
        python or sys.executable,
        "-m",
        MODULE,
        "--db",
        str(mag / "always-on.db"),
        "--project-dir",
        str(project),
        "run",
        "--interval",
        str(interval),
    ]
    child_env = dict(os.environ if env is None else env)
    with log_path.open("ab") as log:
        child = subprocess.Popen(
            argv,
            cwd=str(cwd or Path(__file__).resolve().parents[1]),
            stdout=log,
            stderr=log,
            start_new_session=True,
            env=child_env,
        )
    _write_pid_file(project, child.pid)
    return {"lane": project.name, "started": True, "pid": child.pid}


def start_all(
    root: str | Path,
    *,
    interval: int = DEFAULT_INTERVAL,
    python: str | None = None,
    env: dict[str, str] | None = None,
    cwd: str | Path | None = None,
) -> list[dict[str, Any]]:
    return [
        ensure_loop(project, root=root, interval=interval, python=python, env=env, cwd=cwd)
        for project in lane_dirs(root)
    ]


def status(root: str | Path) -> list[dict[str, Any]]:
    return [
        {
            "lane": project.name,
            "running": find_running_loop(project) is not None,
            "pid": find_running_loop(project),
        }
        for project in lane_dirs(root)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args(argv)

    if args.status:
        print(json.dumps({"lanes": status(args.root)}, indent=2))
        return 0
    if not _enabled():
        print(json.dumps({"lanes": [], "disabled": True}, indent=2))
        return 0
    print(json.dumps({"lanes": start_all(args.root, interval=args.interval)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
