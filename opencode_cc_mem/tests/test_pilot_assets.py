"""The pilot's score script and installer."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys

from pilot.install import TEMPLATE, install


def test_score_exits_non_zero_when_pytest_has_no_count(tmp_path):
    project = tmp_path / "broken"
    (project / "tools").mkdir(parents=True)
    shutil.copyfile(
        TEMPLATE / "tools" / "goal_score.py", project / "tools" / "goal_score.py"
    )
    completed = subprocess.run(
        [sys.executable, "tools/goal_score.py"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode != 0
    assert completed.stdout.strip() != "0"


def test_score_prints_the_failed_count(tmp_path):
    project = tmp_path / "failing"
    (project / "tools").mkdir(parents=True)
    (project / "tests").mkdir()
    shutil.copyfile(
        TEMPLATE / "tools" / "goal_score.py", project / "tools" / "goal_score.py"
    )
    (project / "tests" / "test_one.py").write_text(
        "def test_ok():\n    assert True\n\n\ndef test_bad():\n    assert False\n",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [sys.executable, "tools/goal_score.py"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert completed.stdout.strip() == "1"


def test_install_substitutes_the_running_python(tmp_path):
    target = install(tmp_path / "lane")
    goal = json.loads((target / "goal.json").read_text(encoding="utf-8"))
    assert goal["goal_test"]["argv"][0] == sys.executable
    assert goal["goal_test"]["score_argv"][0] == sys.executable
    assert "__PYTHON__" not in (target / "goal.json").read_text(encoding="utf-8")
