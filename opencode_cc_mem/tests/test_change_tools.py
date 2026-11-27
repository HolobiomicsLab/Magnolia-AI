"""The ``check`` gate of a bounded change (``router_runner.change_tools``).

Every gate test starts the real gate process, the way the campaign supervisor
does: ``python -m router_runner.change_tools check`` in the run directory, with
``MAGNOLIA_RUN_DIR`` and ``MAGNOLIA_PROJECT_DIR``. The inputs come from the
real renderer. Patch formats come from real ``git diff``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from router_runner.bounded_change import PACK_PATH, render, stage_inputs
from router_runner.change_request import ChangeRequest
from router_runner.change_tools import (
    MAX_TARGET_BYTES,
    PATCH,
    CheckError,
    PatchApplyError,
    PatchFormatError,
    apply_file,
    parse_patch,
    verify_timeout,
)
from router_runner.testing.scratch_project import make_scratch_project, snapshot_tree

ROOT = Path(__file__).resolve().parents[1]
WI = "wi_c0ffee000001"
RUN = "2026-11-27_bounded-change_wi_c0ffee000001"
IN_PROJECT = f"runs/{RUN}/"
IN_RUN = f"projects/pilot/{IN_PROJECT}"
X = "analysis/x.py"
X_BASE = b"def status():\n    return 'wrong'\n"
X_FIXED = b"def status():\n    return 'right'\n"
PASS = [sys.executable, "-c", "pass"]
PLAN = "reports/apply-plan.json"

# A verify command. It runs in the temporary copy, so it sees the targets and
# nothing else of the project.
PROBE = f'''import sys
from pathlib import Path

assert Path("analysis/x.py").read_bytes() == {X_FIXED!r}, "the patched target is not here"
assert Path("tools/probe.py").is_file(), "the other target is not here"
for name in ("docs/readme.md", "agent.json", "GOAL.md", ".magnolia", "runs"):
    assert not Path(name).exists(), "a file that is not a target is visible: " + name
Path("marker.txt").write_text("written by verify")
Path("analysis/created_by_verify.txt").write_text("written by verify")
print("probe ok", Path.cwd().name)
sys.exit(0)
'''

# A verify command that reports its pid, then runs for a minute.
SLOW = '''import os
import time
from pathlib import Path

Path(os.environ["MAGNOLIA_RUN_DIR"], "verify.pid").write_text(str(os.getpid()))
print("started", flush=True)
time.sleep(60)
'''

ENV_PROBE = '''import os
import sys

names = sorted(name for name in os.environ if name.startswith("PILOT_"))
print("credential variables seen:", names)
sys.exit(1 if names else 0)
'''


# ----------------------------------------------------------------------------
# helpers: a scratch project, its inputs, real patches, the real gate process
# ----------------------------------------------------------------------------


def _project(tmp_path, extra=None) -> Path:
    files = {
        X: X_BASE,
        "analysis/other.py": "other = 1\n",
        "docs/readme.md": "read me\n",
        "opencode.json": '{"model": "m"}\n',
    }
    files.update(extra or {})
    return make_scratch_project(tmp_path, "pilot", files)


def _request(verify=None, targets=None) -> dict:
    return {
        "title": "fix status",
        "request": "make status return right",
        "targets": list(targets or [X]),
        "read_only": ["docs/readme.md"],
        "verify": list(verify or PASS),
        "budget": {"max_tokens": 1000, "max_wall_minutes": 5, "max_cost_usd": 0.1},
    }


def _stage(project, patch=b"", *, request=None) -> Path:
    """What the task pack does before the worker starts.

    It renders the request for real, then copies the two gate inputs into the
    run directory. ``patch`` is what the worker wrote.
    """

    request = ChangeRequest.from_dict(request or _request(), project.resolve())
    rendered = render(request, project, WI)
    run_dir = project / "runs" / RUN
    (run_dir / "work").mkdir(parents=True)
    stage_inputs(rendered, run_dir)
    (run_dir / PATCH).write_bytes(patch)
    return run_dir


def _write(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


def _git(repo: Path, *arguments: str) -> bytes:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "color.ui=false",
            "-c",
            "core.autocrlf=false",
            "-c",
            "diff.noprefix=false",
            "-c",
            "diff.mnemonicPrefix=false",
            *arguments,
        ],
        check=True,
        capture_output=True,
    )
    return result.stdout


def _git_repo(tmp_path, before: dict) -> Path:
    """A real git repository that holds ``before`` as a commit."""

    repo = tmp_path / "diff-source"
    repo.mkdir()
    _git(repo, "init", "-q")
    for relative, body in before.items():
        _write(repo / relative, body)
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-q",
        "-m",
        "base",
    )
    return repo


def _git_changes(repo: Path, after: dict, *options: str) -> bytes:
    """A real ``git diff`` of the working tree against the commit.

    A new file is registered as intent-to-add first. Without that, ``git diff``
    does not show a file that is not tracked. ``--ignore-removal`` keeps a
    deleted file out of the index, so the deletion shows up as unstaged.
    """

    for relative, body in after.items():
        if body is None:
            (repo / relative).unlink()
        else:
            _write(repo / relative, body)
    _git(repo, "add", "-N", "--ignore-removal", ".")
    return _git(repo, "diff", *options)


def _git_diff(tmp_path, before: dict, after: dict, *options: str) -> bytes:
    return _git_changes(_git_repo(tmp_path, before), after, *options)


def _fix(tmp_path, before=X_BASE, after=X_FIXED) -> bytes:
    """A real git diff that changes the target from ``before`` to ``after``."""

    return _git_diff(tmp_path, {X: before}, {X: after})


def _retarget(patch: bytes, target: str) -> bytes:
    """The same diff, with another file name in its headers."""

    return patch.replace(X.encode(), target.encode())


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _gate_environment(run_dir: Path, env: dict | None = None) -> dict:
    environment = dict(os.environ)
    environment.pop("MAGNOLIA_CHANGE_PACK", None)
    environment["PYTHONPATH"] = str(ROOT)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["MAGNOLIA_RUN_DIR"] = str(run_dir)
    environment["MAGNOLIA_PROJECT_DIR"] = str(run_dir.parent.parent)
    for name, value in (env or {}).items():
        if value is None:
            environment.pop(name, None)
        else:
            environment[name] = value
    return environment


GATE = [sys.executable, "-m", "router_runner.change_tools", "check"]


def _run_gate(run_dir: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    """Start the real gate process, the way the supervisor starts it."""

    return subprocess.run(
        GATE,
        cwd=str(run_dir),
        env=_gate_environment(run_dir, env),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120,
    )


def _start_gate(run_dir: Path, env: dict | None = None) -> subprocess.Popen:
    """The same process, not waited for. The stop tests use it."""

    return subprocess.Popen(
        GATE,
        cwd=str(run_dir),
        env=_gate_environment(run_dir, env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )


def _copies(run_dir: Path) -> list[str]:
    return sorted(path.name for path in run_dir.glob(".check-*"))


def _running(pid: int) -> bool:
    """Is the process alive? A process that ended and was not reaped is not."""

    try:
        body = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    return body.rsplit(")", 1)[-1].split()[0] != "Z"


def _wait_until(condition, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _verify_pid(run_dir: Path) -> int:
    return int((run_dir / "verify.pid").read_text(encoding="utf-8"))


def _slow_run(tmp_path, project) -> Path:
    """A run directory whose verify command is the SLOW script."""

    return _stage(
        project,
        _fix(tmp_path),
        request=_request(verify=[sys.executable, "tools/slow.py"], targets=[X, "tools/slow.py"]),
    )


# ----------------------------------------------------------------------------
# the unified diff: parse and apply, byte-exact, against real git
# ----------------------------------------------------------------------------

_ROUND_TRIPS = {
    "middle-line": (b"one\ntwo\nthree\n", b"one\nTWO\nthree\n"),
    "last-line": (b"one\ntwo\nthree\n", b"one\nTWO\nTHREE\n"),
    "no-newline-to-newline": (b"one\ntwo", b"one\ntwo\n"),
    "newline-to-no-newline": (b"one\ntwo\n", b"one\ntwo"),
    "no-newline-on-both-sides": (b"one\ntwo", b"one\nTWO"),
    "newline-removed-from-last-line": (b"one\n", b"one"),
    "append-lines": (b"one\n", b"one\ntwo\nthree\n"),
    "append-after-a-last-line-without-newline": (b"one", b"one\ntwo\n"),
    "prepend-lines": (b"two\nthree\n", b"one\ntwo\nthree\n"),
    "insert-in-the-middle": (b"one\nthree\n", b"one\ntwo\nthree\n"),
    "delete-first-line": (b"one\ntwo\nthree\n", b"three\n"),
    "delete-all-but-one-line": (b"one\ntwo\nthree\n", b"two\n"),
    "crlf-line-endings": (b"one\r\ntwo\r\n", b"one\r\nTWO\r\n"),
    "utf-8-text": ("héllo\nwörld\n".encode(), "héllo\nWÖRLD\n".encode()),
    "empty-file-gains-a-line": (b"", b"first\n"),
    "empty-lines-around-the-change": (b"a\n\n\nb\n", b"a\n\nX\n\nb\n"),
    "two-hunks": (b"a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n", b"a\nB\nc\nd\ne\nf\ng\nh\nI\nj\n"),
}


@pytest.mark.parametrize("case", sorted(_ROUND_TRIPS))
def test_real_git_diff_round_trips(tmp_path, case):
    before, after = _ROUND_TRIPS[case]
    patch = _fix(tmp_path, before, after)
    files = parse_patch(patch)
    assert [item.path for item in files] == [X]
    assert apply_file(before, files[0]) == after, patch


def test_two_files_in_one_diff_keep_their_own_hunks(tmp_path):
    patch = _git_diff(
        tmp_path,
        {X: X_BASE, "analysis/other.py": b"other = 1\n"},
        {X: X_FIXED, "analysis/other.py": b"other = 2\n"},
    )
    files = {item.path: item for item in parse_patch(patch)}
    assert sorted(files) == ["analysis/other.py", X]
    assert apply_file(X_BASE, files[X]) == X_FIXED
    assert apply_file(b"other = 1\n", files["analysis/other.py"]) == b"other = 2\n"


def test_hunk_with_a_wrong_line_number_applies_when_its_old_lines_appear_once(tmp_path):
    before = b"".join(f"line {number}\n".encode() for number in range(1, 21))
    after = before.replace(b"line 17\n", b"LINE 17\n")
    patch = _fix(tmp_path, before, after)
    assert parse_patch(patch)[0].hunks[0].old_start == 14  # line 17 minus three context lines
    wrong = re.sub(rb"^@@ -\d+", b"@@ -1", patch, flags=re.MULTILINE)
    assert parse_patch(wrong)[0].hunks[0].old_start == 1
    assert apply_file(before, parse_patch(wrong)[0]) == after


def test_hunk_whose_old_lines_are_missing_or_repeated_is_refused(tmp_path):
    header = f"--- a/{X}\n+++ b/{X}\n".encode()
    repeated = header + b"@@ -9,3 +9,3 @@\n a\n-a\n+b\n a\n"
    # "a\\na\\na\\n" starts at lines 1, 2 and 3 of five equal lines.
    with pytest.raises(PatchApplyError, match="appear 3 times"):
        apply_file(b"a\na\na\na\na\nb\n", parse_patch(repeated)[0])
    missing = header + b"@@ -1,3 +1,3 @@\n z\n-z\n+w\n z\n"
    with pytest.raises(PatchApplyError, match="not in the file"):
        apply_file(b"a\na\n", parse_patch(missing)[0])


@pytest.mark.parametrize("kind", ["prose-before", "code-fence", "prose-after", "truncated"])
def test_text_around_the_diff_makes_the_whole_file_no_patch(tmp_path, kind):
    patch = _fix(tmp_path)
    if kind == "prose-before":
        body = b"Here is the fix you asked for:\n" + patch
    elif kind == "code-fence":
        body = b"```diff\n" + patch + b"```\n"
    elif kind == "prose-after":
        body = patch + b"This fixes the bug.\n"
    else:  # the last line of the hunk is missing
        lines = patch.split(b"\n")
        body = b"\n".join(lines[:-2]) + b"\n"
    with pytest.raises(PatchFormatError):
        parse_patch(body)


@pytest.mark.parametrize(
    "kind", ["empty", "blank-lines", "no-hunk", "two-sections", "fewer-lines", "more-lines"]
)
def test_file_that_is_not_a_unified_diff_is_not_a_patch(tmp_path, kind):
    header = f"--- a/{X}\n+++ b/{X}\n".encode()
    hunk = b" def status():\n-    return 'wrong'\n+    return 'right'\n"
    if kind == "empty":
        body = b""
    elif kind == "blank-lines":
        body = b"\n\n"
    elif kind == "no-hunk":
        body = header
    elif kind == "two-sections":
        body = (header + b"@@ -1,3 +1,3 @@\n" + hunk) * 2
    elif kind == "fewer-lines":
        body = header + b"@@ -1,4 +1,4 @@\n" + hunk
    else:  # the header counts two lines; the hunk holds three
        body = header + b"@@ -1,1 +1,1 @@\n" + hunk
    with pytest.raises(PatchFormatError):
        parse_patch(body)


@pytest.mark.parametrize("kind", ["new-file", "deleted-file", "rename", "mode-change", "binary"])
def test_diff_that_does_more_than_change_text_is_not_a_patch(tmp_path, kind):
    if kind == "new-file":
        patch = _git_diff(tmp_path, {X: X_BASE}, {X: X_BASE, "analysis/new.py": b"n = 1\n"})
    elif kind == "deleted-file":
        patch = _git_diff(tmp_path, {X: X_BASE}, {X: None})
    elif kind == "rename":
        patch = _git_diff(
            tmp_path, {"analysis/old.py": X_BASE}, {"analysis/new.py": X_BASE}, "-M"
        )
    elif kind == "mode-change":
        repo = _git_repo(tmp_path, {X: X_BASE})
        (repo / X).chmod(0o755)
        patch = _git(repo, "diff")
    else:
        repo = _git_repo(tmp_path, {X: X_BASE})
        patch = _git_changes(repo, {X: X_BASE + b"\x00\x01binary\n"})
    assert b"diff --git" in patch
    with pytest.raises(PatchFormatError):
        parse_patch(patch)


def test_section_whose_diff_git_line_names_another_file_is_not_a_patch(tmp_path):
    """A section cannot hide behind the file name of its ``diff --git`` line."""

    patch = _fix(tmp_path)
    real = b"diff --git a/analysis/x.py b/analysis/x.py"
    disguised = patch.replace(real, b"diff --git a/agent.json b/agent.json")
    assert b"--- a/analysis/x.py" in disguised
    with pytest.raises(PatchFormatError, match="diff --git"):
        parse_patch(disguised)


def test_diff_git_line_without_a_file_section_is_not_a_patch(tmp_path):
    patch = _fix(tmp_path)
    orphan = b"diff --git a/agent.json b/agent.json\n" + patch
    with pytest.raises(PatchFormatError, match="no file section"):
        parse_patch(orphan)


def test_blank_lines_at_both_ends_are_ignored(tmp_path):
    patch = _fix(tmp_path)
    files = parse_patch(b"\n\n" + patch + b"\n\n\n")
    assert apply_file(X_BASE, files[0]) == X_FIXED


@pytest.mark.parametrize(
    "header",
    [
        b"--- /dev/null\n+++ b/analysis/new.py\n@@ -0,0 +1 @@\n+x\n",
        b"--- a/analysis/x.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-def status():\n"
        b"-    return 'wrong'\n",
    ],
)
def test_header_that_creates_or_deletes_a_file_is_not_a_patch(header):
    """Without the git mode lines: only the header can refuse this diff."""

    with pytest.raises(PatchFormatError, match="creates or deletes a file"):
        parse_patch(header)


# ----------------------------------------------------------------------------
# the gate process: pass
# ----------------------------------------------------------------------------


def test_valid_patch_passes_and_writes_the_plan(tmp_path):
    project = _project(tmp_path)
    patch = _fix(tmp_path)
    run_dir = _stage(project, patch)
    result = _run_gate(run_dir)
    assert result.returncode == 0, result.stderr
    plan = json.loads((run_dir / PLAN).read_text(encoding="utf-8"))
    assert plan == {
        "schema": 1,
        "patch": PATCH,
        "patch_sha256": _sha(patch),
        "verify_argv": PASS,
        "verify_exit": 0,
        "targets": [
            {
                "path": X,
                "base_sha256": _sha(X_BASE),
                "new_sha256": _sha(X_FIXED),
                "bytes": len(X_FIXED),
            }
        ],
        "created_at": plan["created_at"],
    }
    assert isinstance(plan["created_at"], str) and "T" in plan["created_at"]
    assert json.loads(result.stdout) == {
        "ok": True,
        "patch_sha256": _sha(patch),
        "targets": [X],
        "verify_exit": 0,
    }


def test_two_targets_in_one_patch_are_planned_in_path_order(tmp_path):
    project = _project(tmp_path)
    patch = _git_diff(
        tmp_path,
        {X: X_BASE, "analysis/other.py": b"other = 1\n"},
        {X: X_FIXED, "analysis/other.py": b"other = 2\n"},
    )
    run_dir = _stage(project, patch, request=_request(targets=[X, "analysis/other.py"]))
    result = _run_gate(run_dir)
    assert result.returncode == 0, result.stderr
    targets = json.loads((run_dir / PLAN).read_text(encoding="utf-8"))["targets"]
    assert [item["path"] for item in targets] == ["analysis/other.py", X]
    assert [item["new_sha256"] for item in targets] == [_sha(b"other = 2\n"), _sha(X_FIXED)]


def test_project_files_are_byte_identical_after_a_pass(tmp_path):
    project = _project(tmp_path)
    patch = _fix(tmp_path)
    run_dir = _stage(project, patch)
    before = snapshot_tree(project, exclude=["runs/"])
    assert _run_gate(run_dir).returncode == 0
    assert snapshot_tree(project, exclude=["runs/"]) == before
    assert (project / X).read_bytes() == X_BASE
    assert (run_dir / PATCH).read_bytes() == patch


def test_gate_writes_only_the_plan_and_the_two_logs(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    repo = project.parents[1]
    before = snapshot_tree(repo, exclude=[IN_RUN])
    assert _run_gate(run_dir).returncode == 0
    assert snapshot_tree(repo, exclude=[IN_RUN]) == before
    written = sorted(
        path.relative_to(run_dir).as_posix() for path in run_dir.rglob("*") if path.is_file()
    )
    assert written == sorted(
        [
            PATCH,
            "request.json",
            "targets.json",
            PLAN,
            "reports/verify.stderr.log",
            "reports/verify.stdout.log",
        ]
    )
    assert _copies(run_dir) == []


def test_verify_runs_only_in_the_temporary_copy(tmp_path):
    project = _project(tmp_path, {"tools/probe.py": PROBE})
    run_dir = _stage(
        project,
        _fix(tmp_path),
        request=_request(verify=[sys.executable, "tools/probe.py"], targets=[X, "tools/probe.py"]),
    )
    before = snapshot_tree(project, exclude=["runs/"])
    result = _run_gate(run_dir)
    assert result.returncode == 0, result.stderr
    log = (run_dir / "reports" / "verify.stdout.log").read_text(encoding="utf-8")
    assert re.search(r"^probe ok \.check-[a-z0-9_]+$", log, flags=re.MULTILINE), log
    assert not list(project.rglob("marker.txt"))
    assert not list(project.rglob("created_by_verify.txt"))
    assert _copies(run_dir) == []
    assert snapshot_tree(project, exclude=["runs/"]) == before


# ----------------------------------------------------------------------------
# the gate process: the patch fails (exit 1)
# ----------------------------------------------------------------------------


def test_not_a_unified_diff_fails_with_1_and_writes_no_plan(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, b"```diff\n" + _fix(tmp_path) + b"```\n")
    result = _run_gate(run_dir)
    assert result.returncode == 1
    assert "not a unified diff" in result.stderr
    assert not (run_dir / PLAN).exists()
    assert _copies(run_dir) == []


@pytest.mark.parametrize("body", [b"", b"\n\n", b"   \n"])
def test_empty_patch_fails_with_1(tmp_path, body):
    project = _project(tmp_path)
    run_dir = _stage(project, body)
    result = _run_gate(run_dir)
    assert result.returncode == 1
    assert "is empty" in result.stderr
    assert not (run_dir / "reports").exists()


def test_missing_patch_fails_with_1(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    (run_dir / PATCH).unlink()
    result = _run_gate(run_dir)
    assert result.returncode == 1
    assert f"{PATCH} is missing" in result.stderr


def test_patch_file_that_is_a_symlink_is_refused(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    elsewhere = tmp_path / "elsewhere.patch"
    elsewhere.write_bytes((run_dir / PATCH).read_bytes())
    (run_dir / PATCH).unlink()
    (run_dir / PATCH).symlink_to(elsewhere)
    result = _run_gate(run_dir)
    assert result.returncode == 3
    assert "is a symlink" in result.stderr
    assert not (run_dir / "reports").exists()


def test_patch_that_does_not_apply_fails_with_1(tmp_path):
    project = _project(tmp_path)
    other_base = b"def status():\n    raise NotImplementedError\n"
    run_dir = _stage(project, _fix(tmp_path, before=other_base))
    result = _run_gate(run_dir)
    assert result.returncode == 1
    assert "does not apply to analysis/x.py" in result.stderr
    assert "not in the file" in result.stderr
    assert not (run_dir / "reports").exists()
    assert (project / X).read_bytes() == X_BASE


def test_verify_failure_fails_the_gate_and_keeps_the_logs(tmp_path):
    project = _project(tmp_path)
    verify = [sys.executable, "-c", "raise SystemExit(3)"]
    run_dir = _stage(project, _fix(tmp_path), request=_request(verify=verify))
    result = _run_gate(run_dir)
    assert result.returncode == 1
    assert "verify exited with code 3" in result.stderr
    assert (run_dir / "reports" / "verify.stdout.log").is_file()
    assert (run_dir / "reports" / "verify.stderr.log").is_file()
    assert not (run_dir / PLAN).exists()
    assert _copies(run_dir) == []


def test_output_of_a_failed_verify_reaches_the_gate_stderr(tmp_path):
    fails = "import sys\nprint('assert failed: status is still wrong')\nsys.exit(1)\n"
    project = _project(tmp_path, {"tools/fails.py": fails})
    run_dir = _stage(
        project,
        _fix(tmp_path),
        request=_request(verify=[sys.executable, "tools/fails.py"], targets=[X, "tools/fails.py"]),
    )
    result = _run_gate(run_dir)
    assert result.returncode == 1
    assert "assert failed: status is still wrong" in result.stderr
    assert result.stderr.rstrip().endswith("verify exited with code 1")


def test_gate_refuses_a_patch_that_adds_a_key_and_does_not_print_it(tmp_path):
    key = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    added = (
        f"diff --git a/{X} b/{X}\n--- a/{X}\n+++ b/{X}\n@@ -1,2 +1,3 @@\n"
        f" def status():\n+API_KEY = \"{key}\"\n-    return 'wrong'\n+    return 'right'\n"
    ).encode()
    project = _project(tmp_path)
    run_dir = _stage(project, added)
    result = _run_gate(run_dir)
    assert result.returncode == 3
    assert f"{X}: an added line holds a key or a password" in result.stderr
    assert key not in result.stderr and key not in result.stdout
    assert not (run_dir / PLAN).exists()


@pytest.mark.parametrize(
    "line",
    [
        "    token = get_token(request)",
        '    name = "sk-learning-rate-schedule-for-the-model"',  # letters only
        '    password = "short"',
        "    SECRET_PATH = settings.secret_path",
    ],
)
def test_ordinary_code_is_not_taken_for_a_key(tmp_path, line):
    patch = (
        f"diff --git a/{X} b/{X}\nindex 1111111..2222222 100644\n"
        f"--- a/{X}\n+++ b/{X}\n@@ -1,2 +1,3 @@\n def status():\n+{line}\n"
        "-    return 'wrong'\n+    return 'right'\n"
    ).encode()
    project = _project(tmp_path)
    run_dir = _stage(project, patch)
    assert _run_gate(run_dir).returncode == 0


def test_a_key_in_an_unchanged_context_line_is_refused_too(tmp_path):
    """The patch file keeps its context lines. So they may hold no key either."""

    base = f'API_KEY = "{"sk-" + "z9y8x7w6v5u4t3s2r1q0"}"\ndef status():\n    return "wrong"\n'
    fixed = base.replace('"wrong"', '"right"')
    project = _project(tmp_path, {X: base})
    patch = _fix(tmp_path, before=base.encode(), after=fixed.encode())
    run_dir = _stage(project, patch)
    result = _run_gate(run_dir)
    assert result.returncode == 3
    assert f"{X}: a context line holds a key or a password" in result.stderr
    assert not (run_dir / PLAN).exists()


# ----------------------------------------------------------------------------
# the gate process: refused for safety (exit 3)
# ----------------------------------------------------------------------------


_OUTSIDE = [
    "analysis/other.py",  # exists, but is not a target
    "docs/new.py",  # does not exist and is not a target
    "agent.json",
    "opencode.json",
    "GOAL.md",
    ".magnolia/entries/x.md",
    "inbox/x.md",
    "runs/2026-11-27_old/control/protocol.json",
    "runs/2026-11-27_old/work/change.patch",
    "/etc/passwd",
    "analysis/../../x.py",
    "alias/x.py",  # a folder that is a symlink to analysis/
]


def test_patch_path_outside_the_targets_is_refused(tmp_path):
    project = _project(tmp_path)
    (project / "alias").symlink_to(project / "analysis", target_is_directory=True)
    # The definition files exist, so the definition rule, not their absence,
    # is what refuses them at the gate. The target list refuses them again.
    for relative in (
        "opencode.json",
        ".magnolia/entries/x.md",
        "inbox/x.md",
        "runs/2026-11-27_old/control/protocol.json",
        "runs/2026-11-27_old/work/change.patch",
    ):
        _write(project / relative, b"content\n")
    patch = _fix(tmp_path)
    run_dir = _stage(project, patch)
    before = snapshot_tree(project, exclude=[IN_PROJECT])
    for target in _OUTSIDE:
        (run_dir / PATCH).write_bytes(_retarget(patch, target))
        result = _run_gate(run_dir)
        assert result.returncode == 3, (target, result.stdout, result.stderr)
        assert target in result.stderr, (target, result.stderr)
        assert not (run_dir / PLAN).exists()
    assert snapshot_tree(project, exclude=[IN_PROJECT]) == before


def test_whole_patch_is_refused_when_one_file_is_outside_the_targets(tmp_path):
    agent_before = b'{"enabled": true}\n'
    agent_after = b'{"enabled": true, "auto_execute": true}\n'
    project = _project(tmp_path, {"agent.json": agent_before})
    patch = _git_diff(
        tmp_path,
        {X: X_BASE, "agent.json": agent_before},
        {X: X_FIXED, "agent.json": agent_after},
    )
    run_dir = _stage(project, patch)
    before = snapshot_tree(project, exclude=["runs/"])
    result = _run_gate(run_dir)
    assert result.returncode == 3
    assert "refused, patch path 'agent.json'" in result.stderr
    assert "defines the project or its permissions" in result.stderr
    assert not (run_dir / PLAN).exists()
    assert snapshot_tree(project, exclude=["runs/"]) == before


@pytest.mark.parametrize(
    "kind, expected",
    [
        ("extra-target-in-targets.json", 2),
        ("request-names-other-targets", 2),
        ("unknown-field-in-request", 3),
        ("symlinked-target", 3),
        ("hash-with-a-trailing-newline", 2),
        ("target-too-large-to-copy", 2),
    ],
)
def test_inputs_that_disagree_with_the_approved_request_are_refused(tmp_path, kind, expected):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    request = json.loads((run_dir / "request.json").read_text(encoding="utf-8"))
    targets = json.loads((run_dir / "targets.json").read_text(encoding="utf-8"))
    if kind == "extra-target-in-targets.json":
        targets["targets"].append({"path": "agent.json", "sha256": "0" * 64, "bytes": 1})
    elif kind == "request-names-other-targets":
        request["targets"] = ["analysis/other.py", X]
    elif kind == "unknown-field-in-request":
        request["extra"] = 1
    elif kind == "hash-with-a-trailing-newline":
        targets["targets"][0]["sha256"] += "\n"
    elif kind == "target-too-large-to-copy":
        targets["targets"][0]["bytes"] = MAX_TARGET_BYTES + 1
    else:
        (project / "alias").symlink_to(project / "analysis", target_is_directory=True)
        request["targets"] = ["alias/x.py"]
        targets["targets"][0]["path"] = "alias/x.py"
    (run_dir / "request.json").write_text(json.dumps(request), encoding="utf-8")
    (run_dir / "targets.json").write_text(json.dumps(targets), encoding="utf-8")
    result = _run_gate(run_dir)
    assert result.returncode == expected, result.stderr
    assert not (run_dir / PLAN).exists()


def test_target_changed_after_the_request_is_refused(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    (project / X).write_bytes(X_BASE + b"# edited after the request\n")
    result = _run_gate(run_dir)
    assert result.returncode == 3
    assert "target changed after the request was approved: analysis/x.py" in result.stderr
    assert not (run_dir / PLAN).exists()
    assert (project / X).read_bytes() == X_BASE + b"# edited after the request\n"


def test_target_deleted_after_the_request_is_refused(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    (project / X).unlink()
    result = _run_gate(run_dir)
    assert result.returncode == 3
    assert "target must be an existing regular file: analysis/x.py" in result.stderr
    assert not (run_dir / PLAN).exists()


def test_target_replaced_by_a_symlink_after_the_request_is_refused(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    # The link points at a file with the very same bytes, so the base hash holds.
    (project / "docs" / "x_copy.py").write_bytes(X_BASE)
    (project / X).unlink()
    (project / X).symlink_to(project / "docs" / "x_copy.py")
    result = _run_gate(run_dir)
    assert result.returncode == 3
    # The request rule runs again in the gate, on the file as it is now.
    assert "target may not go through a symlink: analysis/x.py" in result.stderr
    assert not (run_dir / PLAN).exists()


def test_plan_of_an_earlier_run_does_not_outlive_a_failed_check(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    assert _run_gate(run_dir).returncode == 0
    assert (run_dir / PLAN).is_file()
    (project / X).write_bytes(X_BASE + b"# edited after the request\n")
    assert _run_gate(run_dir).returncode == 3
    assert not (run_dir / PLAN).exists()


# ----------------------------------------------------------------------------
# the verify command: its environment, its timeout, its logs
# ----------------------------------------------------------------------------


def test_verify_command_gets_no_credential_variable(tmp_path, monkeypatch):
    monkeypatch.setenv("PILOT_API_KEY", "sk-pilotsecretvalue0000")
    project = _project(tmp_path, {"tools/env_probe.py": ENV_PROBE})
    run_dir = _stage(
        project,
        _fix(tmp_path),
        request=_request(
            verify=[sys.executable, "tools/env_probe.py"], targets=[X, "tools/env_probe.py"]
        ),
    )
    result = _run_gate(run_dir)
    assert result.returncode == 0, result.stderr
    log = (run_dir / "reports" / "verify.stdout.log").read_text(encoding="utf-8")
    assert "credential variables seen: []" in log
    for path in run_dir.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            assert "sk-pilotsecretvalue0000" not in text, path


def test_verify_log_with_a_planted_secret_is_redacted(tmp_path):
    prints_key = 'print(\'API_KEY = "sk-abcdefghijklmnopqrstuvwx"\')\n'
    project = _project(tmp_path, {"tools/prints_key.py": prints_key})
    run_dir = _stage(
        project,
        _fix(tmp_path),
        request=_request(
            verify=[sys.executable, "tools/prints_key.py"], targets=[X, "tools/prints_key.py"]
        ),
    )
    assert _run_gate(run_dir).returncode == 0
    log = (run_dir / "reports" / "verify.stdout.log").read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnopqrstuvwx" not in log
    assert "<redacted>" in log


def test_slow_verify_is_killed_at_the_pack_timeout(tmp_path):
    project = _project(tmp_path, {"tools/slow.py": SLOW})
    run_dir = _slow_run(tmp_path, project)
    pack = json.loads(PACK_PATH.read_text(encoding="utf-8"))
    pack["verify_timeout_seconds"] = 2
    pack_copy = tmp_path / "pack-copy.json"
    pack_copy.write_text(json.dumps(pack), encoding="utf-8")

    def started() -> bool:
        return (run_dir / "verify.pid").exists()

    process = _start_gate(run_dir, env={"MAGNOLIA_CHANGE_PACK": str(pack_copy)})
    started_at = time.monotonic()
    try:
        assert _wait_until(started), "the verify command never started"
        pid = _verify_pid(run_dir)
        _out, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
    elapsed = time.monotonic() - started_at
    assert process.returncode == 1
    assert "verify timed out after 2 seconds" in err
    assert elapsed < 10
    assert _wait_until(lambda: not _running(pid), seconds=5), "the verify command is still running"
    assert _copies(run_dir) == []
    assert not (run_dir / PLAN).exists()


def test_timeout_of_the_pack_is_read_from_the_pack():
    assert verify_timeout({}) == 300
    assert verify_timeout({"verify_timeout_seconds": 2}) == 2
    for bad in (0, -1, True, "300", 2.5):
        with pytest.raises(CheckError) as refused:
            verify_timeout({"verify_timeout_seconds": bad})
        assert refused.value.code == 2


# ----------------------------------------------------------------------------
# the gate process: stop, kill, usage
# ----------------------------------------------------------------------------


def test_sigterm_during_verify_stops_the_verify_command_and_leaves_no_copy(tmp_path):
    project = _project(tmp_path, {"tools/slow.py": SLOW})
    run_dir = _slow_run(tmp_path, project)

    def started() -> bool:
        return (run_dir / "verify.pid").exists()

    process = _start_gate(run_dir)
    try:
        assert _wait_until(started), "the verify command never started"
        pid = _verify_pid(run_dir)
        assert _wait_until(lambda: _running(pid))
        process.send_signal(signal.SIGTERM)
        _out, err = process.communicate(timeout=15)
    finally:
        _kill_quietly(process)
        _kill_pid(run_dir)
    assert process.returncode == 1
    assert "check stopped: SIGTERM" in err
    assert _copies(run_dir) == []
    assert not (run_dir / PLAN).exists()
    assert _wait_until(lambda: not _running(pid), seconds=5), "the verify command survived the stop"


def test_sigkill_of_the_gate_kills_the_verify_command(tmp_path):
    project = _project(tmp_path, {"tools/slow.py": SLOW})
    run_dir = _slow_run(tmp_path, project)

    def started() -> bool:
        return (run_dir / "verify.pid").exists()

    process = _start_gate(run_dir)
    try:
        assert _wait_until(started), "the verify command never started"
        pid = _verify_pid(run_dir)
        assert _wait_until(lambda: _running(pid))
        process.kill()
        process.communicate(timeout=15)
        assert process.returncode == -signal.SIGKILL
    finally:
        _kill_quietly(process)
    # A SIGKILL leaves no time to remove the copy. The command must still end.
    assert _wait_until(lambda: not _running(pid), seconds=5), "the verify command outlived the gate"
    _kill_pid(run_dir)


def _kill_quietly(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.kill()
        process.communicate(timeout=15)


def _kill_pid(run_dir: Path) -> None:
    """End the verify command of a failed test, so no test leaves a process behind.

    The pid comes from a file. The process is killed only when its command
    line is the one this test started.
    """

    if not (run_dir / "verify.pid").exists():
        return
    try:
        pid = _verify_pid(run_dir)
        command = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return
    if b"tools/slow.py" in command:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize("arguments", [[], ["nope"], ["check", "extra"]])
def test_unknown_command_or_argument_exits_2(tmp_path, arguments):
    result = subprocess.run(
        [sys.executable, "-m", "router_runner.change_tools", *arguments],
        cwd=str(tmp_path),
        env=_gate_environment(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 2
    assert "usage: python -m router_runner.change_tools check|apply|rollback|confirm|confirm-rollback" in result.stderr


@pytest.mark.parametrize("missing", ["MAGNOLIA_RUN_DIR", "MAGNOLIA_PROJECT_DIR"])
def test_missing_environment_exits_2_and_writes_nothing(tmp_path, missing):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    before = snapshot_tree(project)
    result = _run_gate(run_dir, env={missing: None})
    assert result.returncode == 2
    assert missing in result.stderr
    assert snapshot_tree(project) == before


def test_run_directory_outside_the_project_exits_2(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    result = _run_gate(run_dir, env={"MAGNOLIA_PROJECT_DIR": str(elsewhere)})
    assert result.returncode == 2
    assert "not inside the project directory" in result.stderr
    assert not (run_dir / PLAN).exists()


def test_stale_copy_of_a_killed_gate_is_removed_and_a_fresh_one_is_left(tmp_path):
    project = _project(tmp_path)
    run_dir = _stage(project, _fix(tmp_path))
    stale = run_dir / ".check-stale"
    stale.mkdir()
    (stale / "analysis").mkdir()
    (stale / "analysis" / "x.py").write_bytes(X_BASE)
    two_hours_ago = time.time() - 7200
    os.utime(stale, (two_hours_ago, two_hours_ago))
    fresh = run_dir / ".check-fresh"
    fresh.mkdir()
    assert _run_gate(run_dir).returncode == 0
    assert not stale.exists()
    assert fresh.is_dir()
