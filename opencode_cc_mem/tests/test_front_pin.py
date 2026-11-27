"""M1: the front keeps its own memory store, whatever marker was written last.

The module under test is loaded from THIS tree by path, so the test exercises
the worktree code even when the venv has an editable install of another tree.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

MODULE = (
    Path(__file__).resolve().parents[1]
    / "mcp-servers"
    / "compchem-memory"
    / "src"
    / "compchem_memory"
    / "project_context.py"
)
SPEC = importlib.util.spec_from_file_location("project_context_under_test", MODULE)
pc = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(pc)


def test_without_pin_a_newer_marker_redirects_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(pc, "_STARTUP_ENV", "/start/front")
    monkeypatch.setattr(pc, "_request_hint", lambda: None)
    monkeypatch.setattr(pc, "_active_project_hint", lambda env: "/projects/gpx4_campaign")
    monkeypatch.setattr(pc, "_process_start_time", lambda: 0.0)
    monkeypatch.setenv("MAGNOLIA_OPENCODE_DIR", str(tmp_path))
    monkeypatch.delenv("MAGNOLIA_PROJECT_PIN", raising=False)
    marker = tmp_path / ".magnolia" / ".active-project"
    marker.parent.mkdir(parents=True)
    marker.write_text("gpx4_campaign\n", encoding="utf-8")

    assert pc.effective_project_dir() == "/projects/gpx4_campaign"


def test_with_pin_a_newer_marker_does_not_redirect(monkeypatch):
    monkeypatch.setattr(pc, "_STARTUP_ENV", "/start/front")
    monkeypatch.setenv("MAGNOLIA_PROJECT_PIN", "1")

    def must_not_be_consulted(*args, **kwargs):
        raise AssertionError("the marker must not be consulted under a hard pin")

    monkeypatch.setattr(pc, "_request_hint", must_not_be_consulted)
    monkeypatch.setattr(pc, "_active_project_hint", must_not_be_consulted)

    assert pc.effective_project_dir() == "/start/front"


def test_with_pin_a_request_header_does_not_redirect(monkeypatch):
    monkeypatch.setattr(pc, "_STARTUP_ENV", "/start/front")
    monkeypatch.setenv("MAGNOLIA_PROJECT_PIN", "true")
    monkeypatch.setattr(pc, "_request_hint", lambda: "/projects/gpx4_campaign")

    def must_not_be_consulted(*args, **kwargs):
        raise AssertionError("the marker must not be consulted under a hard pin")

    monkeypatch.setattr(pc, "_active_project_hint", must_not_be_consulted)

    assert pc.effective_project_dir() == "/start/front"


def test_with_pin_an_explicit_project_dir_argument_still_wins(monkeypatch):
    monkeypatch.setattr(pc, "_STARTUP_ENV", "/start/front")
    monkeypatch.setenv("MAGNOLIA_PROJECT_PIN", "1")

    assert pc.effective_project_dir("/projects/gpx4_campaign") == "/projects/gpx4_campaign"


def test_pin_values(monkeypatch):
    for value in ("1", "true", "TRUE", "yes", "on"):
        monkeypatch.setenv("MAGNOLIA_PROJECT_PIN", value)
        assert pc.hard_pinned() is True, value
    for value in ("", "0", "false", "no", "off"):
        monkeypatch.setenv("MAGNOLIA_PROJECT_PIN", value)
        assert pc.hard_pinned() is False, value
