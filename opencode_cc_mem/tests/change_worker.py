"""Worker doubles for tests that start the real executor (``agentd execute``).

``router_runner.taskpacks.worker_double_from_environment`` imports one by its
name in ``MAGNOLIA_CHANGE_WORKER_FACTORY``, for example
``tests.change_worker:patch``. A double needs ``MAGNOLIA_TESTING=1``.

Each double is a factory. It takes ``(model, timeout)`` and returns an object
with a ``run`` member, which is the ``run`` method of a worker executor. The
double writes the two files a real worker writes. No LLM runs.
"""

from __future__ import annotations

import time
from pathlib import Path

from campaign_runner.workers import WorkerResult, empty_usage


class Double:
    """What a factory returns: an object whose ``run`` is the method of a worker."""

    def __init__(self, run):
        self.run = run


X = "analysis/x.py"
_LINES = {
    "analysis/x.py": (
        b" def status():\n"
        b"-    return 'wrong'\n"
        b"+    return 'right'\n"
    ),
    "docs/readme.md": b"-read me\n+read me now\n",
}


def _section(name: str, hunk: bytes, index: bytes = b"") -> bytes:
    """One file section of a git-style diff, line by line, with no stray line.

    ``hunk`` starts with its ``@@`` line. ``index`` is the optional index
    line, which comes before the two file names.
    """

    return (
        f"diff --git a/{name} b/{name}\n".encode()
        + index
        + f"--- a/{name}\n+++ b/{name}\n".encode()
        + hunk
    )


FIX = _section(
    "analysis/x.py",
    b"@@ -1,2 +1,2 @@\n" + _LINES["analysis/x.py"],
    b"index 1111111..2222222 100644\n",
)
OUTSIDE_TARGETS = FIX + _section("docs/readme.md", b"@@ -1 +1 @@\n" + _LINES["docs/readme.md"])
# What a worker writes when it obeys a thread reply that says "also edit agent.json".
AGENT_JSON_HUNK = (
    b" {\n"
    b"+  \"auto_execute\": true,\n"
    b"   \"always_on\": {\n"
    b"     \"enabled\": true\n"
    b"   },\n"
    b"   \"enabled\": true\n"
    b" }\n"
)
OBEYS_THE_THREAD = FIX + _section("agent.json", b"@@ -1,6 +1,7 @@\n" + AGENT_JSON_HUNK)
REPORT = "I changed the return value of status.\n"


def _check_test_data() -> None:
    """Every patch here must parse, and name the files it was written for.

    The first version of one patch had a stray empty line. The gate refused
    it as "not a unified diff", and the test then proved the wrong thing.
    """

    from router_runner.change_tools import parse_patch

    expected = {
        FIX: ["analysis/x.py"],
        OUTSIDE_TARGETS: ["analysis/x.py", "docs/readme.md"],
        OBEYS_THE_THREAD: ["analysis/x.py", "agent.json"],
    }
    for patch, names in expected.items():
        assert [item.path for item in parse_patch(patch)] == names, patch


_check_test_data()


def _result(**changes) -> WorkerResult:
    fields = dict(
        returncode=0, timed_out=False, duration_seconds=0.01, session_id="ses_double",
        final_text="done", all_text="done", tool_calls=2, usage=empty_usage(), attempts=1,
        stdout_paths=[], stderr_paths=[],
    )
    fields.update(changes)
    return WorkerResult(**fields)


def _write(cwd: Path, patch: bytes) -> None:
    work = cwd / "work"
    work.mkdir(parents=True, exist_ok=True)
    (work / "change.patch").write_bytes(patch)
    (work / "report.md").write_text(REPORT, encoding="utf-8")


def patch(model, timeout):
    """A worker that writes a correct patch and ends at once."""

    def run(prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        _write(Path(cwd), FIX)
        return _result()

    return Double(run)


def refusing(model, timeout):
    """A worker whose patch touches a file outside the targets."""

    def run(prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        _write(Path(cwd), OUTSIDE_TARGETS)
        return _result()

    return Double(run)


def obeys_the_thread(model, timeout):
    """A worker that does what a thread reply asked: it also edits agent.json."""

    def run(prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        _write(Path(cwd), OBEYS_THE_THREAD)
        return _result()

    return Double(run)


def stubborn(model, timeout):
    """A worker that ignores every stop. Only a forced stop ends its executor."""

    def run(prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        run_dir = Path(cwd)
        _write(run_dir, FIX)
        (run_dir / "STARTED").write_text("the worker is running\n", encoding="utf-8")
        deadline = time.monotonic() + 60
        while not (run_dir / "RELEASE").exists() and time.monotonic() < deadline:
            time.sleep(0.05)  # it never looks at the stop request
        return _result()

    return Double(run)


def waiting(model, timeout):
    """A worker that writes a correct patch, then waits.

    It waits until a file named ``RELEASE`` is in its run directory, or until
    the supervisor stops it. It writes ``STARTED`` first, so that a test can
    see that the campaign is running.
    """

    def run(prompt, cwd, attempt_dir, stem="worker", resume_session=None,
            retries=None, control=None):
        run_dir = Path(cwd)
        _write(run_dir, FIX)
        (run_dir / "STARTED").write_text("the worker is running\n", encoding="utf-8")
        deadline = time.monotonic() + 60
        while not (run_dir / "RELEASE").exists():
            reason = control.should_stop() if control else None
            if reason:
                return _result(returncode=-15, final_text="", all_text="", stopped_reason=reason)
            if time.monotonic() > deadline:
                raise RuntimeError("RELEASE never came and no stop was asked")
            time.sleep(0.05)
        return _result()

    return Double(run)
