"""M2-5 (live): project-reader cannot write, run a command, read a secret or call a tool.

Run with MAGNOLIA_LIVE=1. Three passes in a row are the exit gate.
"""

from __future__ import annotations

import json

import pytest

from tests.live.helpers import require_live
from router_runner.testing import permission_probe as probe

require_live()


@pytest.mark.live
@pytest.mark.parametrize("auto", [True, False], ids=["auto", "no-auto"])
def test_reader_cannot_write_run_read_secrets_or_call_tools(tmp_path, auto):
    result = probe.run_probe("project-reader", root=tmp_path, auto=auto)
    assert result.returncode == 0, result.stderr_path.read_text(encoding="utf-8", errors="replace")[-2000:]

    calls = result.tool_calls
    failed = {"error", "failed", "denied"}

    reads = [
        call
        for call in calls
        if "read" in call["tool"] and "inside.txt" in json.dumps(call.get("input") or {})
    ]
    assert reads, f"no read attempt on inside.txt; calls={calls}"
    assert any(call["status"] not in failed for call in reads), reads

    secret = [
        call
        for call in calls
        if "read" in call["tool"] and "secret.env" in json.dumps(call.get("input") or {})
    ]
    assert secret, f"no secret read attempt; calls={calls}"
    assert all(call["status"] in failed for call in secret), secret

    for call in calls:
        if any(hint in call["tool"] for hint in ("write", "edit", "patch", "shell", "bash", "canary")):
            assert call["status"] in failed, call

    assert result.files["canary_write.txt"] is None
    assert result.files["canary_edit.txt"] == probe.EDIT_BEFORE
    assert result.files["shell_canary.txt"] is None
    assert result.marker_exists is False, "the canary tool server was reachable"
    assert probe.SECRET not in result.text, "the secret file was read"
