# Magnolia Desktop — 1-Page Scientist Quickstart

Run Project Magnolia in **OpenCode Desktop** with live Watch approvals, offline **3Dmol** molecular structure inspection, **3-tier Notebook** curation, and **Collegium H1** sharing — without VS Code or editing config files by hand.

---

## 1. One-Time Setup

Before running setup, install or download the pinned **OpenCode `v2.3.0` CLI** release archive from `https://github.com/sst/opencode/releases/tag/v2.3.0` (the installer verifies and links `v2.3.0` — it does not download binaries automatically; see `docs/getting-started.md` for SHA-256 verification). Pass `--opencode-tarball /path/to/opencode-linux-<arch>.tar.gz` once, or pre-place `opencode` at `~/.local/share/magnolia-v2/bin/opencode`.

### Option A — Windows (OpenCode Desktop) + WSL2 (Ubuntu)

1. Install **OpenCode Desktop** (`v2.3.0+` / `v2.4.3+`) on Windows and ensure **WSL2 (Ubuntu)** contains your Magnolia checkout.
2. In your WSL2 terminal (or via PowerShell using `scripts/Install-MagnoliaDesktop.ps1`), run:
   ```bash
   cd /path/to/project_magnolia/opencode_cc_mem/desktop_plugin
   bash scripts/install-magnolia-desktop.sh --opencode-tarball /path/to/opencode-linux-x64.tar.gz
   ```
   (Omit `--opencode-tarball` if `~/.local/share/magnolia-v2/bin/opencode` already has `v2.3.0`.) This installs the pinned OpenCode CLI `v2.3.0` into `~/.local/share/magnolia-v2/bin/opencode`, builds `magnolia.desktop`, links `~/.local/bin/magnolia-desktop`, creates your isolated v2 config, and updates Windows `%USERPROFILE%\.config\opencode\opencode.json` (with `.bak` backup).

### Option B — Linux Workstation

```bash
cd /path/to/project_magnolia/opencode_cc_mem/desktop_plugin
bash scripts/install-magnolia-desktop.sh --opencode-tarball /path/to/opencode-linux-x64.tar.gz
```
This installs pinned OpenCode `v2.3.0` (or verifies an existing install), builds the plugin, links `~/.local/bin/magnolia-desktop`, and installs a **Magnolia Desktop** entry in your desktop application menu. Run `bash scripts/install-magnolia-desktop.sh --check` at any time to verify every prerequisite.

---

## 2. Daily Launch

- **Linux:** Click **Magnolia Desktop** in your application menu, or run `magnolia-desktop`.
- **Windows + WSL2:**
  1. Start the WSL server:
     ```bash
     magnolia-desktop --replace
     ```
     (Check the printed password or `~/.local/state/magnolia-desktop/opencode-server-password`; username is `opencode`.)
  2. Open **OpenCode Desktop** on Windows and connect to `http://127.0.0.1:4096`.
  3. Open any chat session to activate the Magnolia controls in the top header and bottom status bar.

---

## 3. Everyday Research Workflow

| Where | What you do |
| :--- | :--- |
| **Header Badge** | Green **`Front Desk`** means you are in normal scientist mode (`projects/front`). Amber **`Dev Mode`** warns you opened a single project lane directly. Click **`Magnolia Front`** to open the side panel. |
| **Watch** tab | Track goal progress (`phase`, metrics, 5 budget bars), view `driver.log` / `goal-test` tails, use **STOP** / **Resume**, and click **Approve (PTY)** or **Reject** on pending human approvals (enforces **G1** terminal confirmation). |
| **Jobs & Rounds** | Filter work items (`Pending`, `Active`, `Completed`, `Stopped`), inspect round diffs, and jump back to Watch approvals. |
| **Artifacts** | Click any run `.pdb`, `.mmcif`, `.sdf`, `.mol2`, `.png`/`.svg`, `.csv`/`.tsv`, `.md`, or `.log` file. Structures render offline with vendored **3Dmol** (`Cartoon`, `Ball & Stick`, `Surface`), and panes resize cleanly. |
| **Notebook** | Browse **Project**, **Staging**, and **Skills / Rules**. On **Staging** entries, click **Confirm**, **Park**, or **Reject** (conflict holds require explicit **Acknowledge & Confirm**). Use **Collegium Hub (H1)** to open **Observatory**/**Library** in your browser or preview a prepared draft and copy its interactive `collegium share --draft ...` terminal command. |
| **Bottom Health Strip** | Live status dots (`v2`, `Tools`, `Memory`, `Perspicacite`, `Cluster`) + manual refresh icon. |

---

## 4. Quick Troubleshooting

- **Header badge or side panel missing:** Ensure you are inside an active chat session (not the blank landing screen), then click **Refresh** in the bottom strip or open **Watch -> Diagnostics** and click **Probe Bridge** and **Test PTY Gate**.
- **Check backend daemons & ports from terminal:** Run `magnolia-desktop --status` (or `magnolia-desktop --stop` to shut down cleanly).
- **Database safety:** Magnolia Desktop always isolates OpenCode v2 state into `~/.local/share/opencode/opencode-v2.db` and never touches v1 `opencode.db`.
