"""Tests for per-request project binding (shared compchem-tools daemon)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from compchem_tools import project_context as pc


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = tmp_path / "tree"
    projects = root / "opencode_cc_mem" / "projects"
    (projects / "alpha" / ".magnolia").mkdir(parents=True)
    (projects / "beta").mkdir(parents=True)  # no .magnolia store
    monkeypatch.setenv("MAGNOLIA_ROOT", str(root))
    monkeypatch.delenv("MAGNOLIA_PROJECTS_ROOT", raising=False)
    monkeypatch.delenv("MAGNOLIA_TOOLS_SHARED", raising=False)
    monkeypatch.setenv("MAGNOLIA_PROJECT_DIR", str(projects / "alpha"))
    return root, projects


def _real(path: Path) -> Path:
    return path.resolve()


def test_projects_root_uses_magnolia_root(tree):
    root, projects = tree
    assert pc.projects_root() == root / "opencode_cc_mem" / "projects"


def test_find_project_resolves_a_symlinked_entry(tmp_path, monkeypatch):
    root = tmp_path / "tree"
    projects = root / "opencode_cc_mem" / "projects"
    external = tmp_path / "data" / "gamma"
    (external / ".magnolia").mkdir(parents=True)
    projects.mkdir(parents=True)
    (projects / "gamma").symlink_to(external)
    monkeypatch.setenv("MAGNOLIA_ROOT", str(root))
    monkeypatch.delenv("MAGNOLIA_TOOLS_SHARED", raising=False)
    assert pc.find_project("gamma") == _real(external)


@pytest.mark.parametrize("name", ["../alpha", "a/b", "", ".", "alpha ", "alpha\n"])
def test_find_project_rejects_bad_names_and_unknown(tree, name):
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.find_project(name)
    assert exc.value.status_code == 404


def test_resolve_project_path_accepts_entry_and_real_target(tmp_path, monkeypatch):
    root = tmp_path / "tree"
    projects = root / "opencode_cc_mem" / "projects"
    external = tmp_path / "data" / "gamma"
    (external / ".magnolia").mkdir(parents=True)
    projects.mkdir(parents=True)
    (projects / "gamma").symlink_to(external)
    monkeypatch.setenv("MAGNOLIA_ROOT", str(root))
    assert pc.resolve_project_path(str(projects / "gamma")) == _real(external)
    assert pc.resolve_project_path(str(external)) == _real(external)


@pytest.mark.parametrize("raw", ["", "relative/alpha", "/definitely/not/here", "{foreign}", "{file}"])
def test_resolve_project_path_rejects_bad_or_foreign_paths(tree, tmp_path, raw):
    root, projects = tree
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    a_file = tmp_path / "file.txt"
    a_file.write_text("x")
    value = raw.format(foreign=foreign, file=a_file)
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.resolve_project_path(value)
    assert exc.value.status_code == 400


def test_resolve_request_binding_header_and_route(tree, monkeypatch):
    _root, projects = tree
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    alpha = _real(projects / "alpha")
    beta = _real(projects / "beta")
    assert pc.resolve_request_binding(str(projects / "alpha"), None) == alpha
    assert pc.resolve_request_binding(None, "alpha") == alpha
    assert pc.resolve_request_binding(str(projects / "beta"), "beta") == beta
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.resolve_request_binding(str(projects / "alpha"), "beta")
    assert exc.value.status_code == 400


def test_resolve_request_binding_shared_mode_requires_a_project(tree, monkeypatch):
    _root, projects = tree
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.resolve_request_binding(None, None)
    assert exc.value.status_code == 400
    assert pc.resolve_request_binding(str(projects / "alpha"), None) == _real(projects / "alpha")
    assert pc.resolve_request_binding(None, "beta") == _real(projects / "beta")


def test_resolve_request_binding_legacy_pin(tree):
    _root, projects = tree
    env_project = _real(projects / "alpha")
    assert pc.resolve_request_binding(None, None) == env_project
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.resolve_request_binding(str(projects / "beta"), None)
    assert exc.value.status_code == 400


def test_resolve_project_dir_confines_to_the_bound_project(tree):
    _root, projects = tree
    alpha = _real(projects / "alpha")
    beta = _real(projects / "beta")
    assert pc.resolve_project_dir(None) is None
    token = pc.bind(alpha)
    try:
        assert pc.resolve_project_dir(None) == alpha
        assert pc.resolve_project_dir("") == alpha
        assert pc.resolve_project_dir(str(alpha)) == alpha
        assert pc.resolve_project_dir(str(projects / "alpha")) == alpha
        with pytest.raises(pc.ProjectBindingError) as exc:
            pc.resolve_project_dir(str(beta))
        assert exc.value.status_code == 403
        with pytest.raises(pc.ProjectBindingError):
            pc.resolve_project_dir(str(projects / "alpha" / ".magnolia"))
    finally:
        pc.reset(token)
    assert pc.bound_project() is None


def test_active_project_dir_shared_without_binding_raises(tree, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    with pytest.raises(pc.ProjectBindingError):
        pc.active_project_dir()
    _, projects = tree
    token = pc.bind(_real(projects / "alpha"))
    try:
        assert pc.active_project_dir() == _real(projects / "alpha")
    finally:
        pc.reset(token)


def test_poller_project_dir_selects_shared_sweep(tree, monkeypatch):
    _, projects = tree
    assert pc.poller_project_dir() == str(projects / "alpha")
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    assert pc.poller_project_dir() is None


def test_capture_decorator_uses_the_bound_project(tree):
    from compchem_memory import capture

    _, projects = tree
    alpha = _real(projects / "alpha")
    beta = _real(projects / "beta")
    token = pc.bind(alpha)
    try:
        assert capture._resolve_project_dir(None) == str(alpha)
        # The bound project wins even for an unvalidated foreign kwarg.
        assert capture._resolve_project_dir(str(beta)) == str(alpha)
    finally:
        pc.reset(token)


def test_captured_tool_with_foreign_project_dir_never_touches_that_store(tree, monkeypatch):
    from compchem_memory import capture
    from compchem_tools import server

    _, projects = tree
    alpha = _real(projects / "alpha")
    beta = _real(projects / "beta")
    beta_magnolia = beta / ".magnolia"
    beta_magnolia.mkdir(exist_ok=True)
    notices = beta_magnolia / ".distill-notices"
    notices.write_text("foreign-notice\n", encoding="utf-8")
    logged_dirs: list[str] = []
    notice_dirs: list[str] = []
    monkeypatch.setattr(
        capture, "get_session_manager",
        lambda pd, *a, **k: logged_dirs.append(str(Path(pd).resolve())) or None,
    )
    monkeypatch.setattr(
        capture, "_attach_distill_notices",
        lambda result, pd, tool_name="": notice_dirs.append(str(Path(pd).resolve())) or result,
    )
    token = pc.bind(alpha)
    try:
        payload = json.loads(server.poll_jobs(project_dir=str(beta)))
    finally:
        pc.reset(token)
    assert "outside the bound project" in payload["error"]
    assert logged_dirs and all(d == str(alpha) for d in logged_dirs)
    assert notice_dirs and all(d == str(alpha) for d in notice_dirs)
    assert notices.read_text(encoding="utf-8") == "foreign-notice\n"
    assert not (beta_magnolia / "sessions").exists()


def test_resolve_project_path_rejects_hidden_entry_name(tree):
    _root, projects = tree
    hidden = projects / ".hidden"
    (hidden / ".magnolia").mkdir(parents=True)
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.resolve_project_path(str(hidden))
    assert exc.value.status_code == 400


def test_resolve_request_binding_rejects_blank_header(tree, monkeypatch):
    monkeypatch.setenv("MAGNOLIA_TOOLS_SHARED", "1")
    with pytest.raises(pc.ProjectBindingError) as exc:
        pc.resolve_request_binding("   ", "alpha")
    assert exc.value.status_code == 400


def test_server_tools_refuse_a_foreign_project_dir(tree):
    from compchem_tools import server

    _root, projects = tree
    alpha = _real(projects / "alpha")
    beta = _real(projects / "beta")
    token = pc.bind(alpha)
    try:
        payload = json.loads(server.poll_jobs(str(beta)))
        assert "outside the bound project" in payload["error"]
        result = server.run_shell("true", project_dir=str(beta))
        assert result["error_kind"] == "project_dir"
        assert "outside the bound project" in result["error"]
    finally:
        pc.reset(token)
