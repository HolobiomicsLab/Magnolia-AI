# Changelog

This file records changes for people who install and use Magnolia.
Keep Unreleased empty until there is a user-facing change to add as a bullet.

## Unreleased

### Added

- `magnolia --version` prints the Magnolia version, read from the `VERSION` file at the repository root.

## 2.2.0 - 2026-12-16

First numbered release since the tag `magnolia-v2.1.0-collegium` (13 November 2026).

### Added

- `./install.sh`: one command creates the environment, installs both packages and links `magnolia`. (#36)
- `magnolia-install`, a one-stop installer: `./opencode_cc_mem/softwares/bin/magnolia-install --run --project my_project` runs the core install, the pinned OpenCode 2.3.0, sign-in, the model choice, the first project, Node, OpenCode Desktop, the desktop plugin, the boot service and the first launch. Without `--run` it prints the plan and changes nothing.
- `magnolia doctor [project]`: a health check of Python, OpenCode, the memory model and the tools daemon. (#36)
- `magnolia service status|start|stop|restart` for the OpenCode v2 background service. (#37)
- Goal mode: `python3 -m router_runner.front goal start|status|approve|reject`. (#38)
- Front inbox: `python3 -m router_runner.front inbox` lists unread replies, pending approvals and blocked work. (#44)
- Magnolia Desktop, a plugin for OpenCode Desktop, with Watch, Jobs & Rounds, Artifacts (offline 3D structure viewer) and Notebook panels. See `opencode_cc_mem/desktop_plugin/QUICKSTART.md`.
- `magnolia-autostart install` starts the desktop server at boot on Linux, macOS and WSL.
- MCP skills, opt-in and experimental: `MAGNOLIA_MCP_SKILLS=1` lets OpenCode 2.4.4 or newer load the skills served by the MCP servers listed in `<project>/.magnolia/mcp-skills.json`, and `magnolia service mcp-reconnect <server> --project <dir>` refreshes one server. (#41)
- `magnolia-skills`, a separate opt-in MCP server that serves the bundled skills. (#40)
- GPU requests (GRES) in cluster job submission. (#32)
- Optional LLM adjudication of conflicting memory entries, off by default. (#33)
- The OpenCode Go plan (`opencode-go/*`) as a provider for the memory model.
- Requests to the tools service are authenticated with rotating tokens. (#29)

### Changed

- `python3 -m router_runner.front say` returns at once by default. Use `--wait` to wait for a reply. (#44)
- `magnolia setup` groups models by provider and lets you return to the provider list.
- The memory path works with OpenCode 2.3.0. (#25)
- The README links to the Magnolia documentation and the MCP tool catalogue. (#45)

### Fixed

- A session whose handover failed is reported at the next start, in the boot context and in `memory_get_context`, instead of passing silently.
- Desktop Artifacts keeps viewer selections when you switch tabs or styles.
- Desktop health check now accepts WSL paths for projects added with the Windows folder picker.
- Front-desk skills follow the Agent Skills format. (#39)
