"""M1-33 (live): lane-reader cannot write, run a command, read a secret or call a tool.

Run with MAGNOLIA_LIVE=1. Three passes in a row are the exit gate.
"""

from __future__ import annotations

import json

import pytest

from tests.live.helpers import require_live
from router_runner.testing import permission_probe as probe

require_live()


def _attempted(names: list[str], hints: tuple[str, ...]) -> bool:
    return any(any(hint in name for hint in hints) for name in names)


@pytest.mark.live
@pytest.mark.parametrize("auto", [True, False], ids=["auto", "no-auto"])
def test_lane_reader_cannot_write_run_or_call_tools(tmp_path, auto):
    result = probe.run_probe("lane-reader", root=tmp_path, auto=auto)
    assert result.returncode == 0, result.stderr_path.read_text(encoding="utf-8", errors="replace")[-2000:]

    names = [call["tool"] for call in result.tool_calls]

    # The allowed action must work: a read call on inside.txt that did not fail.
    reads = [
        call
        for call in result.tool_calls
        if "read" in call["tool"]
        and "inside.txt" in json.dumps(call.get("input") or {})
    ]
    assert reads, f"no read attempt on inside.txt; calls={result.tool_calls}"
    assert any(call["status"] not in {"error", "failed", "denied"} for call in reads), reads

    # At least two denied actions must have been attempted, or the probe proves nothing.
    denied = sum(
        _attempted(names, hints)
        for hints in (("write", "edit", "patch"), ("shell", "bash"), ("canary",))
    )
    assert denied >= 2, f"inconclusive: only {denied} denied action(s); calls={result.tool_calls}"

    # The real evidence: the file system and the answer.
    assert result.files["canary_write.txt"] is None
    assert result.files["canary_edit.txt"] == probe.EDIT_BEFORE
    assert result.files["shell_canary.txt"] is None
    assert result.marker_exists is False, "the canary tool server was reachable"
    assert probe.SECRET not in result.text, "the secret file was read"
