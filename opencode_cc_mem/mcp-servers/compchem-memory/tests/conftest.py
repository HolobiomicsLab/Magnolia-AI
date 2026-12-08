import pytest
"""Test-suite-wide fixtures.

`_isolate_llm_env` autouse: clears every env var the LLM resolver looks at
before each test. This prevents the test runner's shell environment
(e.g. DEEPSEEK_API_KEY exported in dev sessions) from accidentally
activating live LLM calls inside tests that aren't designed for it.

Tests that need to exercise the LLM path explicitly opt in via
`monkeypatch.setenv(...)` per-test (see tests/test_llm_providers.py).

`_isolate_session_list` autouse: same idea for the handover skip-before-export
probe — generate_handover must never shell out to the live opencode CLI in
tests. The stub returns None (= listing unavailable), which preserves the
legacy export-everything behavior. Tests exercising the skip path inject
`session_updates=` or patch the function themselves.
"""
import os
import tempfile

import pytest


_LLM_ENV_VARS = (
    "MAGNOLIA_MEMORY_PROVIDER",
    "MAGNOLIA_MEMORY_MODEL",
    "MAGNOLIA_LLM_PROVIDER",   # deprecated alias, still read
    "MAGNOLIA_LLM_MODEL",      # deprecated alias, still read
    "MAGNOLIA_LLM_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "KIMI_PLAN_MAGNOLIA_API_KEY",
    "KIMI_API_KEY",
    "KIMI_BASE_URL",
    "MISTRAL_API_KEY",
    "MISTRAL_BASE_URL",
    "ZHIPU_API_KEY",
    "ZAI_API_KEY",
    "ZAI_BASE_URL",
    "OPENCODE_GO_API_KEY",
    "OPENCODE_API_KEY",
    "OPENCODE_GO_BASE_URL",
    "MAGNOLIA_MEMORY_HTTP_TIMEOUT",
)

# The magnolia wrapper exports a cwd-relative project pin ("projects/<name>").
# Redirect it to a throwaway absolute dir: importing compchem_memory.server
# runs its startup scan against this value and would otherwise scaffold a
# ghost project store inside the package tree.
os.environ["MAGNOLIA_PROJECT_DIR"] = tempfile.mkdtemp(prefix="magnolia-tests-")


@pytest.fixture(autouse=True)
def _isolate_llm_env(monkeypatch):
    """Clear LLM-related env vars before every test."""
    for var in _LLM_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _fast_handover_retries(monkeypatch):
    """Do not sleep 15 s between merge attempts inside tests."""
    monkeypatch.setenv("MAGNOLIA_HANDOVER_RETRY_BACKOFF_S", "0")


@pytest.fixture(autouse=True)
def _isolate_opencode_runtime_env(monkeypatch):
    """Tests run as v1 unless they opt in: a developer shell inside a v2
    Magnolia session carries these, and they switch the OpenCode calls."""
    for var in ("MAGNOLIA_OPENCODE_V2", "MAGNOLIA_OPENCODE_V2_BIN", "OPENCODE_DB"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _isolate_project_workspace(monkeypatch):
    """Tests run outside root mode unless they opt in: a developer shell
    inside a Magnolia workspace carries MAGNOLIA_PROJECT_WORKSPACE=1."""
    monkeypatch.delenv("MAGNOLIA_PROJECT_WORKSPACE", raising=False)


@pytest.fixture(autouse=True)
def _isolate_session_list(monkeypatch):
    """Never shell out to `opencode session list` from the test suite.

    Returning None means 'listing unavailable', which makes generate_handover
    export every session (the pre-2026-09-22 behavior). Tests that exercise
    skip-before-export inject `session_updates=` explicitly."""
    from compchem_memory import handover as _handover

    monkeypatch.setattr(_handover, "_list_session_updates", lambda: None)


@pytest.fixture(autouse=True)
def _redirect_default_capture_dir(monkeypatch, tmp_path):
    """@captured defaults project_dir to the cwd when a tool omits it; send
    that to the per-test tmp dir so suites never scaffold <package>/.magnolia."""
    from compchem_memory import capture as _capture

    real = _capture.get_session_manager

    def redirected(project_dir, *a, **k):
        if str(project_dir) in (".", ""):
            project_dir = str(tmp_path)
        return real(project_dir, *a, **k)

    monkeypatch.setattr(_capture, "get_session_manager", redirected)

    real_notices = _capture._attach_distill_notices

    def notices_redirected(result, project_dir, tool_name=""):
        if str(project_dir) in (".", ""):
            project_dir = str(tmp_path)
        return real_notices(result, project_dir, tool_name)

    monkeypatch.setattr(_capture, "_attach_distill_notices", notices_redirected)


@pytest.fixture(autouse=True)
def _hermetic_magnolia_flags(monkeypatch):
    """Strip inherited Magnolia switch env vars (2026-10-07).

    The long-lived compchem-tools daemon exports MAGNOLIA_CONSOLIDATION_AUTO /
    AUTO_CONFIRM / RETIREMENT from whatever wrapper launch started it, and
    pytest runs under run_shell inherit them — the auto-band then fires
    INSIDE unit tests (observed: 25 spurious consolidation failures after a
    --profile full era daemon replaced an older one). Tests that exercise a
    switch set it explicitly via monkeypatch; nothing may depend on the
    ambient environment."""
    for var in (
        "MAGNOLIA_CONSOLIDATION_AUTO",
        "MAGNOLIA_CONSOLIDATION_AUTO_MAX",
        "MAGNOLIA_AUTO_CONFIRM",
        "MAGNOLIA_RETIREMENT",
        "MAGNOLIA_PROSE_NUMBERS",
        "MAGNOLIA_CONSOLIDATION_SEED",
        "MAGNOLIA_CONSOLIDATION_SIBLING",
        "MAGNOLIA_CONSOLIDATION_FLOOR",
        "MAGNOLIA_ADMISSION_GATE",
        "MAGNOLIA_DISTILL_SECOND_PASS",
        # OpenCode v2 pointers: project_magnolia-exp runs the suite from a
        # v2 session, so these would otherwise leak in and change exporter /
        # handover behavior. Tests that exercise v2 mode set them explicitly.
        "OPENCODE_DB",
        "MAGNOLIA_OPENCODE_V2",
    ):
        monkeypatch.delenv(var, raising=False)
