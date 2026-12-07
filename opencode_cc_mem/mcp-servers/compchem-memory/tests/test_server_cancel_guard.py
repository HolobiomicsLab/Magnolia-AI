"""Regression tests for the mcp 1.x cancelled-request respond() guard."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest


def test_patch_mcp_cancelled_respond_suppresses_assertion_after_cancel():
    from compchem_memory.server import _patch_mcp_cancelled_respond

    try:
        from mcp.shared.session import RequestResponder
    except ImportError:
        pytest.skip("mcp.shared.session not present (mcp >= 2.x)")

    assert _patch_mcp_cancelled_respond() is True
    # Idempotent on repeated calls.
    assert _patch_mcp_cancelled_respond() is True

    session = AsyncMock()
    session._send_response = AsyncMock()
    on_complete = lambda _r: None

    async def _run():
        responder = RequestResponder(
            request_id=5,
            request_meta=None,
            request="dummy",
            session=session,
            on_complete=on_complete,
        )
        with responder:
            await responder.cancel()
            assert responder.cancelled is True
            assert responder._completed is True
            # Without the guard, mcp 1.26.0 raises AssertionError here and
            # kills the server's anyio TaskGroup.
            await responder.respond({"ok": True})

        # Only the cancellation response should have been sent.
        assert session._send_response.await_count == 1

    asyncio.run(_run())


def test_patch_mcp_cancelled_respond_still_rejects_duplicate_uncancelled():
    from compchem_memory.server import _patch_mcp_cancelled_respond

    try:
        from mcp.shared.session import RequestResponder
    except ImportError:
        pytest.skip("mcp.shared.session not present (mcp >= 2.x)")

    assert _patch_mcp_cancelled_respond() is True

    session = AsyncMock()
    session._send_response = AsyncMock()

    async def _run():
        responder = RequestResponder(
            request_id=6,
            request_meta=None,
            request="dummy",
            session=session,
            on_complete=lambda _r: None,
        )
        with responder:
            await responder.respond({"first": True})
            with pytest.raises(AssertionError, match="Request already responded to"):
                await responder.respond({"second": True})

    asyncio.run(_run())
