"""Helpers for live tests.

A live test needs ``MAGNOLIA_LIVE=1``. Without it the whole module is skipped
with a reason that names the variable, and the exit gate of every milestone
runs with the variable set (plan section 2).
"""

from __future__ import annotations

import os

import pytest

LIVE_ENV = "MAGNOLIA_LIVE"


def require_live() -> None:
    """Skip the calling module unless the human asked for live tests."""

    if os.environ.get(LIVE_ENV) != "1":
        pytest.skip(f"live test; set {LIVE_ENV}=1 to run", allow_module_level=True)
