"""``change_tools``: the gate of a bounded change, and the tools that apply it.

Usage::

    python -m router_runner.change_tools check

``check`` is the gate of the ``make_change`` stage. The campaign supervisor
starts it in the run directory (``campaign_runner/gates.py``) with
``MAGNOLIA_RUN_DIR`` and ``MAGNOLIA_PROJECT_DIR`` in the environment. It reads
three files:

- ``request.json`` and ``targets.json``: the approved request and the base hash
  of every target. The task pack copies them into the run directory.
- ``work/change.patch``: the patch the worker wrote.

It passes only when every step passes. It stops at the first step that fails.

1. The patch is a unified diff that only changes the text of existing files.
2. Every path in the patch is a clean path relative to the project, does not
   define the project or its permissions, and is a target. A target is a real
   file: the request rule, which runs again here, refuses a symlink.
3. No line of the patch holds a key or a password.
4. Every target still has the base hash of the request.
5. The patch applies to the current content of the targets.
6. The ``verify`` command of the request exits 0 in a temporary copy.

The temporary copy holds the targets at their project-relative paths. The
``verify`` command runs with that copy as its working directory. A relative
path in it sees the patched targets and nothing else of the project. The copy
is ``<run_dir>/.check-*/``. It is removed on every exit: pass, fail, timeout
and stop.

On success ``check`` writes ``reports/apply-plan.json`` (plan A.4) and the two
logs of ``verify``. It writes only inside the run directory. It never changes a
project file.

Exit codes (plan A.9): 0 pass; 1 the patch or ``verify`` failed; 2 usage or
configuration error; 3 refused for safety; 4 internal error.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from campaign_runner.gates import write_receipt
from campaign_runner.process import stop_process_group
from campaign_runner.security import redact_paths, redact_secrets
from campaign_runner.state import utc_now

from .apply_change import (
    APPLY_RECEIPT,
    BACKUP_DIR,
    ROLLBACK_RECEIPT,
    ApplyError,
    ApplyPlan,
    find_apply_campaign,
    find_make_campaign,
    load_apply_context,
    load_apply_pack,
    load_apply_plan,
    load_apply_request,
)
from .bounded_change import load_pack
from .change_request import ChangeRequest, ChangeRequestError, check_path, has_symlink_component

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_INTERNAL = 4

CHECK_COMMAND = "check"
APPLY_COMMAND = "apply"
ROLLBACK_COMMAND = "rollback"
CONFIRM_COMMAND = "confirm"
CONFIRM_ROLLBACK_COMMAND = "confirm-rollback"
COMMANDS = (
    CHECK_COMMAND,
    APPLY_COMMAND,
    ROLLBACK_COMMAND,
    CONFIRM_COMMAND,
    CONFIRM_ROLLBACK_COMMAND,
)
PATCH = "work/change.patch"
PLAN = "reports/apply-plan.json"
VERIFY_STDOUT = "verify.stdout.log"
VERIFY_STDERR = "verify.stderr.log"
DEFAULT_VERIFY_TIMEOUT = 300
MAX_PATCH_BYTES = 8 * 1024 * 1024
# The gate copies every target. A larger target cannot be checked this way.
MAX_TARGET_BYTES = 64 * 1024 * 1024
_TMP_PREFIX = ".check-"
# No gate process lives longer than the stage timeout (900 s in the pack). A
# copy older than this belongs to a gate that was killed.
_STALE_SECONDS = 3600
_TAIL_CHARS = 600
_STOP_GRACE_SECONDS = 1.0
_CREDENTIAL = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL")

# Set by the signal handler of the command line. A library caller leaves it empty.
_STOP: list[str] = []


class PatchFormatError(ValueError):
    """The file is not a unified diff that changes the text of existing files."""


class PatchApplyError(ValueError):
    """A hunk does not fit the current content of its file."""


class CheckError(Exception):
    """``check`` stops here. ``code`` is an exit code of plan A.9."""

    def __init__(self, code: int, errors: Sequence[str]) -> None:
        super().__init__("; ".join(errors))
        self.code = code
        self.errors = list(errors)


# --------------------------------------------------------------------------
# Unified diff: parse and apply
# --------------------------------------------------------------------------

_HUNK_HEADER = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?$")
_HEX = re.compile(r"[0-9a-f]{64}")
_DIFF_GIT = b"diff --git "
_NO_NEWLINE = b"\\"
# git headers that do more than change the text of a file
_OTHER_OPERATIONS = (
    b"old mode ",
    b"new mode ",
    b"new file mode ",
    b"deleted file mode ",
    b"similarity index ",
    b"dissimilarity index ",
    b"rename from ",
    b"rename to ",
    b"copy from ",
    b"copy to ",
    b"Binary files ",
    b"GIT binary patch",
)


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    old_lines: tuple[bytes, ...]  # without the newline
    new_lines: tuple[bytes, ...]  # without the newline
    added_lines: tuple[bytes, ...]  # the "+" lines only
    old_no_newline: bool  # the last old line has no newline
    new_no_newline: bool  # the last new line has no newline


@dataclass(frozen=True)
class FilePatch:
    path: str  # relative to the project
    hunks: tuple[Hunk, ...]


def parse_patch(data: bytes) -> list[FilePatch]:
    """Parse a git-style unified diff. Byte-exact: nothing is decoded.

    Every line must belong to the diff. Text around it (a code fence, a note)
    is an error. Blank lines at both ends are ignored.
    """

    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    while lines and lines[-1] == b"":
        lines.pop()
    while lines and lines[0] == b"":
        lines.pop(0)
    if not lines:
        raise PatchFormatError("the patch is empty")
    files: list[FilePatch] = []
    index = 0
    announced: bytes | None = None  # the file of the last 'diff --git' line
    while index < len(lines):
        line = lines[index]
        number = index + 1
        if line.startswith(_DIFF_GIT):
            if announced is not None:
                raise PatchFormatError(f"line {number}: a 'diff --git' line has no file section")
            announced = _announced_path(line, number)
            index += 1
            continue
        if line.startswith(b"index "):
            if index + 1 >= len(lines) or not lines[index + 1].startswith(b"--- "):
                raise PatchFormatError(f"line {number}: an index line needs a file header after it")
            index += 1
            continue
        for prefix in _OTHER_OPERATIONS:
            if line.startswith(prefix):
                raise PatchFormatError(
                    f"line {number}: the patch does more than change text: {_show(line)}"
                )
        if not line.startswith(b"--- "):
            raise PatchFormatError(f"line {number}: not a unified diff: {_show(line)}")
        if index + 1 >= len(lines) or not lines[index + 1].startswith(b"+++ "):
            raise PatchFormatError(f"line {number}: a file header needs a '+'+' line after it")
        path = _header_path(lines[index][4:], lines[index + 1][4:], number)
        if announced is not None and announced != path.encode("utf-8"):
            raise PatchFormatError(
                f"line {number}: the file name differs from the 'diff --git' line: "
                f"{_show(announced)}"
            )
        announced = None
        index += 2
        hunks: list[Hunk] = []
        while index < len(lines) and lines[index].startswith(b"@@ "):
            hunk, index = _parse_hunk(lines, index)
            hunks.append(hunk)
        if not hunks:
            raise PatchFormatError(f"line {number}: the file section of {path} has no hunk")
        files.append(FilePatch(path=path, hunks=tuple(hunks)))
    seen: set[str] = set()
    for patch in files:
        if patch.path in seen:
            raise PatchFormatError(f"the patch has two sections for {patch.path}")
        seen.add(patch.path)
    return files


def _show(line: bytes) -> str:
    return repr(line[:80].decode("utf-8", errors="replace"))


def _announced_path(line: bytes, number: int) -> bytes:
    """The file that a ``diff --git a/<path> b/<path>`` line announces."""

    old, _separator, new = line[len(_DIFF_GIT) :].partition(b" ")
    if old.startswith(b"a/") and new.startswith(b"b/"):
        old, new = old[2:], new[2:]
    if not old or old != new:
        raise PatchFormatError(f"line {number}: cannot read the file name of a 'diff --git' line")
    return old


def _path_token(value: bytes, number: int) -> bytes:
    path, _tab, _stamp = value.partition(b"\t")
    if not path or path.startswith(b'"'):
        raise PatchFormatError(f"line {number}: cannot read the file name of a header")
    return path


def _header_path(old: bytes, new: bytes, number: int) -> str:
    old_path = _path_token(old, number)
    new_path = _path_token(new, number)
    if b"/dev/null" in (old_path, new_path):
        raise PatchFormatError(
            f"line {number}: the patch creates or deletes a file; "
            "only changes to existing targets are allowed"
        )
    if old_path.startswith(b"a/") and new_path.startswith(b"b/"):
        old_path, new_path = old_path[2:], new_path[2:]
    if old_path != new_path:
        raise PatchFormatError(f"line {number}: the patch renames a file")
    try:
        return old_path.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchFormatError(f"line {number}: the file name is not UTF-8") from exc


def _parse_hunk(lines: Sequence[bytes], index: int) -> tuple[Hunk, int]:
    number = index + 1
    match = _HUNK_HEADER.match(lines[index])
    if not match:
        raise PatchFormatError(f"line {number}: malformed hunk header: {_show(lines[index])}")
    old_start = int(match.group(1))
    old_count = int(match.group(2)) if match.group(2) is not None else 1
    new_start = int(match.group(3))
    new_count = int(match.group(4)) if match.group(4) is not None else 1
    counts_are_absurd = (old_count == 0 and new_count == 0) or (old_count and not old_start)
    if counts_are_absurd or (new_count and not new_start):
        raise PatchFormatError(f"line {number}: malformed hunk header: {_show(lines[index])}")
    index += 1
    old_lines: list[bytes] = []
    new_lines: list[bytes] = []
    added_lines: list[bytes] = []
    old_no_newline = new_no_newline = False
    last = ""  # the kind of the line read last: both, old or new
    while len(old_lines) < old_count or len(new_lines) < new_count:
        if index >= len(lines):
            raise PatchFormatError(f"line {number}: the hunk is shorter than its header says")
        line = lines[index]
        index += 1
        tag, text = line[:1], line[1:]
        if line == b"":
            # Some editors cut the space of an empty context line.
            tag, text = b" ", b""
        if tag == b" ":
            if len(old_lines) >= old_count or len(new_lines) >= new_count:
                raise PatchFormatError(f"line {index}: the hunk is longer than its header says")
            old_lines.append(text)
            new_lines.append(text)
            last = "both"
        elif tag == b"-":
            if len(old_lines) >= old_count:
                raise PatchFormatError(f"line {index}: the hunk is longer than its header says")
            old_lines.append(text)
            last = "old"
        elif tag == b"+":
            if len(new_lines) >= new_count:
                raise PatchFormatError(f"line {index}: the hunk is longer than its header says")
            new_lines.append(text)
            added_lines.append(text)
            last = "new"
        else:
            raise PatchFormatError(f"line {index}: not a diff line: {_show(line)}")
        if index < len(lines) and lines[index].startswith(_NO_NEWLINE):
            index += 1
            # The marker belongs to the line read last. That line must be the
            # last of its side: a line without newline has no line after it.
            if last == "both":
                if len(old_lines) < old_count or len(new_lines) < new_count:
                    raise PatchFormatError(
                        f"line {index}: a line without newline is not the last line"
                    )
                old_no_newline = new_no_newline = True
            elif last == "old":
                if len(old_lines) < old_count:
                    raise PatchFormatError(
                        f"line {index}: a line without newline is not the last line"
                    )
                old_no_newline = True
            else:
                if len(new_lines) < new_count:
                    raise PatchFormatError(
                        f"line {index}: a line without newline is not the last line"
                    )
                new_no_newline = True
    return (
        Hunk(
            old_start=old_start,
            old_count=old_count,
            new_start=new_start,
            new_count=new_count,
            old_lines=tuple(old_lines),
            new_lines=tuple(new_lines),
            added_lines=tuple(added_lines),
            old_no_newline=old_no_newline,
            new_no_newline=new_no_newline,
        ),
        index,
    )


def _split_lines(body: bytes) -> tuple[list[bytes], bool]:
    """The lines without their newline, and whether the last line has one."""

    if body == b"":
        return [], False
    ends_with_newline = body.endswith(b"\n")
    lines = body.split(b"\n")
    if ends_with_newline:
        lines.pop()
    return lines, ends_with_newline


def _join(lines: Sequence[bytes], last_has_newline: bool) -> bytes:
    if not lines:
        return b""
    body = b"\n".join(lines)
    return body + b"\n" if last_has_newline else body


def _slice(lines: Sequence[bytes], pos: int, count: int, ends_with_newline: bool) -> bytes:
    """The bytes of ``count`` lines of the file, starting at ``pos``."""

    chunk = lines[pos : pos + count]
    if not chunk:
        return b""
    last_has_newline = ends_with_newline or pos + count < len(lines)
    return _join(chunk, last_has_newline)


def apply_file(base: bytes, patch: FilePatch) -> bytes:
    """Apply the hunks of one file to its base content. Byte-exact.

    A hunk is tried at its stated line first. When its old lines are not
    there, they are searched in the whole file. They must be found exactly
    once. Zero or several matches are an error: this gate never guesses.
    """

    lines, ends_with_newline = _split_lines(base)
    cursor = 0  # a later hunk never matches before the end of an earlier one
    drift = 0  # lines added so far: a stated line has moved by this much
    for number, hunk in enumerate(patch.hunks, 1):
        preimage = _join(hunk.old_lines, not hunk.old_no_newline)
        stated = hunk.old_start if hunk.old_count == 0 else hunk.old_start - 1
        expected = stated + drift
        matches = [
            pos
            for pos in range(cursor, len(lines) - hunk.old_count + 1)
            if _slice(lines, pos, hunk.old_count, ends_with_newline) == preimage
        ]
        if expected in matches:
            pos = expected
        elif len(matches) == 1:
            pos = matches[0]
        elif not matches:
            raise PatchApplyError(f"hunk {number}: its old lines are not in the file")
        else:
            raise PatchApplyError(
                f"hunk {number}: its old lines appear {len(matches)} times in the file"
            )
        at_end = pos + hunk.old_count == len(lines)
        if hunk.new_no_newline and not at_end:
            raise PatchApplyError(f"hunk {number}: a line without newline is not the last line")
        # An empty file has no last line, so a hunk may insert into it.
        if hunk.old_count == 0 and lines and at_end and not ends_with_newline:
            raise PatchApplyError(f"hunk {number}: it inserts after a last line without newline")
        lines[pos : pos + hunk.old_count] = hunk.new_lines
        if at_end:
            ends_with_newline = not hunk.new_no_newline
        cursor = pos + len(hunk.new_lines)
        drift += len(hunk.new_lines) - hunk.old_count
    return _join(lines, ends_with_newline)


# --------------------------------------------------------------------------
# Inputs of the gate
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    path: str
    sha256: str
    bytes: int


def load_targets(run_dir: Path) -> list[Target]:
    path = run_dir / "targets.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CheckError(EXIT_USAGE, [f"cannot read targets.json: {exc}"]) from exc
    except json.JSONDecodeError as exc:
        raise CheckError(EXIT_USAGE, [f"targets.json is not valid JSON: {exc}"]) from exc
    if (
        not isinstance(raw, dict)
        or raw.get("schema") != 1
        or not isinstance(raw.get("targets"), list)
        or not raw["targets"]
    ):
        raise CheckError(EXIT_USAGE, ["targets.json must hold schema 1 and a list of targets"])
    if set(raw) - {"schema", "targets", "created_at"}:
        raise CheckError(EXIT_USAGE, ["targets.json holds unknown fields"])
    targets: list[Target] = []
    for item in raw["targets"]:
        if not (
            isinstance(item, dict)
            and set(item) == {"path", "sha256", "bytes"}
            and isinstance(item["path"], str)
            and isinstance(item["sha256"], str)
            and _HEX.fullmatch(item["sha256"])
            and isinstance(item["bytes"], int)
            and not isinstance(item["bytes"], bool)
            and 0 <= item["bytes"] <= MAX_TARGET_BYTES
        ):
            raise CheckError(EXIT_USAGE, ["targets.json holds a malformed target"])
        targets.append(Target(item["path"], item["sha256"], item["bytes"]))
    return targets


def load_request(run_dir: Path, project: Path) -> ChangeRequest:
    path = run_dir / "request.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CheckError(EXIT_USAGE, [f"cannot read request.json: {exc}"]) from exc
    except json.JSONDecodeError as exc:
        raise CheckError(EXIT_USAGE, [f"request.json is not valid JSON: {exc}"]) from exc
    try:
        # The rule of the request runs again, on the files as they are now.
        return ChangeRequest.from_dict(raw, project)
    except ChangeRequestError as exc:
        raise CheckError(
            EXIT_REFUSED, [f"request.json does not hold for this project: {exc}"]
        ) from exc


def _load_inputs(run_dir: Path, project: Path) -> tuple[ChangeRequest, list[Target]]:
    request = load_request(run_dir, project)
    targets = load_targets(run_dir)
    if [target.path for target in targets] != list(request.targets):
        raise CheckError(EXIT_USAGE, ["targets.json does not list the targets of request.json"])
    return request, targets


def _read_patch(run_dir: Path) -> bytes:
    path = run_dir / PATCH
    if has_symlink_component(run_dir, PATCH):
        raise CheckError(EXIT_REFUSED, [f"{PATCH} is a symlink, not a regular file"])
    if not path.is_file():
        raise CheckError(EXIT_FAILED, [f"{PATCH} is missing"])
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CheckError(EXIT_FAILED, [f"cannot read {PATCH}: {exc}"]) from exc
    if not data.strip():
        raise CheckError(EXIT_FAILED, [f"{PATCH} is empty"])
    if len(data) > MAX_PATCH_BYTES:
        raise CheckError(EXIT_FAILED, [f"{PATCH} is larger than {MAX_PATCH_BYTES} bytes"])
    return data


def verify_timeout(pack: Mapping[str, Any]) -> int:
    """The timeout of the ``verify`` command: the pack field, else 300 seconds."""

    value = pack.get("verify_timeout_seconds", DEFAULT_VERIFY_TIMEOUT)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CheckError(
            EXIT_USAGE, ["the pack field verify_timeout_seconds must be a positive integer"]
        )
    return value


def _path_errors(files: Sequence[FilePatch], project: Path, target_paths: set[str]) -> list[str]:
    """The path rule of the request a second time, and the target list.

    ``load_request`` ran the full target rule on every target, on the files as
    they are now. A patch path that is a target has passed it. The symlink and
    regular-file properties are checked again in ``_base_bodies``, right before
    each target is read.
    """

    errors: list[str] = []
    for patch in files:
        try:
            relative, _resolved = check_path(project, patch.path)
            if relative not in target_paths:
                raise ChangeRequestError("path is not a target")
        except ChangeRequestError as exc:
            errors.append(f"refused, patch path {patch.path!r}: {exc}")
    return errors


def _base_bodies(targets: Sequence[Target], project: Path) -> dict[str, bytes]:
    """The current content of every target, read once. Refused when one changed."""

    bodies: dict[str, bytes] = {}
    errors: list[str] = []
    for target in targets:
        path = project / target.path
        if has_symlink_component(project, target.path) or not path.is_file():
            errors.append(f"target is no longer a regular file: {target.path}")
            continue
        try:
            body = path.read_bytes()
        except OSError as exc:
            errors.append(f"cannot read target {target.path}: {exc}")
            continue
        if hashlib.sha256(body).hexdigest() != target.sha256:
            errors.append(f"target changed after the request was approved: {target.path}")
            continue
        bodies[target.path] = body
    if errors:
        raise CheckError(EXIT_REFUSED, errors)
    return bodies


# A secret in a line of the patch. Only shapes that are keys with certainty
# are listed: a false refusal would stop a correct patch. The broad patterns of
# ``campaign_runner.security`` are not used here; they also match common code.
_SECRET_SHAPES = (
    re.compile(r"\bsk-(?=[A-Za-z0-9]*[0-9])[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-(?:proj|ant|svcacct)-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bolp_[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(
        r"(?i)\b\w*(?:api[_-]?key|secret|token|password|passwd)\w*"
        r"\s*[:=]\s*[\"'][A-Za-z0-9_/+=.-]{20,}[\"']"
    ),
)


def find_secret(files: Sequence[FilePatch]) -> str | None:
    """Name the first file of the patch whose lines hold a key or a password.

    The secret itself is never returned: the message goes into a receipt.
    ``None`` when the patch holds none.
    """

    for patch in files:
        for hunk in patch.hunks:
            for line in hunk.new_lines:
                text = line.decode("utf-8", errors="replace")
                if any(shape.search(text) for shape in _SECRET_SHAPES):
                    if line in hunk.added_lines:
                        return f"{patch.path}: an added line holds a key or a password"
                    return f"{patch.path}: a context line holds a key or a password"
    return None


def _apply_all(files: Sequence[FilePatch], bases: Mapping[str, bytes]) -> dict[str, bytes]:
    news = dict(bases)
    try:
        for patch in files:
            news[patch.path] = apply_file(bases[patch.path], patch)
    except PatchApplyError as exc:
        raise CheckError(EXIT_FAILED, [f"the patch does not apply to {patch.path}: {exc}"]) from exc
    return news


# --------------------------------------------------------------------------
# Temporary copy and the verify command
# --------------------------------------------------------------------------


def _remove_tree(path: Path) -> str | None:
    """Remove a file or a directory tree. Return an error text, or None when gone."""

    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    except OSError as exc:
        shutil.rmtree(path, ignore_errors=True)
        if path.is_symlink() or path.exists():
            return f"cannot remove {path.name}: {exc}"
    return None


def _remove_stale(run_dir: Path) -> list[str]:
    """Remove the copies of gate runs that were killed. Return the errors."""

    errors: list[str] = []
    now = time.time()
    for path in run_dir.glob(_TMP_PREFIX + "*"):
        try:
            age = now - path.lstat().st_mtime
        except OSError as exc:
            errors.append(f"cannot read the age of {path.name}: {exc}")
            continue
        if age >= _STALE_SECONDS:
            error = _remove_tree(path)
            if error:
                errors.append(error)
    return errors


def _materialize(target: Path, body: bytes, source: Path) -> None:
    """Write one target of the temporary copy, with the mode of the real file."""

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    os.chmod(target, stat.S_IMODE(source.stat().st_mode) & 0o777)


def _verify_environment(tmp: Path) -> dict[str, str]:
    """The environment of the ``verify`` command.

    It is the environment of the gate, without the variables whose name looks
    like a credential. A test run must not need a key, and must not print one
    into its log.
    """

    environment = {
        name: value for name, value in os.environ.items() if not _CREDENTIAL.search(name.upper())
    }
    environment["PWD"] = str(tmp)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _die_with_parent() -> None:
    """In the child, before exec: die when the gate dies (``PR_SET_PDEATHSIG``).

    This is the second line of defense. The first one is the signal handler of
    the gate, and it cannot run after a ``SIGKILL``. This one can.
    """

    try:
        import ctypes

        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0)
    except Exception:
        # Without prctl (not glibc) the first line of defense stays alone.
        pass


@dataclass(frozen=True)
class _VerifyOutcome:
    returncode: int | None
    start_error: str | None
    timed_out: bool
    stopped: str | None
    cleanup_error: str | None


def _run_verify(argv: Sequence[str], tmp: Path, timeout: int, reports_dir: Path) -> _VerifyOutcome:
    stdout_path = reports_dir / VERIFY_STDOUT
    stderr_path = reports_dir / VERIFY_STDERR
    try:
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        stdout_path.write_bytes(b"")
        stderr_path.write_bytes(b"")
    except OSError as exc:
        raise CheckError(EXIT_INTERNAL, [f"cannot write the verify logs: {exc}"]) from exc
    with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
        try:
            process = subprocess.Popen(
                list(argv),
                cwd=str(tmp),
                env=_verify_environment(tmp),
                stdout=out,
                stderr=err,
                start_new_session=True,
                preexec_fn=_die_with_parent,
            )
        except OSError as exc:
            return _VerifyOutcome(
                None, f"cannot start the verify command: {exc}", False, None, None
            )
        started = time.monotonic()
        timed_out = False
        stopped: str | None = None
        cleanup_error: str | None = None
        while process.poll() is None:
            if _STOP:
                stopped = _STOP[0]
                break
            if time.monotonic() - started >= timeout:
                timed_out = True
                break
            time.sleep(0.1)
        if stopped or timed_out:
            try:
                # The command has its own session, so its process group is its pid.
                stop_process_group(process.pid, grace_seconds=_STOP_GRACE_SECONDS)
            except RuntimeError as exc:
                cleanup_error = str(exc)
        process.wait()
    redact_paths([stdout_path, stderr_path])
    return _VerifyOutcome(process.returncode, None, timed_out, stopped, cleanup_error)


def _tail(path: Path, label: str) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    text = text.strip()
    return [f"verify {label}, last characters: {text[-_TAIL_CHARS:]}"] if text else []


# --------------------------------------------------------------------------
# check
# --------------------------------------------------------------------------


def check(
    run_dir: str | Path,
    project: str | Path,
    *,
    pack: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the gate. Return the plan on success. Raise :class:`CheckError` else.

    The plan is also written to ``<run_dir>/reports/apply-plan.json``.
    """

    run_dir = Path(run_dir).resolve()
    project = Path(project).resolve()
    timeout = verify_timeout(pack if pack is not None else load_pack())
    if not run_dir.is_dir():
        raise CheckError(EXIT_USAGE, [f"run directory does not exist: {run_dir}"])
    if not project.is_dir():
        raise CheckError(EXIT_USAGE, [f"project directory does not exist: {project}"])
    if not run_dir.is_relative_to(project):
        raise CheckError(EXIT_USAGE, ["the run directory is not inside the project directory"])
    # A plan of an earlier gate run must not outlive this one.
    old_plan = _remove_tree(run_dir / PLAN)
    stale = _remove_stale(run_dir)
    if old_plan or stale:
        raise CheckError(EXIT_INTERNAL, [old_plan] if old_plan else stale)

    request, targets = _load_inputs(run_dir, project)
    data = _read_patch(run_dir)
    try:
        files = parse_patch(data)
    except PatchFormatError as exc:
        raise CheckError(EXIT_FAILED, [f"{PATCH} is not a unified diff: {exc}"]) from exc
    errors = _path_errors(files, project, {target.path for target in targets})
    if errors:
        raise CheckError(EXIT_REFUSED, errors)
    secret = find_secret(files)
    if secret:
        # Plan P11: no secret in a patch. The gate refuses; it never rewrites
        # the patch, because its hash is part of the plan.
        raise CheckError(EXIT_REFUSED, [secret])
    bases = _base_bodies(targets, project)
    news = _apply_all(files, bases)
    if _STOP:
        raise CheckError(EXIT_FAILED, [f"check stopped: {_STOP[0]}"])

    try:
        tmp = Path(tempfile.mkdtemp(prefix=_TMP_PREFIX, dir=run_dir))
    except OSError as exc:
        raise CheckError(EXIT_INTERNAL, [f"cannot create the temporary copy: {exc}"]) from exc
    try:
        outcome = _run_in_copy(request, targets, news, tmp, project, timeout)
    except CheckError as exc:
        leftover = _remove_tree(tmp)
        if leftover:
            exc.errors.append(leftover)
        raise
    except BaseException:
        # Any other exit (a crash, a kill signal Python can handle) must not
        # leave the copy behind.
        _remove_tree(tmp)
        raise
    leftover = _remove_tree(tmp)
    if leftover:
        raise CheckError(EXIT_INTERNAL, [leftover])
    if _STOP:
        raise CheckError(EXIT_FAILED, [f"check stopped: {_STOP[0]}"])

    planned = sorted(
        (
            {
                "path": patch.path,
                "base_sha256": hashlib.sha256(bases[patch.path]).hexdigest(),
                "new_sha256": hashlib.sha256(news[patch.path]).hexdigest(),
                "bytes": len(news[patch.path]),
            }
            for patch in files
        ),
        key=lambda item: item["path"],
    )
    plan = {
        "schema": 1,
        "patch": PATCH,
        "patch_sha256": hashlib.sha256(data).hexdigest(),
        "verify_argv": list(request.verify),
        "verify_exit": outcome.returncode,
        "targets": planned,
        "created_at": utc_now(),
    }
    try:
        write_receipt(run_dir / PLAN, plan)
    except OSError as exc:
        raise CheckError(EXIT_INTERNAL, [f"cannot write {PLAN}: {exc}"]) from exc
    return plan


def _run_in_copy(
    request: ChangeRequest,
    targets: Sequence[Target],
    news: Mapping[str, bytes],
    tmp: Path,
    project: Path,
    timeout: int,
) -> _VerifyOutcome:
    """Fill the temporary copy, then run ``verify`` in it."""

    for target in targets:
        _materialize(tmp / target.path, news[target.path], project / target.path)
    outcome = _run_verify(request.verify, tmp, timeout, tmp.parent / "reports")
    if outcome.start_error:
        raise CheckError(EXIT_FAILED, [outcome.start_error])
    if outcome.cleanup_error:
        raise CheckError(EXIT_INTERNAL, [outcome.cleanup_error])
    if outcome.stopped:
        raise CheckError(EXIT_FAILED, [f"check stopped: {outcome.stopped}"])
    if outcome.timed_out:
        raise CheckError(EXIT_FAILED, [f"verify timed out after {timeout} seconds"])
    if outcome.returncode != 0:
        reports = tmp.parent / "reports"
        errors = _tail(reports / VERIFY_STDERR, "stderr")
        errors += _tail(reports / VERIFY_STDOUT, "stdout")
        errors.append(f"verify exited with code {outcome.returncode}")
        raise CheckError(EXIT_FAILED, errors)
    return outcome


# --------------------------------------------------------------------------
# apply, rollback, confirm (plan M4)
# --------------------------------------------------------------------------


def _check_run_dir(run_dir: Path, project: Path) -> None:
    if not run_dir.is_dir():
        raise CheckError(EXIT_USAGE, [f"run directory does not exist: {run_dir}"])
    if not project.is_dir():
        raise CheckError(EXIT_USAGE, [f"project directory does not exist: {project}"])
    if not run_dir.is_relative_to(project):
        raise CheckError(EXIT_USAGE, ["the run directory is not inside the project directory"])


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write(path: Path, body: bytes, mode: int) -> None:
    """Write ``body`` to ``path`` through a temporary file in the same directory."""

    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".apply-", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode & 0o777)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _restore_file(backup: Path, target: Path) -> None:
    mode = stat.S_IMODE(backup.stat().st_mode)
    _remove_path(target)
    _atomic_write(target, backup.read_bytes(), mode)


def _copy_backup(source: Path, backup: Path) -> None:
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, backup)


def _plan_bodies(
    plan: ApplyPlan, make_dir: Path, project: Path
) -> tuple[bytes, dict[str, bytes], dict[str, bytes]]:
    """The patch and the before/after bytes of every target, checked again.

    The apply plan is data. A hand edit (a target that the change did not
    approve, another patch, another hash) is refused here, before a backup
    directory or a project file is written.
    """

    try:
        raw = json.loads((make_dir / "request.json").read_text(encoding="utf-8"))
        approved_targets = raw["targets"]
        if not isinstance(approved_targets, list) or not all(
            isinstance(item, str) for item in approved_targets
        ):
            raise TypeError("the approved change holds no target list")
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise CheckError(EXIT_USAGE, [f"cannot read the approved change: {exc}"]) from exc
    plan_paths = [target.path for target in plan.targets]
    if not set(plan_paths).issubset(set(approved_targets)):
        raise CheckError(
            EXIT_FAILED,
            [
                "the apply plan does not hold the approved targets: "
                f"plan={sorted(plan_paths)} approved={sorted(approved_targets)}"
            ],
        )
    bases: dict[str, bytes] = {}
    for target in plan.targets:
        try:
            relative, resolved = check_path(project, target.path)
        except ChangeRequestError as exc:
            raise CheckError(EXIT_FAILED, [f"refused, target {target.path!r}: {exc}"]) from exc
        if relative != target.path:
            raise CheckError(EXIT_FAILED, [f"target {target.path!r} is not a clean path"])
        if has_symlink_component(project, target.path) or not resolved.is_file():
            raise CheckError(EXIT_FAILED, [f"target is not a real file: {target.path}"])
        try:
            info = resolved.stat()
            body = resolved.read_bytes()
        except OSError as exc:
            raise CheckError(EXIT_FAILED, [f"cannot read target {target.path}: {exc}"]) from exc
        if info.st_nlink > 1:
            raise CheckError(
                EXIT_FAILED, [f"target has {info.st_nlink} hard links: {target.path}"]
            )
        if hashlib.sha256(body).hexdigest() != target.base_sha256:
            raise CheckError(EXIT_FAILED, [f"target changed after the patch: {target.path}"])
        bases[target.path] = body
    try:
        patch_bytes = (make_dir / plan.patch).read_bytes()
    except OSError as exc:
        raise CheckError(EXIT_FAILED, [f"cannot read the patch: {exc}"]) from exc
    if hashlib.sha256(patch_bytes).hexdigest() != plan.patch_sha256:
        raise CheckError(EXIT_FAILED, ["the patch does not have the hash of the apply plan"])
    try:
        files = parse_patch(patch_bytes)
    except PatchFormatError as exc:
        raise CheckError(EXIT_FAILED, [f"the patch is not a unified diff: {exc}"]) from exc
    if {patch.path for patch in files} != set(plan_paths):
        raise CheckError(EXIT_FAILED, ["the patch does not touch exactly the plan targets"])
    news = _apply_all(files, bases)
    for target in plan.targets:
        new = news[target.path]
        if hashlib.sha256(new).hexdigest() != target.new_sha256 or len(new) != target.bytes:
            raise CheckError(
                EXIT_FAILED, [f"the patched target does not match the plan: {target.path}"]
            )
    return patch_bytes, bases, news


def _apply_verify_timeout() -> int:
    try:
        pack = load_apply_pack()
    except ApplyError:
        return DEFAULT_VERIFY_TIMEOUT
    value = pack.get("apply", {}).get("verify_timeout_seconds", DEFAULT_VERIFY_TIMEOUT)
    return value if isinstance(value, int) and value > 0 else DEFAULT_VERIFY_TIMEOUT


def _verify_block(request: Any, outcome: Any) -> dict[str, Any]:
    if outcome is None:
        return {"argv": list(request.verify), "exit": None, "stdout": None, "stderr": None}
    return {
        "argv": list(request.verify),
        "exit": outcome.returncode,
        "stdout": f"reports/{VERIFY_STDOUT}",
        "stderr": f"reports/{VERIFY_STDERR}",
    }


def _apply_receipt(
    status: str,
    context: dict[str, str],
    plan: ApplyPlan,
    targets: list[dict[str, str]],
    request: Any,
    started: str,
    verify: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema": 1,
        "status": status,
        "of_work_item": context["change_work_item"],
        "apply_work_item": context["apply_work_item"],
        "patch_sha256": plan.patch_sha256,
        "approver": context["approver"],
        "approval_hash": context["approval_hash"],
        "started_at": started,
        "ended_at": utc_now(),
        "targets": targets,
        "verify": verify,
    }


def _write_apply_receipt(path: Path, receipt: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_receipt(path, receipt)
    except OSError as exc:
        raise CheckError(EXIT_INTERNAL, [f"cannot write {path.name}: {exc}"]) from exc


def _restore_all(backup_dir: Path, targets: Sequence[Any], project: Path) -> None:
    for target in targets:
        backup = backup_dir / target.path
        if backup.is_file():
            _restore_file(backup, project / target.path)


def apply(
    run_dir: str | Path,
    project: str | Path,
    *,
    before_write: Any = None,
    verify_timeout: int | None = None,
) -> dict[str, Any]:
    """Put the checked patch into the real project files (plan M4).

    The plan and the patch come from the make campaign of the change Work Item.
    Every target is checked again, then backed up, then written through a
    temporary file and ``os.replace``. The ``verify`` command runs in the
    project. When it fails, every target is restored from the backup.
    """

    run_dir = Path(run_dir).resolve()
    project = Path(project).resolve()
    _check_run_dir(run_dir, project)
    started = utc_now()
    try:
        request = load_apply_request(run_dir)
    except ApplyError as exc:
        raise CheckError(EXIT_USAGE, [str(exc)]) from exc
    if request.mode != "apply":
        raise CheckError(EXIT_USAGE, [f"the request is a {request.mode}, not an apply"])
    try:
        context = load_apply_context(run_dir)
    except ApplyError as exc:
        raise CheckError(EXIT_USAGE, [str(exc)]) from exc
    if context["mode"] != "apply":
        raise CheckError(EXIT_USAGE, ["the context is not an apply"])
    if context["change_work_item"] != request.change_work_item:
        raise CheckError(EXIT_REFUSED, ["the context names another change Work Item"])
    try:
        make_dir = find_make_campaign(project, request.change_work_item)
        plan = load_apply_plan(make_dir)
    except ApplyError as exc:
        raise CheckError(EXIT_USAGE, [str(exc)]) from exc

    # Everything below is checked before a backup directory or a project file
    # is written (plan M4-1, M4-2, M4-3, M4-4, M4-19).
    _patch_bytes, _bases, news = _plan_bodies(plan, make_dir, project)
    if (run_dir / APPLY_RECEIPT).exists():
        raise CheckError(EXIT_FAILED, ["this run directory already holds an apply receipt"])
    backup_dir = run_dir / BACKUP_DIR
    if backup_dir.exists():
        raise CheckError(EXIT_FAILED, ["this run directory already holds a backup"])
    backup_dir.mkdir(parents=True)
    targets: list[dict[str, str]] = []
    for target in plan.targets:
        source = project / target.path
        backup = backup_dir / target.path
        _copy_backup(source, backup)
        if _sha_file(backup) != target.base_sha256:
            _remove_path(backup_dir)
            raise CheckError(
                EXIT_FAILED, [f"the backup of {target.path} does not match its base hash"]
            )
        targets.append(
            {
                "path": target.path,
                "before_sha256": target.base_sha256,
                "after_sha256": target.new_sha256,
                "backup": f"{BACKUP_DIR}/{target.path}",
            }
        )

    try:
        for index, target in enumerate(plan.targets):
            if before_write is not None:
                before_write(index, project / target.path)
            path = project / target.path
            _atomic_write(path, news[target.path], stat.S_IMODE(path.stat().st_mode))
    except OSError as exc:
        _restore_all(backup_dir, plan.targets, project)
        receipt = _apply_receipt(
            "failed", context, plan, targets, request, started, _verify_block(request, None)
        )
        _write_apply_receipt(run_dir / APPLY_RECEIPT, receipt)
        raise CheckError(EXIT_FAILED, [f"could not write the targets: {exc}"]) from exc

    timeout = verify_timeout if verify_timeout is not None else _apply_verify_timeout()
    outcome = _run_verify(request.verify, project, timeout, run_dir / "reports")
    verify = _verify_block(request, outcome)
    if outcome.start_error:
        _restore_all(backup_dir, plan.targets, project)
        receipt = _apply_receipt("failed", context, plan, targets, request, started, verify)
        _write_apply_receipt(run_dir / APPLY_RECEIPT, receipt)
        raise CheckError(EXIT_FAILED, [outcome.start_error])
    if outcome.timed_out:
        _restore_all(backup_dir, plan.targets, project)
        receipt = _apply_receipt("failed", context, plan, targets, request, started, verify)
        _write_apply_receipt(run_dir / APPLY_RECEIPT, receipt)
        raise CheckError(EXIT_FAILED, [f"verify timed out after {timeout} seconds"])
    if outcome.returncode != 0:
        _restore_all(backup_dir, plan.targets, project)
        receipt = _apply_receipt("failed", context, plan, targets, request, started, verify)
        _write_apply_receipt(run_dir / APPLY_RECEIPT, receipt)
        reports = run_dir / "reports"
        errors = _tail(reports / VERIFY_STDERR, "stderr")
        errors += _tail(reports / VERIFY_STDOUT, "stdout")
        errors.append(f"verify exited with code {outcome.returncode}")
        raise CheckError(EXIT_FAILED, errors)
    receipt = _apply_receipt("applied", context, plan, targets, request, started, verify)
    _write_apply_receipt(run_dir / APPLY_RECEIPT, receipt)
    return receipt


def rollback(
    run_dir: str | Path, project: str | Path, *, verify_timeout: int | None = None
) -> dict[str, Any]:
    """Restore every target from the backup of a completed apply."""

    run_dir = Path(run_dir).resolve()
    project = Path(project).resolve()
    _check_run_dir(run_dir, project)
    started = utc_now()
    try:
        request = load_apply_request(run_dir)
    except ApplyError as exc:
        raise CheckError(EXIT_USAGE, [str(exc)]) from exc
    if request.mode != "rollback":
        raise CheckError(EXIT_USAGE, [f"the request is a {request.mode}, not a rollback"])
    try:
        context = load_apply_context(run_dir)
    except ApplyError as exc:
        raise CheckError(EXIT_USAGE, [str(exc)]) from exc
    if context["mode"] != "rollback":
        raise CheckError(EXIT_USAGE, ["the context is not a rollback"])
    try:
        apply_dir = find_apply_campaign(project, request.change_work_item)
    except ApplyError as exc:
        raise CheckError(EXIT_FAILED, [str(exc)]) from exc
    try:
        receipt = json.loads((apply_dir / APPLY_RECEIPT).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CheckError(EXIT_FAILED, [f"cannot read the apply receipt: {exc}"]) from exc
    if receipt.get("status") != "applied":
        raise CheckError(
            EXIT_FAILED,
            [f"the apply is {receipt.get('status')!r}, not applied; nothing to roll back"],
        )
    for item in receipt.get("targets", []):
        target = project / item["path"]
        backup = apply_dir / item["backup"]
        try:
            if _sha_file(target) != item["after_sha256"]:
                raise CheckError(EXIT_FAILED, [f"target changed after the apply: {item['path']}"])
            if _sha_file(backup) != item["before_sha256"]:
                raise CheckError(
                    EXIT_FAILED,
                    [f"the backup of {item['path']} does not match the base hash"],
                )
        except OSError as exc:
            raise CheckError(EXIT_FAILED, [f"cannot read {item['path']}: {exc}"]) from exc

    restored: list[dict[str, str]] = []
    for item in receipt.get("targets", []):
        backup = apply_dir / item["backup"]
        _restore_file(backup, project / item["path"])
        restored.append(
            {
                "path": item["path"],
                "before_sha256": item["after_sha256"],
                "after_sha256": item["before_sha256"],
                "backup": item["backup"],
            }
        )

    # The verify of the change checks the applied state. After a rollback it
    # would fail by design, so the rollback does not run it. The proof is the
    # restored hash of every target, checked again by ``confirm-rollback``.
    rollback_receipt = {
        "schema": 1,
        "status": "rolled_back",
        "of_work_item": receipt.get("of_work_item"),
        "apply_work_item": receipt.get("apply_work_item"),
        "patch_sha256": receipt.get("patch_sha256"),
        "approver": context["approver"],
        "approval_hash": context["approval_hash"],
        "started_at": started,
        "ended_at": utc_now(),
        "restored": restored,
        "verify": _verify_block(request, None),
    }
    _write_apply_receipt(run_dir / ROLLBACK_RECEIPT, rollback_receipt)
    return rollback_receipt


def confirm(run_dir: str | Path, project: str | Path) -> dict[str, Any]:
    """The gate of the apply stage: exit 0 only when every target is applied."""

    run_dir = Path(run_dir).resolve()
    project = Path(project).resolve()
    _check_run_dir(run_dir, project)
    path = run_dir / APPLY_RECEIPT
    if not path.is_file():
        raise CheckError(EXIT_FAILED, ["the apply receipt is missing"])
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CheckError(EXIT_FAILED, [f"cannot read the apply receipt: {exc}"]) from exc
    if receipt.get("status") != "applied":
        raise CheckError(
            EXIT_FAILED, [f"the apply is {receipt.get('status')!r}, not applied"]
        )
    for item in receipt.get("targets", []):
        target = project / item["path"]
        if not target.is_file() or _sha_file(target) != item["after_sha256"]:
            raise CheckError(
                EXIT_FAILED, [f"target does not have its after hash: {item['path']}"]
            )
    return receipt


def confirm_rollback(run_dir: str | Path, project: str | Path) -> dict[str, Any]:
    """The gate of the rollback stage: exit 0 only when every target is back."""

    run_dir = Path(run_dir).resolve()
    project = Path(project).resolve()
    _check_run_dir(run_dir, project)
    path = run_dir / ROLLBACK_RECEIPT
    if not path.is_file():
        raise CheckError(EXIT_FAILED, ["the rollback receipt is missing"])
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CheckError(EXIT_FAILED, [f"cannot read the rollback receipt: {exc}"]) from exc
    if receipt.get("status") != "rolled_back":
        raise CheckError(
            EXIT_FAILED, [f"the rollback is {receipt.get('status')!r}, not rolled_back"]
        )
    for item in receipt.get("restored", []):
        target = project / item["path"]
        if not target.is_file() or _sha_file(target) != item["after_sha256"]:
            raise CheckError(
                EXIT_FAILED, [f"target does not have its base hash: {item['path']}"]
            )
    return receipt


def _on_signal(signum: int, _frame: Any) -> None:
    if not _STOP:
        _STOP.append(signal.Signals(signum).name)


def _print_errors(errors: Sequence[str]) -> None:
    for error in errors:
        print(f"change_tools: {redact_secrets(str(error))}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1 or arguments[0] not in COMMANDS:
        print(
            f"usage: python -m router_runner.change_tools {'|'.join(COMMANDS)}",
            file=sys.stderr,
        )
        return EXIT_USAGE
    command = arguments[0]
    for received in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(received, _on_signal)
    run_dir = os.environ.get("MAGNOLIA_RUN_DIR")
    project = os.environ.get("MAGNOLIA_PROJECT_DIR")
    try:
        if not run_dir or not project:
            raise CheckError(
                EXIT_USAGE,
                ["MAGNOLIA_RUN_DIR and MAGNOLIA_PROJECT_DIR must be set; the supervisor sets them"],
            )
        if command == CHECK_COMMAND:
            plan = check(run_dir, project)
            payload = {
                "ok": True,
                "patch_sha256": plan["patch_sha256"],
                "targets": [item["path"] for item in plan["targets"]],
                "verify_exit": plan["verify_exit"],
            }
        elif command == APPLY_COMMAND:
            receipt = apply(run_dir, project)
            payload = {
                "ok": True,
                "command": APPLY_COMMAND,
                "status": receipt["status"],
                "of_work_item": receipt["of_work_item"],
                "apply_work_item": receipt["apply_work_item"],
                "targets": [item["path"] for item in receipt["targets"]],
            }
        elif command == ROLLBACK_COMMAND:
            receipt = rollback(run_dir, project)
            payload = {
                "ok": True,
                "command": ROLLBACK_COMMAND,
                "status": receipt["status"],
                "of_work_item": receipt["of_work_item"],
                "apply_work_item": receipt["apply_work_item"],
                "restored": [item["path"] for item in receipt["restored"]],
            }
        elif command == CONFIRM_COMMAND:
            receipt = confirm(run_dir, project)
            payload = {
                "ok": True,
                "command": CONFIRM_COMMAND,
                "status": receipt["status"],
                "targets": [item["path"] for item in receipt["targets"]],
            }
        else:
            receipt = confirm_rollback(run_dir, project)
            payload = {
                "ok": True,
                "command": CONFIRM_ROLLBACK_COMMAND,
                "status": receipt["status"],
                "restored": [item["path"] for item in receipt["restored"]],
            }
    except CheckError as exc:
        _print_errors(exc.errors)
        return exc.code
    except Exception as exc:  # a failure of the tool itself is exit 4
        _print_errors([f"internal error: {exc!r}"])
        return EXIT_INTERNAL
    print(json.dumps(payload))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
