"""Conformance and startup tests for the Magnolia Skills extension server."""

import asyncio
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastmcp.skills.provider", reason="FastMCP 4.2+ Skills support is required")

import yaml
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.skills.client import SkillsClientExtension

BUNDLED_SKILLS = Path(__file__).resolve().parents[3] / ".opencode" / "skills"
ENTRYPOINT = Path(sys.executable).with_name("magnolia-skills")


@pytest.fixture
def custom_skills(tmp_path):
    root = tmp_path / "custom"
    skill = root / "example-skill"
    skill.mkdir(parents=True)
    (root / "no-skill").mkdir()
    text = "---\r\nname: example-skill\r\ndescription: A sample skill\r\n---\r\nCafé\r\n"
    (skill / "SKILL.md").write_bytes(text.encode("utf-8"))
    return root


def _skill_files(root):
    files = {path.parent.name: path for path in root.glob("*/SKILL.md") if path.is_file()}
    assert files
    return files


async def _check_skill(client, entry, path):
    expected = path.read_bytes()
    lines = expected.decode("utf-8").splitlines()
    frontmatter = yaml.safe_load("\n".join(lines[1:lines.index("---", 1)]))
    assert entry.frontmatter.name == frontmatter["name"]
    assert entry.frontmatter.description == frontmatter["description"]

    assert isinstance(entry.resources, list)
    manifest = next(resource for resource in entry.resources if resource.uri == entry.uri)
    assert manifest.digest == f"sha256:{hashlib.sha256(expected).hexdigest()}"
    assert manifest.size == len(expected)

    skill = await client.read_skill(entry.uri)
    assert skill.files["SKILL.md"] == expected


@pytest.mark.parametrize("root_fixture", [None, "custom_skills"], ids=["bundled", "custom"])
def test_skills_conform(root_fixture, request):
    from magnolia_skills.server import create_server

    root = request.getfixturevalue(root_fixture) if root_fixture else BUNDLED_SKILLS
    files = _skill_files(root)

    async def check():
        client = Client(create_server(root), extensions=[SkillsClientExtension()])
        async with client:
            entries = await client.list_skills()
            assert sorted(entry.frontmatter.name for entry in entries) == sorted(files)
            for entry in entries:
                await _check_skill(client, entry, files[entry.frontmatter.name])

    asyncio.run(check())


@pytest.mark.parametrize("selection", ["default", "environment", "argument"])
def test_console_script_lists_selected_skills(selection, custom_skills, tmp_path):
    args = []
    env = {"MAGNOLIA_SKILLS_DIR": ""}
    root = BUNDLED_SKILLS if selection == "default" else custom_skills
    if selection == "environment":
        env["MAGNOLIA_SKILLS_DIR"] = str(custom_skills)
    if selection == "argument":
        env["MAGNOLIA_SKILLS_DIR"] = str(tmp_path / "missing")
        args = ["--skills-dir", str(custom_skills)]

    async def list_names():
        transport = StdioTransport(
            str(ENTRYPOINT), args, env=env, cwd=str(tmp_path), keep_alive=False
        )
        client = Client(
            transport, extensions=[SkillsClientExtension()], init_timeout=10, timeout=10
        )
        async with client:
            return sorted(entry.frontmatter.name for entry in await client.list_skills())

    assert asyncio.run(list_names()) == sorted(_skill_files(root))


@pytest.mark.parametrize("existing_file", [False, True], ids=["missing", "file"])
def test_console_script_rejects_non_directory(existing_file, tmp_path):
    path = tmp_path / "invalid-skills"
    if existing_file:
        path.touch()
    result = subprocess.run(
        [str(ENTRYPOINT), "--skills-dir", str(path)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert "skills directory" in result.stderr.lower()
    assert str(path) in result.stderr


def test_console_script_names_a_refused_skill(tmp_path):
    skill = tmp_path / "skills" / "dated-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: dated-skill\ndescription: A sample skill\nlast_verified: 2026-12-02\n---\nBody\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [str(ENTRYPOINT), "--skills-dir", str(skill.parent)],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.startswith("magnolia-skills: ")
    assert "Traceback" not in result.stderr
    assert str(skill) in result.stderr
