"""Start one change executor per lane. Deterministic; no LLM.

The ``magnolia`` launcher calls this beside ``magnolia-always-on-loops``. It
starts ``router_runner.change_executor`` for every lane that wants the
always-on loop, unless an executor already runs for that lane. It never kills
a process and never uses ``pkill -f``. A hand-started executor is detected by
scanning ``/proc/*/cmdline`` for ``router_runner.change_executor`` and the
exact ``--project-dir``.

Kill switch: ``MAGNOLIA_CHANGE_EXECUTOR=0``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .always_on_loops import _alive, _cmdline, _norm, lane_dirs

MODULE = "router_runner.change_executor"
PID_NAME = "executor.pid"
LOG_NAME = "executor.log"
DEFAULT_INTERVAL = 2
_OFF = frozenset({"0", "false", "no", "off"})


def _enabled() -> bool:
    return os.environ.get("MAGNOLIA_CHANGE_EXECUTOR", "").strip().lower() not in _OFF


def find_running_executor(project: str | Path) -> int | None:
    """PID of the change executor of this lane, with or without a pid file."""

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


def _pid_path(project: str | Path) -> Path:
    return Path(project) / ".magnolia" / "front" / PID_NAME


def read_pid_file(project: str | Path) -> int | None:
    try:
        return int(_pid_path(project).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_pid_file(project: str | Path, pid: int) -> None:
    path = _pid_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{PID_NAME}.tmp")
    temporary.write_text(f"{pid}\n", encoding="utf-8")
    temporary.replace(path)


def ensure_executor(
    project: str | Path,
    *,
    interval: float = DEFAULT_INTERVAL,
    python: str | None = None,
    env: dict[str, str] | None = None,
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Start one executor for the lane unless one already runs. Never kills."""

    project = Path(project)
    running = find_running_executor(project)
    if running:
        _write_pid_file(project, running)
        return {"lane": project.name, "started": False, "pid": running}
    front = project / ".magnolia" / "front"
    front.mkdir(parents=True, exist_ok=True)
    log_path = front / LOG_NAME
    argv = [
        python or sys.executable,
        "-m",
        MODULE,
        "--project-dir",
        str(project),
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
    interval: float = DEFAULT_INTERVAL,
    python: str | None = None,
    env: dict[str, str] | None = None,
    cwd: str | Path | None = None,
) -> list[dict[str, Any]]:
    return [
        ensure_executor(project, interval=interval, python=python, env=env, cwd=cwd)
        for project in lane_dirs(root)
    ]


def status(root: str | Path) -> list[dict[str, Any]]:
    rows = []
    for project in lane_dirs(root):
        running = find_running_executor(project)
        pid = running or read_pid_file(project)
        rows.append(
            {
                "lane": project.name,
                "running": running is not None or _alive(pid),
                "pid": running or pid,
            }
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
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
    sys.exit(main())
