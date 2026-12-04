"""The frontmatter of every bundled skill stays inside the Agent Skills format.

A strict reader refuses more than the one file that is wrong: an MCP skills
server built on fastmcp will not start on a folder where one SKILL.md has a
value that YAML reads as a date, and OpenCode's MCP skills client skips a skill
whose `metadata` is not text to text. So the whole set is checked here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

SKILLS_DIR = Path(__file__).resolve().parents[1] / ".opencode" / "skills"
SKILL_FILES = sorted(SKILLS_DIR.glob("*/SKILL.md"))

# The top-level fields of the Agent Skills format; anything else goes under
# `metadata`.
ALLOWED_FIELDS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}
NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class _StrictLoader(yaml.SafeLoader):
    """Refuses what strict readers refuse and plain YAML accepts: an alias, and
    a key written twice."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("the frontmatter must not use YAML aliases")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _value in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.YAMLError(f"the frontmatter has the key {key!r} twice")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _load(block: str):
    return yaml.load(block, Loader=_StrictLoader)  # a SafeLoader subclass


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), "SKILL.md must open with a frontmatter block"
    block, closing, _body = text[4:].partition("\n---\n")
    assert closing, "the frontmatter block is not closed"
    data = _load(block)
    assert isinstance(data, dict), "the frontmatter must be a mapping"
    return data


def test_the_skill_folders_are_found():
    assert SKILL_FILES, f"no SKILL.md under {SKILLS_DIR}"


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_frontmatter_is_valid(path: Path):
    data = _frontmatter(path)

    name = data.get("name")
    assert name == path.parent.name, "name must equal the folder name"
    assert len(name) <= 64 and NAME.fullmatch(name), (
        "name must be 1 to 64 characters of a-z, 0-9 and single hyphens"
    )

    description = data.get("description")
    assert isinstance(description, str) and description.strip(), (
        "description must be non-empty text"
    )
    assert len(description) <= 1024, "description must fit in 1024 characters"

    if "compatibility" in data:
        assert 1 <= len(str(data["compatibility"])) <= 500, (
            "compatibility must be 1 to 500 characters"
        )

    unknown = sorted(set(data) - ALLOWED_FIELDS)
    assert not unknown, f"move {unknown} under metadata"

    for key in sorted(set(data) - {"metadata"}):
        assert isinstance(data[key], str), (
            f"{key} must be text, quoted if YAML would read it as another type; "
            f"found {type(data[key]).__name__}"
        )

    metadata = data.get("metadata", {})
    assert isinstance(metadata, dict), "metadata must be a mapping"
    for key, value in metadata.items():
        assert isinstance(key, str) and isinstance(value, str), (
            f"metadata.{key} must be quoted text; found {type(value).__name__}"
        )


@pytest.mark.parametrize(
    "block",
    [
        "name: a\ndescription: one\ndescription: two\n",
        "name: a\ndescription: &d text\nlicense: *d\n",
    ],
    ids=["key-twice", "alias"],
)
def test_the_strict_reading_refuses(block: str):
    with pytest.raises(yaml.YAMLError):
        _load(block)
