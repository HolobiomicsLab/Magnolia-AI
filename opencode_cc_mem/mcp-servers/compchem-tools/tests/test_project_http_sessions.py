"""Mcp-Session-Id <-> project binding against the real streamable HTTP app."""

from __future__ import annotations

import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastmcp import FastMCP
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from compchem_tools import project_context as pc
from compchem_tools.server import _ProjectBinding


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _text(result) -> str:
    return "".join(c.text for c in result.content if hasattr(c, "text"))


def _make_app():
    tm = FastMCP("session-binding-test")

    @tm.tool()
    def who() -> str:
        bound = pc.bound_project()
        return str(bound) if bound is not None else "unbound"

    return _ProjectBinding(tm.http_app(transport="streamable-http"))


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = tmp_path / "tree"
    projects = root / "opencode_cc_mem" / "projects"
    (projects / "alpha" / ".magnolia").mkdir(parents=True)
    (projects / "beta" / ".magnolia").mkdir(parents=True)
    monkeypatch.setenv("MAGNOLIA_ROOT", str(root))
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    monkeypatch.setenv("MAGNOLIA_PROJECT_DIR", str(projects / "alpha"))
    return root, projects


@pytest.fixture
def server(tree):
    app = _make_app()
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port,
                            log_level="error", lifespan="on")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started, "uvicorn did not start"
    yield app, port
    srv.should_exit = True
    thread.join(timeout=5)


def test_two_sessions_isolate_their_projects(server):
    _app, port = server
    alpha = str((pc.projects_root() / "alpha").resolve())
    beta = str((pc.projects_root() / "beta").resolve())

    async def run():
        async with (
            streamablehttp_client(f"http://127.0.0.1:{port}/mcp",
                                  headers={"X-Magnolia-Project-Dir": alpha}) as (ra, wa, _),
            streamablehttp_client(f"http://127.0.0.1:{port}/mcp",
                                  headers={"X-Magnolia-Project-Dir": beta}) as (rb, wb, _),
        ):
            async with ClientSession(ra, wa) as sa, ClientSession(rb, wb) as sb:
                await sa.initialize()
                await sb.initialize()
                for _ in range(3):
                    res_a = await sa.call_tool("who", {})
                    res_b = await sb.call_tool("who", {})
                    assert _text(res_a) == alpha
                    assert _text(res_b) == beta

    asyncio.run(run())


def test_session_id_cannot_switch_projects(server):
    app, port = server
    alpha = str((pc.projects_root() / "alpha").resolve())
    beta = str((pc.projects_root() / "beta").resolve())

    async def run():
        async with streamablehttp_client(
            f"http://127.0.0.1:{port}/mcp",
            headers={"X-Magnolia-Project-Dir": alpha},
        ) as (r, w, get_sid):
            async with ClientSession(r, w) as session:
                await session.initialize()
                sid = get_sid()
                assert sid
                body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "who", "arguments": {}}}
                base_headers = {"Content-Type": "application/json",
                                "Accept": "application/json, text/event-stream",
                                "Mcp-Session-Id": sid}
                async with httpx.AsyncClient() as client:
                    via_header = await client.post(
                        f"http://127.0.0.1:{port}/mcp", json=body,
                        headers={**base_headers,
                                 "X-Magnolia-Project-Dir": beta},
                    )
                    via_route = await client.post(
                        f"http://127.0.0.1:{port}/p/beta/mcp", json=body,
                        headers=base_headers,
                    )
                assert via_header.status_code in (400, 403), via_header.text
                assert via_route.status_code in (400, 403), via_route.text
                still = await session.call_tool("who", {})
                assert _text(still) == alpha
        return sid

    sid = asyncio.run(run())
    assert sid not in app._session_projects
