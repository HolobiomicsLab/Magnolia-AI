import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "opencode_cc_mem/scripts/release_version.py"
PYPROJECTS = [
    Path("opencode_cc_mem/mcp-servers") / name / "pyproject.toml"
    for name in ("compchem-tools", "compchem-memory", "magnolia-skills")
]
ROUTER = Path("opencode_cc_mem/router_runner/__init__.py")
PACKAGE = Path("opencode_cc_mem/desktop_plugin/package.json")
LOCK = PACKAGE.with_name("package-lock.json")
FILES = [Path("VERSION"), *PYPROJECTS, ROUTER, PACKAGE, LOCK, Path("CITATION.cff"), Path("CHANGELOG.md")]
RELEASE_ENTRY = "- Add an example command."


def run_version(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
    )


@pytest.fixture
def tree(tmp_path):
    for relative in FILES:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, target)
    return tmp_path


def test_check_repository():
    result = run_version("--check")
    assert result.returncode == 0, result.stderr


def test_release_notes(tree):
    changelog = tree / "CHANGELOG.md"
    section = "## 2.2.0 - 2026-12-10\n\n### Added\n\n- Release entry.\n"
    content = (
        "## Unreleased\n\n- Pending entry.\n\n"
        "## 2.2.1 - 2026-12-11\n\n- Later entry.\n\n"
        f"{section}\n"
        "## 2.1.0 - 2026-12-01\n\n- Earlier entry.\n"
    )
    changelog.write_text(content, encoding="utf-8")

    result = run_version("--notes", "2.2.0", "--root", tree)
    assert result.returncode == 0, result.stderr
    assert result.stdout == section
    assert changelog.read_text(encoding="utf-8") == content

    result = run_version("--notes", "2.0.0", "--root", tree)
    assert result.returncode == 1
    assert not result.stdout
    assert "2.0.0" in result.stderr

    changelog.write_text(content + f"\n{section}", encoding="utf-8")
    result = run_version("--notes", "2.2.0", "--root", tree)
    assert result.returncode == 1
    assert not result.stdout
    assert "found 2" in result.stderr


@pytest.mark.parametrize("first_release", [False, True])
def test_bump(tree, first_release):
    citation = tree / "CITATION.cff"
    if first_release:
        citation.write_text(
            'cff-version: 1.2.0\n'
            '# The repository carries no tag yet. On the first release, add:\n'
            '#   version: "X.Y.Z"\n'
            '#   date-released: "YYYY-MM-DD"\n',
            encoding="utf-8",
        )
    changelog = tree / "CHANGELOG.md"
    changelog.write_text(
        f"# Changelog\n\n## Unreleased\n\n### Added\n\n{RELEASE_ENTRY}\n\n"
        "## 2.2.0 - 2026-12-10\n\n- An earlier entry.\n",
        encoding="utf-8",
    )
    old_version = (tree / "VERSION").read_text(encoding="utf-8").strip()
    old_lock = (tree / LOCK).read_text(encoding="utf-8")

    result = run_version("3.4.5", "--date", "2027-01-02", "--root", tree)

    assert result.returncode == 0, result.stderr
    assert (tree / "VERSION").read_text(encoding="utf-8") == "3.4.5\n"
    for relative in PYPROJECTS:
        assert tomllib.loads((tree / relative).read_text(encoding="utf-8"))["project"]["version"] == "3.4.5"
    assert '__version__ = "3.4.5"\n' in (tree / ROUTER).read_text(encoding="utf-8")
    assert json.loads((tree / PACKAGE).read_text(encoding="utf-8"))["version"] == "3.4.5"
    new_lock = (tree / LOCK).read_text(encoding="utf-8")
    assert new_lock == old_lock.replace(f'"version": "{old_version}"', '"version": "3.4.5"', 2)
    lock_data = json.loads(new_lock)
    assert lock_data["version"] == lock_data["packages"][""]["version"] == "3.4.5"
    assert citation.read_text(encoding="utf-8").endswith('version: "3.4.5"\ndate-released: "2027-01-02"\n')
    assert changelog.read_text(encoding="utf-8") == (
        f"# Changelog\n\n## Unreleased\n\n## 3.4.5 - 2027-01-02\n\n### Added\n\n{RELEASE_ENTRY}\n\n"
        "## 2.2.0 - 2026-12-10\n\n- An earlier entry.\n"
    )
    result = run_version("--check", "--root", tree)
    assert result.returncode == 0, result.stderr


def test_check_reports_all_mismatches(tree):
    version = (tree / "VERSION").read_text(encoding="utf-8").strip()
    for relative in (PYPROJECTS[0], LOCK):
        path = tree / relative
        path.write_text(path.read_text(encoding="utf-8").replace(f'"{version}"', '"9.8.7"', 1), encoding="utf-8")

    result = run_version("--check", "--root", tree)

    assert result.returncode == 1, result.stderr
    output = result.stdout + result.stderr
    assert str(PYPROJECTS[0]) in output
    assert str(LOCK) in output


def test_check_requires_one_changelog_section(tree):
    changelog = tree / "CHANGELOG.md"
    version = (tree / "VERSION").read_text(encoding="utf-8").strip()
    text = changelog.read_text(encoding="utf-8")
    heading = next(line for line in text.splitlines() if line.startswith(f"## {version} - "))
    changelog.write_text(text.replace(heading + "\n", "", 1), encoding="utf-8")

    result = run_version("--check", "--root", tree)

    assert result.returncode == 1, result.stderr
    assert "CHANGELOG.md" in result.stdout + result.stderr


def test_check_accepts_crlf_version_file(tree):
    version = (tree / "VERSION").read_text(encoding="utf-8").strip()
    (tree / "VERSION").write_bytes(f"{version}\r\n".encode())

    result = run_version("--check", "--root", tree)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("version", "unreleased", "error"),
    [("v3.4.5", RELEASE_ENTRY, "X.Y.Z"), ("3.4.5", "### Added", "Unreleased")],
)
def test_refuses_invalid_release(tree, version, unreleased, error):
    (tree / "CHANGELOG.md").write_text(f"## Unreleased\n\n{unreleased}\n", encoding="utf-8")
    before = {relative: (tree / relative).read_bytes() for relative in FILES}

    result = run_version(version, "--root", tree)

    assert result.returncode != 0
    assert error in result.stdout + result.stderr
    assert {relative: (tree / relative).read_bytes() for relative in FILES} == before
