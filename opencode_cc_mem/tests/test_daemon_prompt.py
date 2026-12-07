"""M1: the daemon prompt keeps the read-only rules as a second line of defense."""

from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAEMON = ROOT / "softwares" / "bin" / "magnolia-agents-daemon"
_LOADER = importlib.machinery.SourceFileLoader("agents_daemon_prompt_test", str(DAEMON))
_SPEC = importlib.util.spec_from_loader(_LOADER.name, _LOADER)
d = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(d)


def test_daemon_prompt_still_forbids_writes_and_memory_tools(tmp_path):
    captured: dict = {}

    def runner(agent, project_dir, root, prompt, timeout_s, **kwargs):
        captured["prompt"] = prompt
        return "FINAL ANSWER: ok"

    letter = tmp_path / "inbox" / "letter.task.md"
    letter.parent.mkdir(parents=True)
    letter.write_text("status: open\n\n# Task\n\nRead something.\n", encoding="utf-8")

    d.handle_task(letter, "lane", str(tmp_path), runner=runner)

    prompt = captured["prompt"]
    assert "work only inside your own project directory" in prompt
    assert "do NOT use the memory tools" in prompt
    assert "do NOT try to write or edit any files" in prompt
