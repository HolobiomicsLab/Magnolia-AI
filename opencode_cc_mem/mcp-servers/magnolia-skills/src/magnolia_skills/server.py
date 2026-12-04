"""Serve Magnolia's skill directories over MCP stdio."""

import argparse
import os
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.skills.provider import SkillsDirectoryProvider


def create_server(skills_dir: Path) -> FastMCP:
    """Serve the given skills directory using FastMCP's Skills extension."""
    return FastMCP("magnolia-skills", providers=[SkillsDirectoryProvider(skills_dir)])


def _bundled_skills_dir() -> Path | None:
    source_dir = Path(__file__).resolve().parent
    source_layout = ("opencode_cc_mem", "mcp-servers", "magnolia-skills", "src", "magnolia_skills")
    if source_dir.parts[-len(source_layout):] == source_layout:
        return source_dir.parents[3] / ".opencode" / "skills"
    return None


def main() -> None:
    """Select a skills directory and run the stdio server."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skills-dir", help="Skills directory (overrides MAGNOLIA_SKILLS_DIR)")
    configured_dir = parser.parse_args().skills_dir
    if configured_dir is None:
        configured_dir = os.environ.get("MAGNOLIA_SKILLS_DIR") or None

    if configured_dir is None:
        skills_dir = _bundled_skills_dir()
    else:
        skills_dir = Path(os.path.expanduser(configured_dir)).absolute()
    if configured_dir == "" or skills_dir is None or not skills_dir.is_dir():
        location = f" at {configured_dir!r}" if configured_dir is not None else ""
        raise SystemExit(
            f"magnolia-skills: skills directory not found{location}. "
            "Set --skills-dir or MAGNOLIA_SKILLS_DIR to a skills directory."
        )
    try:
        server = create_server(skills_dir)
    except ValueError as error:
        # fastmcp checks every folder at start and names the ones it refuses.
        raise SystemExit(f"magnolia-skills: {error}") from None
    server.run(transport="stdio", show_banner=False)
