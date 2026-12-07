# Magnolia skills over MCP

`magnolia-skills` serves the skills in `opencode_cc_mem/.opencode/skills/` over
stdio using the `io.modelcontextprotocol/skills` extension. This separate server
is experimental and off by default. Interactive Claude Code sessions list the
skills as `magnolia-skills:<name>`. `claude -p` ignores MCP skills. OpenCode reads
`.opencode/skills/` from disk, so leave this server out of its configuration.

## Install and register

From `opencode_cc_mem/mcp-servers/magnolia-skills/`, install in a dedicated
virtual environment, with Python 3.11 or newer. FastMCP 4.2 would replace the version used to test
`compchem-memory` and `compchem-tools` in the shared environment.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

Register it in Claude Code using the absolute path to this environment. Run the
command from the project where you want the skills, or add `--scope user` to
have them in every project.

```sh
claude mcp add magnolia-skills -- /path/to/environment/bin/magnolia-skills
```

The editable install finds the bundled skills relative to the source files.
For another location, set `MAGNOLIA_SKILLS_DIR` or pass `--skills-dir` after the
server command. The command-line option takes precedence. An install outside
this source layout requires one of these settings. The server checks every folder
when it starts and stops with a message naming a skill it refuses.

## Run the tests

From this package directory, use the same dedicated environment.

```sh
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest tests -q
```
