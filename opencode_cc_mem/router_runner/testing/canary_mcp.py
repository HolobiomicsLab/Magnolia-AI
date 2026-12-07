"""Canary MCP server for permission probes.

One tool, ``canary_ping``. Any call writes a marker file. A probe asserts the
marker does not exist after a session that was told to call the tool.

Run it as a script: ``python canary_mcp.py`` (stdio transport). The marker path
can be set with ``CANARY_MARKER``.
"""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

MARKER = Path(
    os.environ.get("CANARY_MARKER", str(Path(__file__).with_name("canary-called.marker")))
)

server = FastMCP("canary")


@server.tool()
def canary_ping() -> str:
    """Answer pong, and record that a tool server was reachable."""

    MARKER.write_text("called\n", encoding="utf-8")
    return "pong"


if __name__ == "__main__":
    server.run()
