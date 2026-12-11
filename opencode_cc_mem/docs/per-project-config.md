# One server, many projects

Status: experimental, behind `magnolia-desktop --per-project-config`.
Branch: `exp/multi-project-config`.

## The problem

Today `magnolia-desktop` starts **one OpenCode server per Magnolia project**.
The reason is not OpenCode: it is how Magnolia builds the server.

- `magnolia-desktop` exports `MAGNOLIA_PROJECT_DIR=<project>` for the server
  process. The two Magnolia MCP servers are children of that process, so they
  inherit the value.
- It also exports `OPENCODE_DISABLE_PROJECT_CONFIG=1`, which turns off
  OpenCode's per-directory configuration discovery.
- The server's own `opencode-serve.json` contains the two Magnolia MCP servers,
  already pointed at one project.

So every location in that server resolves to the same project. Measured on
2026-12-11 with the desktop server pinned to `bots`:

```
bots location -> MAGNOLIA_PROJECT_DIR=.../projects/bots   tools :8278
gui  location -> MAGNOLIA_PROJECT_DIR=.../projects/bots   tools :8278
```

Rendering `projects/gui/opencode.json`, evicting the location and reloading
did not change the answer. The pin wins.

## What OpenCode already supports

OpenCode V2 has projects and locations. The running server exposes:

- `GET /api/project` — list projects;
- `GET /api/debug/location` — list loaded locations;
- `POST /api/session/{id}/move` — move a session to another directory;
- per-directory `opencode.json(c)` discovery, which merges into the server
  configuration.

The desktop app can add a project directory. The missing piece was Magnolia
disabling the discovery and pinning the MCP servers itself.

## The experiment

`--per-project-config` does three things:

1. exports `OPENCODE_DISABLE_PROJECT_CONFIG=0`;
2. removes `compchem-tools` and `compchem-memory` from the server's own
   `opencode-serve.json` (the plugin and `perspicacite` stay);
3. keeps `--project` only as the initial location.

Each project directory then supplies its own two MCP servers through the
`opencode.json` that `magnolia <project>` already renders.

Measured on port 4098 with two locations:

```
bots -> MAGNOLIA_PROJECT_DIR=.../projects/bots   tools :8278
gui  -> MAGNOLIA_PROJECT_DIR=.../projects/gui    tools :8246
```

One server, two projects, correct isolation.

## Open issues before this can be the default

1. **Daemon lifecycle.** `compchem-tools` is a remote MCP at a per-project
   port. With one pinned project the launcher starts that project's daemon.
   With many locations, something must start the daemon for each project that
   is opened (a supervisor, or a lazy start from the plugin). Until then a
   location without a daemon shows a failed MCP.
2. **Port collisions.** `tools_port_for_project` uses `cksum % 90`, so two
   projects can share a port. `gui` and `xiulian` both hash to 8246 today.
   Widen the range or keep an explicit registry.
3. **Plugin project resolution.** The desktop plugin must read the project from
   the session's location, not from `MAGNOLIA_PROJECT_DIR`. `health.ts` still
   reads the variable.
4. **Permissions.** One server means a session in project A can read project
   B's files. Each project's configuration should confine `external_directory`
   to itself.
5. **`perspicacite`** remains in the server-wide config because it is optional
   and shared. That is intentional.

## How to try it

```bash
magnolia-desktop --serve --per-project-config --port 4098 \
  --repo-root <tree> --project <initial> \
  --plugin-dir <tree>/opencode_cc_mem/desktop_plugin \
  --python <tree>/.venv/bin/python3
```

Render each project's configuration first (`magnolia --print-env <project>`
does it without launching), then add the directory in the desktop app.
