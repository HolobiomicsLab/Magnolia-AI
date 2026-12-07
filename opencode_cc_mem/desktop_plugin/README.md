# Magnolia Desktop Plugin (`magnolia.desktop`)

OpenCode v2.3.0+ server + `./gui-experimental` Desktop plugin (**Milestones D0–D5**).

- **Installer & Quickstart (D5):** [scripts/install-magnolia-desktop.sh](scripts/install-magnolia-desktop.sh), [scripts/Install-MagnoliaDesktop.ps1](scripts/Install-MagnoliaDesktop.ps1), and [QUICKSTART.md](QUICKSTART.md)
- **Launcher:** [../softwares/bin/magnolia-desktop](../softwares/bin/magnolia-desktop) (Linux `--desktop` + WSL2 `--serve` + `--configure-only` + `--sync-win-config`)
- **Server entrypoint:** `dist/index.js` (zero-dependency runtime anchor registering `magnolia.desktop`)
- **Desktop GUI entrypoint:** `dist/gui-experimental.cjs` (Solid.js `setup()` + Electron `main()` IPC bridge)
- **Workspace chrome (D1):**
  - `session.header`: `Front Desk` (green) vs. `Dev Mode` / `<lane>` (amber) indicator + **Magnolia Front** panel toggle
  - `window.bottom`: `HealthDots` bar (`v2`, `Tools`, `Memory`, `Perspicacite`, `Cluster`) with 15s polling and circular refresh control
  - Side panel tabs (**D1–D4**): **Watch**, **Jobs & Rounds**, **Artifacts** (offline vendored 3Dmol + CSV/TSV + images + reports + resizable panes), **Notebook** (3-tier Project/Staging/Skills + H1 Collegium Observatory & draft preview), and **Diagnostics**
- **Supported topologies:**
  - `local`: Linux Desktop + local Magnolia repo
  - `wsl`: Windows OpenCode Desktop -> WSL2 (`wsl.exe --cd ... --exec ...`)
  - `ssh`: Windows or Linux OpenCode Desktop -> remote Linux (`ssh -T -o BatchMode=yes ...`)

## One-Command Install (`install-magnolia-desktop.sh`)

Expects OpenCode `v2.3.0` pre-installed at `~/.local/share/magnolia-v2/bin/opencode` (see `docs/getting-started.md`) or passed via `--opencode-tarball <archive>`:

```bash
cd opencode_cc_mem/desktop_plugin
bash scripts/install-magnolia-desktop.sh --opencode-tarball /path/to/opencode-linux-<arch>.tar.gz
```

See [QUICKSTART.md](QUICKSTART.md) for the 1-page Linux & Windows+WSL2 scientist walkthrough. Useful installer flags: `--check` (preflight audit), `--dry-run`, `--opencode-tarball <archive>`, `--sync-win-config` / `--no-win-sync`, `--project <lane>`, `--allow-nonmaster`.

## Manual Build & Test

```bash
cd opencode_cc_mem/desktop_plugin
ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm install
npm run build
npm test
```

## Quick Launch (`magnolia-desktop`)

From WSL2 (starts `compchem-tools` on the deterministic v2 port, renders an isolated v2 serve config + `opencode-v2.db`, enforces Kimi `NO_PROXY`, and syncs Windows OpenCode Desktop's `%USERPROFILE%\.config\opencode\opencode.json`):

```bash
../softwares/bin/magnolia-desktop \
  --repo-root /path/to/project_magnolia-front \
  --allow-nonmaster --sync-win-config --replace
```

Useful flags: `--project <name>` (default `front`), `--status`, `--stop`, `--dry-run`, `--serve`, `--desktop`, `--port <port>`.

## Plugin Configuration (`opencode.json`)

Register the local plugin directory in OpenCode v2.3.0+ using `"plugins"` (with `"package"` + `"options"`):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "plugins": [
    {
      "package": "file:///path/to/project_magnolia-exp/opencode_cc_mem/desktop_plugin",
      "options": {
        "mode": "auto",
        "repoRoot": "/path/to/project_magnolia-front",
        "pythonBin": "/path/to/project_magnolia/.venv/bin/python3",
        "serveConfigPath": "/home/user/.local/state/magnolia-desktop/opencode-serve.json",
        "wslDistro": "",
        "sshHost": ""
      }
    }
  ]
}
```

> [!NOTE]
> `options.repoRoot` is **required** in `opencode.json` so both Electron `main()` and the renderer workspace badge know the active repository root (`MAGNOLIA_REPO_ROOT` works as a `main()`-only fallback).
> If using `mode: "ssh"`, `BatchMode=yes` requires passwordless SSH key authentication and pre-populated `known_hosts` for `sshHost`.

### Options

| Option | Default | Description |
| :--- | :--- | :--- |
| `mode` | `"auto"` | `"auto"`, `"local"`, `"wsl"`, or `"ssh"`. On `win32`, `"auto"` selects `"wsl"` for parsed loopback server URLs (`localhost`, `127.0.0.0/8`, `::1`) and `"ssh"` otherwise. |
| `repoRoot` | `$MAGNOLIA_REPO_ROOT` (required) | Linux/WSL repository root containing `opencode_cc_mem/`. |
| `pythonBin` | `$MAGNOLIA_PYTHON` or `<repoRoot>/.venv/bin/python3` | Python interpreter inside WSL/Linux used to run `router_runner.front`, health probes, and the stdin-only PTY wrapper (set explicitly if your `.venv` sits in a shared worktree). |
| `serveConfigPath` | `$XDG_STATE_HOME/magnolia-desktop/opencode-serve.json` | Optional path to the active rendered serve config so `probeHealth` checks the exact active `compchem-tools` port and `compchem-memory` project. |
| `wslDistro` | unset | Optional WSL distro name passed as `wsl.exe -d <wslDistro>` when multiple distros are installed. |
| `sshHost` | unset | Required when `mode === "ssh"` (passed after `--` to `ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR`). |

## Windows OpenCode Desktop Smoke-Test Checklist (D0 Gate — Verified)

Run this manual verification on the Windows OpenCode Desktop client after building on WSL2:

1. **Register the plugin on the Windows Desktop sidecar** (`C:\Users\<User>\.config\opencode\opencode.json`, or run `magnolia-desktop --sync-win-config`):
   > [!IMPORTANT]
   > OpenCode Desktop (`v2.4.3`) only loads `./gui-experimental` plugins from its own local sidecar config (`%USERPROFILE%\.config\opencode\opencode.json`), not from secondary servers added in the server switcher (`http://127.0.0.1:4096`).
   Use `file://wsl.localhost/<distro>/...` for zero-copy loading from WSL2, while keeping Linux paths inside `options`:
   ```json
   {
     "$schema": "https://opencode.ai/config.json",
     "plugins": [
       {
         "package": "file://wsl.localhost/Ubuntu/path/to/project_magnolia-exp/opencode_cc_mem/desktop_plugin",
         "options": {
           "mode": "auto",
           "repoRoot": "/path/to/project_magnolia-front",
           "pythonBin": "/path/to/project_magnolia/.venv/bin/python3",
           "wslDistro": "Ubuntu"
         }
       }
     ]
   }
   ```
2. **Start OpenCode v2.3.0 inside WSL2** with an isolated DB and password (or run `magnolia-desktop --serve`):
   ```bash
   OPENCODE_CONFIG=/tmp/magnolia-d0-opencode.json \
   OPENCODE_DB=/tmp/magnolia-d0.db \
   OPENCODE_DISABLE_PROJECT_CONFIG=1 \
   OPENCODE_SERVER_PASSWORD=change-me \
   ~/.local/share/magnolia-v2/bin/opencode serve --hostname 127.0.0.1 --port 4096
   ```
3. **Connect Windows OpenCode Desktop** to `http://127.0.0.1:4096` and **open an active session** (send a first prompt or create a session via API; `session.header` and `/magnolia-watch` stay hidden/disabled on the blank "New Session" landing screen).
   - Git worktrees such as `project_magnolia-front` collapse under their canonical repo (`project_magnolia`) in the project picker; opening `project_magnolia` or a non-git folder works because `options.repoRoot` sets the target repo.
4. **Verify `./gui-experimental` loads in Electron** (checks upstream `#64866` — Windows `require` / path handling):
   - Confirm the workspace badge + **Magnolia Front** button (or compact sliders icon) appear in `session.header`, and the **HealthDots** bar appears in `window.bottom`.
   - Open DevTools (`Ctrl+Shift+I`) if missing and confirm there are no `magnolia.desktop` `./gui-experimental` load errors.
5. **Click `Probe Bridge`** in the **Magnolia Watch (D1)** side panel:
   - Expected: `os=win32 mode=wsl sameMachine=false front=true (router_runner.front reachable)` (if `wsl.exe` targets a specific distro, set `wslDistro` in plugin `options`).
6. **Click `Test PTY Gate`** in the **Magnolia Watch (D1)** side panel:
   - Expected: `PASS (mode=wsl nonTTY=3 pty=0)`.

**Status:** D0 & D1 gates verified passing on Windows OpenCode Desktop `v2.4.3` + WSL2 `Ubuntu` (`Front Desk` badge, health strip, `--status`, `Probe Bridge`, `Test PTY Gate`).

## D2 Watch, Approvals & Jobs Panel

`Magnolia Watch` now includes three tabs backed by [src/watch.ts](src/watch.ts) and [src/watch_panel.tsx](src/watch_panel.tsx):

- **Watch:** 5-second auto-polling (`pollWatch`) over `router_runner.front` + `front_goal` (`lane` / `goal` selectors, phase badge, metric vs. target score, 5 budget progress bars, kill counters, Emergency **STOP** / **Resume** controls, `driver.log` / `goal-test` log tails), plus prominent **Pending Human Approval** cards (`round`, `step`, `work_item`, `targets`, `content_hash`, remaining budget, request summary, and `work/change.patch` preview).
- **Jobs & Rounds:** status-filtered `agentd.db` work items & `always-on` pending approvals with **Approve (PTY)**, **Run**, **Cancel**, and **Fetch** (`front change status` receipt + patch + log tail), plus `Rounds` history and `Kill Ledger`.
- **Safety Property G1:** Human approval methods (`approveGoalStep`, `approveWorkItem`) use narrow typed Effect `Schema` contracts with fixed argv (`--lane`, `--goal-id`/`--work-item`, `--nonce` redacted in previews) and always set `requirePty: true` so `front._require_terminal()` remains enforced.

## D3 Artifacts & Offline 3Dmol Panel

- **Artifacts tab ([src/artifacts.ts](src/artifacts.ts)):** Lane/goal/work-item file discovery and read-only cross-OS bridge (`.pdb`, `.mmcif`, `.sdf`, `.mol2`, `.xyz`, `.png`/`.svg`, `.csv`/`.tsv`, `.md`, `.log`, `.patch`), enforcing strict lane-root symlink confinement and rejecting sensitive files (`.env*`, `.pem`, `.key`).
- **Offline 3Dmol viewer:** Renders locally vendored `assets/3Dmol-min.js` inside a strict CSP (`default-src 'none'; connect-src 'none'`) `iframe` `srcdoc` with `Cartoon`, `Ball & Stick`, `Stick`, `Sphere`, `Line`, and `VDW Surface` representations — zero external CDNs.

## D4 3-Tier Memory Browser & Collegium H1 Bridge

- **Notebook tab ([src/notebook.ts](src/notebook.ts)):** Browse **Project**, **Staging**, and **Skills / Rules** with live debounced search, provenance metadata, resizable list/detail panes, and `compchem_memory` staging actions (`Confirm`, `Acknowledge & Confirm` on `ConflictCandidatesError` holds, `Park`/`Unpark`, and `Reject` archiving).
- **Collegium H1 bridge:** Lists prepared drafts from `collegium drafts list`, previews draft excerpts alongside the copyable terminal `collegium ... share --draft <id>` command (`ctx.system.copy`), and opens `http(s)` Observatory/Library tickets cleanly in the OS browser (`ctx.system.openExternal`).

Run all tests (unit + real `opencode v2.3.0` + `router_runner.front` G1 integration + D3/D4/D5 suites):
```bash
cd opencode_cc_mem/desktop_plugin && npm test
```
