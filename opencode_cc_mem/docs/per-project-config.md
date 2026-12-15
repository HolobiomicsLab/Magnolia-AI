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
gui  -> MAGNOLIA_PROJECT_DIR=.../projects/gui    tools :8249
```

The project and the memory server follow the location. The tools port is the
project's own derived port, after the fix described below.

### The tools port used to leak between projects

The first version of this experiment reported `gui -> :8246`. That was wrong.
`magnolia` rendered the port as `${COMPCHEM_TOOLS_PORT:-<derived>}`, and
`COMPCHEM_TOOLS_PORT` is an **output** the launcher exports into a session.
Rendering gui's configuration from a shell that was already running xiulian
therefore baked xiulian's port (8246) into gui's file. The derived value for
gui is 8249.

The consequence was not cosmetic: `compchem-tools-daemon.sh` keyed its pidfile
by port only, so a gui session would have attached to xiulian's daemon and
written into xiulian's store.

Two fixes are in this branch:

- `magnolia` now always derives the port from the project. An inherited
  `COMPCHEM_TOOLS_PORT` is ignored. Explicit overrides are `MAGNOLIA_TOOLS_PORT`
  (any runtime) and `MAGNOLIA_V2_PORT` (v2).
- the daemon writes a `*.project` sidecar next to its pidfile. If the port is
  held by a different project, `start` fails with a clear message instead of
  attaching.

Note that this also makes a *port collision* between two project names
harmless: the second project refuses to attach rather than silently sharing a
daemon.


## Open issues before this can be the default

1. **Daemon lifecycle.** `compchem-tools` is a remote MCP at a per-project
   port. With one pinned project the launcher starts that project's daemon.
   With many locations, something must start the daemon for each project that
   is opened (a supervisor, or a lazy start from the plugin). Until then a
   location without a daemon shows a failed MCP.
2. **Port ownership, not collisions.** `tools_port_for_project` uses
   `cksum % 90`, so two project names can map to one port. With the sidecar
   check above the second project now fails loudly instead of sharing a daemon,
   but it still cannot start. A wider range, or an explicit `MAGNOLIA_TOOLS_PORT`
   per colliding project, is the remaining choice.
3. **Plugin project resolution.** The desktop plugin must read the project from
   the session's location, not from `MAGNOLIA_PROJECT_DIR`. `health.ts` still
   reads the variable.
4. **Permissions.** One server means a session in project A can read project
   B's files. Each project's configuration should confine `external_directory`
   to itself.
5. **`perspicacite`** remains in the server-wide config because it is optional
   and shared. That is intentional.

## Permanent design (agreed 2026-12-14)

One server per tree. One shared `compchem-tools` daemon per tree. The project
is bound per request, not per process.

1. **Server.** Start without a project pin. `MAGNOLIA_PROJECT_DIR` is not
   exported to `opencode serve`; it is passed only to the daemon, if one is
   started.
2. **Config.** Each project directory's `opencode.json` is authoritative. The
   server-wide config is a clean skeleton (schema, model from
   `llm-setup.json`, the desktop plugin, optional `perspicacite`), not a clone
   of the first project's file.
3. **Tools.** One HTTP daemon per tree. Each request carries
   `X-Magnolia-Project-Dir` (remote MCP headers), with `/p/<name>/mcp` as a
   fallback route. A `contextvars.ContextVar` replaces the four environment
   reads in `server.py` (80, 268, 704, 808) and `view.py:34`. The background
   poller sweeps every `projects/*/.magnolia/runs`. Every `project_dir`
   argument must resolve inside the bound project, or the call fails.
4. **Memory.** Unchanged: one local MCP per location, pinned by that
   location's config.
5. **Permissions.** Drop `~/repos/**` from the template and from every project
   config; confine each project to its own directory plus read-only shared
   paths. The daemon's project-dir check is the second layer.
6. **Health.** Merge the session's config over the serve config; report `na`
   as not-ok; never fall back to another project.
7. **Acceptance.** One server, three locations (bots, gui, xiulian): each reads
   its own goal and writes only its own store, the health badge follows the
   selected project, a foreign `project_dir` is refused, and `--stop` cannot
   kill another project's process.

Phases:

| Phase | Content | Status |
|---|---|---|
| 0 | Port derivation, ownership sidecars, start/stop guards | done 2026-12-11 (`a0cb8377`, `8f875e57`) |
| 1 | Shared multi-project tools daemon | done 2026-12-15, opt-in via `MAGNOLIA_TOOLS_SHARED=1` |
| 2 | The four launcher/plugin bugs from the review | done 2026-12-15 |
| 3 | Permission boundary | done 2026-12-15 |
| 4 | Three-project smoke test, then consider the default | staging smoke passed 2026-12-15; default decision pending |

## Interface contract with gui (2026-12-14)

- **Health merge.** Base = the serve skeleton; overlay = the session's
  `opencode.json`. Merge `mcp.servers` per server name (the session wins).
  Keep `model`, `logLevel`, `plugins`, `$schema` and `permissions` from the
  skeleton. No fallback to `MAGNOLIA_PROJECT_DIR` or `projects/front`.
- **Health route.** `X-Magnolia-Project-Dir` is authoritative for MCP and
  health. `GET /p/<name>/health` returns 200 only when the project is bound and
  its `.magnolia` exists; 404 for an unknown project; 400 for a missing or
  foreign path. A plain `GET /` is liveness only.
- **Serve config.** `$STATE_DIR/opencode-serve.json`; the skeleton keeps the
  desktop plugin entry and its `repoRoot`, `pythonBin`, `serveConfigPath` and
  `wslDistro` options.
- **Viewer tool.** `magnolia_view_structure` must bind to the session project.
  If the plugin API does not expose `context.directory`, move the tool behind
  the daemon header or disable it in per-project mode.
- **Ownership.** Review bug 3 (health) is gui's; bugs 1, 2 and 4 are launcher
  work. The two `.opencode/plugins` path bugs are core plugin work.

## Tools contract with bots (2026-12-14)

Every client — the desktop server, a headless `--standalone run`, a CLI —
reaches `compchem-tools` the same way:

- one daemon per tree, one port (e.g. 8201);
- URL `http://127.0.0.1:<port>/mcp`;
- header `X-Magnolia-Project-Dir: <absolute canonical project directory>`;
- fallback route `/p/<name>/mcp` for clients without header support;
- health `GET /p/<name>/health`, 200 only when the project is bound and its
  `.magnolia` exists;
- the daemon canonicalises the path, requires it under
  `<tree>/opencode_cc_mem/projects/`, and confines every `project_dir`
  argument to the bound project.

The memory MCP is unchanged: local, one per location, pinned by that
location's `opencode.json`.

The read-only policy (`MAGNOLIA_MEMORY_READONLY=1`) is **per run, not per
project**. It stays in the parent environment of a `--standalone` run. It must
not go into the location config, or interactive sessions in the same project
would also lose the write tools. If a lane ever runs on the shared server, use
a per-run `OPENCODE_CONFIG` overlay for the environment value.

## Shared mode (Phase 1, opt-in)

Set `MAGNOLIA_TOOLS_SHARED=1` for the launcher, the desktop service and the
agents daemon. The flag stays off by default until Phase 4.

- **Port and owner.** `compchem-tools-daemon.sh` uses one tree port: v2 8201,
  v1 master 8001, v1 non-master 8101 (or `COMPCHEM_TOOLS_PORT`). The owner
  sidecar is `shared:<real tree root>`. A project-pinned daemon and the shared
  daemon refuse to attach to or stop each other on one port.
- **Rendered configs.** `magnolia`, `magnolia-desktop` and
  `magnolia-agents-daemon` write `compchem-tools` with the shared URL and
  `headers: {"X-Magnolia-Project-Dir": <realpath of the project>}`.
- **Request binding.** The server binds each request from the header, or from
  `/p/<name>/mcp` for clients without header support. A request with neither
  is 400 in shared mode; a blank or conflicting header is 400. An omitted
  `project_dir` defaults to the bound project; an explicit `project_dir`
  outside it is refused (403).
- **Sessions.** The streamable HTTP session manager keeps one task per
  `Mcp-Session-Id`, started at initialize. The server records the session's
  project at initialize and refuses that session id from another project with
  403; DELETE removes the record.
- **Capture and shell.** `run_shell` sets `MAGNOLIA_PROJECT_DIR` for
  `magnolia-run`; `@captured` uses the bound project through a resolver hook.
- **Health.** `GET /p/<name>/health` is 200 only when the project exists and
  its `.magnolia` exists; unknown project 404; bad or conflicting path 400.
  `GET /health` checks the header's project.
- **Poller.** The background sweep visits every `projects/*/.magnolia/runs`.

Legacy (flag unset) keeps the per-project daemon and per-project ports.

## Permission boundary (Phase 3)

The template and every rendered project config (and the shared serve skeleton)
carry the same ordered `permissions` rules:

- `external_directory`: deny `*`, then allow the tree's read-only shared paths
  (`<tree>/opencode_cc_mem/rules/*`, `AGENTS.md`, `.opencode/*`, `docs/*`);
- `read`: allow those same shared paths;
- `edit`: deny those same shared paths;
- `shell`: deny `*` (shell work goes through the `run_shell` MCP tool).

A session can edit its own location and read only the shared paths above.
Sibling projects under `projects/`, `.magnolia/` and `logs/` stay denied. The
blanket `~/repos/**` and `~/elise/**` allows are gone. `@@MAGNOLIA_ROOT@@` is
substituted as the canonical real path in all three renderers.

Per-project renders also add `external_directory` allow for the project's own
entry path `<tree>/opencode_cc_mem/projects/<name>/*` (the alias path of a
symlinked data-root store); the shared serve skeleton does not. A project may
append its own rules in `projects/<name>/.magnolia/model-overrides.json`
(`permissions` list, valid dict entries only); they come after the template
rules, so the last matching rule wins. Dev projects use this for edit scope on
the tree or sibling inboxes.

The shared daemon's bound-project check (`project_dir` must equal the
request's project) is the second layer for tool calls. Renderers keep the
template `permissions` array and merge/dedupe any legacy v1 translation.

## Phase 4 smoke (2026-12-15)

Staging tree with three project stores (bots, gui, xiulian), configs rendered
in shared mode (`X-Magnolia-Project-Dir` headers), one shared daemon on a test
port:

- Each project's `run_shell` read its own `.magnolia/GOAL.md` through
  `MAGNOLIA_PROJECT_DIR` and wrote its marker only to its own
  `.magnolia/sessions/*.jsonl`.
- `GET /p/<name>/health` returned 200 with its own name for each project;
  unknown project 404; `GET /health` with the header returned the project's
  own name.
- A foreign `project_dir` (gui while bound to bots) was refused.
- Reusing bots' `Mcp-Session-Id` with gui's header was refused (403).
- A project-pinned daemon `stop` refused to stop the shared daemon; shared
  `stop` cleaned pid/sidecar.
- Live rollout after merge: dev projects xiulian/gui/bots got
  `model-overrides.json` permissions for the tree/worktrees and inboxes; all
  10 `exp` project configs were re-rendered; `opencode-serve.json` refreshed
  with `magnolia-desktop --configure-only --per-project-config`.

## How to try it

```bash
magnolia-desktop --serve --per-project-config --port 4098 \
  --repo-root <tree> --project <initial> \
  --plugin-dir <tree>/opencode_cc_mem/desktop_plugin \
  --python <tree>/.venv/bin/python3
```

Render each project's configuration first (`magnolia --print-env <project>`
does it without launching), then add the directory in the desktop app.
