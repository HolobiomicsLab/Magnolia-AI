"""HTTP request binding tests for the shared compchem-tools daemon."""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from compchem_tools import project_context as pc
from compchem_tools.server import _ProjectBinding


def _make_app():
    async def echo(request):
        bound = pc.bound_project()
        return JSONResponse({"path": request.url.path,
                             "bound": str(bound) if bound is not None else None})

    async def mcp(request):
        return await echo(request)

    return _ProjectBinding(Starlette(routes=[
        Route("/mcp", echo, methods=["GET", "POST"]),
    ]))


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = tmp_path / "tree"
    projects = root / "opencode_cc_mem" / "projects"
    (projects / "alpha" / ".magnolia").mkdir(parents=True)
    (projects / "beta").mkdir(parents=True)
    monkeypatch.setenv("MAGNOLIA_ROOT", str(root))
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    monkeypatch.setenv("MAGNOLIA_PROJECT_DIR", str(projects / "alpha"))
    return root, projects


def test_header_binds_the_request_project(tree):
    _root, projects = tree
    alpha = str((projects / "alpha").resolve())
    with TestClient(_make_app()) as client:
        response = client.post("/mcp", headers={"X-Magnolia-Project-Dir": str(projects / "alpha")})
    assert response.status_code == 200
    assert response.json() == {"path": "/mcp", "bound": alpha}
    assert pc.bound_project() is None


def test_route_binds_and_rewrites_to_mcp(tree):
    _root, projects = tree
    beta = str((projects / "beta").resolve())
    with TestClient(_make_app()) as client:
        response = client.post("/p/beta/mcp")
    assert response.status_code == 200
    assert response.json() == {"path": "/mcp", "bound": beta}


def test_shared_mode_without_header_or_route_is_refused(tree):
    with TestClient(_make_app()) as client:
        response = client.post("/mcp")
    assert response.status_code == 400
    assert "X-Magnolia-Project-Dir" in response.json()["error"]


@pytest.mark.parametrize("headers", [
    {"X-Magnolia-Project-Dir": "projects/alpha"},
    {"X-Magnolia-Project-Dir": "/tmp/not-a-project"},
    [("X-Magnolia-Project-Dir", "a"), ("X-Magnolia-Project-Dir", "b")],
])
def test_bad_or_conflicting_headers_are_refused(tree, headers):
    with TestClient(_make_app()) as client:
        response = client.post("/mcp", headers=headers)
    assert response.status_code == 400


def test_header_and_route_naming_different_projects_are_refused(tree):
    _root, projects = tree
    with TestClient(_make_app()) as client:
        response = client.post(
            "/p/beta/mcp",
            headers={"X-Magnolia-Project-Dir": str(projects / "alpha")},
        )
    assert response.status_code == 400


def test_legacy_mode_binds_the_pinned_project_and_refuses_another(tree, monkeypatch):
    _root, projects = tree
    monkeypatch.delenv("MAGNOLIA_TOOLS_SHARED", raising=False)
    alpha = str((projects / "alpha").resolve())
    with TestClient(_make_app()) as client:
        ok = client.post("/p/alpha/mcp")
        other = client.post("/p/beta/mcp")
    assert ok.status_code == 200
    assert ok.json()["bound"] == alpha
    assert other.status_code == 400


def test_health_routes(tree):
    _root, projects = tree
    with TestClient(_make_app()) as client:
        good = client.get("/p/alpha/health")
        no_store = client.get("/p/beta/health")
        unknown = client.get("/p/nope/health")
        header = client.get("/health",
                           headers={"X-Magnolia-Project-Dir": str(projects / "alpha")})
        no_header = client.get("/health")
        conflict = client.get(
            "/p/alpha/health",
            headers={"X-Magnolia-Project-Dir": str(projects / "beta")},
        )
    assert good.status_code == 200
    assert good.json()["ok"] is True and good.json()["project"] == "alpha"
    assert no_store.status_code == 404
    assert unknown.status_code == 404
    assert header.status_code == 200
    assert no_header.status_code == 400
    assert conflict.status_code == 400


def test_blank_header_is_refused_even_with_route(tree):
    with TestClient(_make_app()) as client:
        response = client.post("/p/alpha/mcp", headers={"X-Magnolia-Project-Dir": "  "})
    assert response.status_code == 400


def test_legacy_health_uses_the_pin(tree, monkeypatch):
    _root, projects = tree
    monkeypatch.delenv("MAGNOLIA_TOOLS_SHARED", raising=False)
    alpha = str(projects / "alpha")
    beta = str(projects / "beta")
    with TestClient(_make_app()) as client:
        own = client.get("/p/alpha/health")
        other = client.get("/p/beta/health")
        header_ok = client.get("/health", headers={"X-Magnolia-Project-Dir": alpha})
        header_other = client.get("/health", headers={"X-Magnolia-Project-Dir": beta})
    assert own.status_code == 200
    assert other.status_code == 400
    assert header_ok.status_code == 200
    assert header_other.status_code == 400
