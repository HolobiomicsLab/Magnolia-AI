"""G5 pilot lane installer.

The tracked template lives here; the live lane is ``projects/goal-pilot``.
The lane is gitignored, so this script recreates it from the template.

Run it as ``python -m pilot.install`` or import ``install``.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "goal-pilot"
CODE_ROOT = HERE.parent


def install(destination: str | Path | None = None, *, force: bool = False) -> Path:
    """Copy the template to ``projects/goal-pilot`` and return that path.

    An existing lane is left alone unless ``force`` is true, so a pilot run
    is never overwritten by accident. The template's ``__PYTHON__`` marker is
    replaced with the running interpreter, so the goal file works from any
    checkout or venv.
    """

    target = (
        Path(destination)
        if destination is not None
        else CODE_ROOT / "projects" / "goal-pilot"
    )
    if target.exists() and not force:
        return target
    if target.exists() and force:
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TEMPLATE, target)
    goal = target / "goal.json"
    if goal.is_file():
        text = goal.read_text(encoding="utf-8").replace(
            '"__PYTHON__"', json.dumps(sys.executable)
        )
        goal.write_text(text, encoding="utf-8")
    return target


def main() -> int:
    target = install()
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
