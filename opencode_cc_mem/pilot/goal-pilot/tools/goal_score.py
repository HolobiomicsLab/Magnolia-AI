"""Print the number of failed and errored tests. Used as the goal metric."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent


def main() -> int:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests",
            "-q",
            "--tb=no",
            "-p",
            "no:cacheprovider",
        ],
        cwd=PROJECT,
        capture_output=True,
        text=True,
        check=False,
    )
    text = (completed.stdout or "") + (completed.stderr or "")
    failed = re.search(r"(\d+) failed", text)
    errors = re.search(r"(\d+) error", text)
    count = int(failed.group(1)) if failed else 0
    count += int(errors.group(1)) if errors else 0
    if completed.returncode != 0 and count == 0:
        # pytest failed without a test count (usage error, collection crash,
        # missing path). A printed 0 would look like the perfect score.
        sys.stderr.write(text)
        return completed.returncode
    print(count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
