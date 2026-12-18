# Getting started

## Quick start (recommended)

Most users need one command and at most two answers:

```bash
git clone https://github.com/HolobiomicsLab/Magnolia-AI.git
cd Magnolia-AI
./opencode_cc_mem/softwares/bin/magnolia-install --run --project onboarding_demo
```

The installer runs all steps in order:

1. preflight: OS, `git`, `curl`, `python3`
2. core: repo-local `.venv`, both Magnolia packages, `magnolia` on PATH
3. pinned OpenCode CLI 2.3.0 (download and checksum)
4. sign-in: runs `opencode auth login` only when OpenCode has no credential or
   environment key
5. model choice: pick the main model; the memory model is derived and verified
6. first project (`onboarding_demo`: `.magnolia/` structure and `GOAL.md`)
7. Node (system Node 18+, or pinned 20.19.3)
8. OpenCode Desktop app (Linux AppImage, macOS `.app`; on WSL, prints the Windows link)
9. Magnolia desktop plugin (build and install)
10. boot service (`magnolia-autostart`)
11. first launch (OpenCode Desktop, or the terminal launcher)

You answer at most two prompts: the sign-in flow (step 4, only when needed) and the
model menu (step 5). Without `--run` the script prints the plan and changes nothing.
For containers and CI, `--no-model`, `--no-desktop-app`, `--no-autostart` and
`--no-launch` skip the steps that need a terminal or a display. `--project` is
optional (default `my_project`).

If you did not link `magnolia` into `~/.local/bin`, prefix commands with
`./opencode_cc_mem/softwares/bin/`.

In the model menu you can press Enter to keep OpenCode's default (switchable anytime
with `/models`) or browse by provider. Background memory runs often, so a cheap flash
model such as `opencode-go/deepseek-v4.1-flash` is recommended (reuses your OpenCode
login with no separate API key). Note: OpenCode Go (`opencode-go/*`) and OpenCode
(`opencode/*`) are separate provider entries in `opencode auth login`.

Run `magnolia doctor onboarding_demo` at any time to check Python packages, OpenCode
version, memory configuration and the `compchem-tools` daemon.

The sections below document the manual installation steps, credential files, pinned
OpenCode archives and the first-session verification exercise. For a different client,
install the Python packages below and continue with [harness adaptation](harness-adaptation.md).
Commands run from the repository root unless stated otherwise.

## 1. Prepare the machine

| Requirement | Check | Purpose |
|---|---|---|
| Git and access to this repository | `git --version` | Source, protocols and local memory history |
| Python 3.11+, with venv and pip | `python3 --version` | Both Magnolia packages |
| Bash, curl (and GNU coreutils for `magnolia-run`) | Checks below | Launching, execution logging and daemon supervision |
| OpenCode | `opencode --version` | Interactive harness and plugins |
| Main-model credentials | Authenticate in OpenCode | Conversation and tool use |
| Separate memory-model credentials | Step 4 | Extraction, handover and reranking |

Linux is the reference shell environment for these instructions. On Debian/Ubuntu,
the system packages are `git`, `python3-venv`, `python3-pip`, `curl`, `coreutils` and
`util-linux`; verify that the distribution's Python is at least 3.11. Windows users
need a Linux environment such as WSL for Magnolia's scripts. The Windows OpenCode
executable alone does not supply that environment.

Install OpenCode following its [official instructions](https://opencode.ai/docs/#install).
For example, with Node.js and npm already installed:

```bash
npm install -g opencode-ai
opencode --version
```

The launcher runs the OpenCode v2 runtime by default (`MAGNOLIA_OPENCODE_V2=0` selects
v1). It resolves the v2 binary in order: `MAGNOLIA_OPENCODE_V2_BIN`, then
`~/.local/share/magnolia-v2/bin/opencode`, then `opencode` on `PATH` (when
`opencode --version` reports `2.x`). Nothing in Magnolia downloads OpenCode for you.
If you want the pinned **OpenCode 2.3.0** release archive alongside another version,
install it into `~/.local/share/magnolia-v2/bin` (example for Linux arm64):

```bash
curl -fsSL -o opencode-linux-arm64.tar.gz \
  https://github.com/sst/opencode/releases/download/v2.3.0/opencode-linux-arm64.tar.gz
echo "3207fb5cdec448d479242c0f1a14f4f7bdfcad3a79209b5eb8f9003725e93711  opencode-linux-arm64.tar.gz" \
  | sha256sum --check -
mkdir -p ~/.local/share/magnolia-v2/bin
tar -xzf opencode-linux-arm64.tar.gz -C ~/.local/share/magnolia-v2/bin opencode
~/.local/share/magnolia-v2/bin/opencode --version   # opencode v2.3.0
```

The checksum above is that of the Linux arm64 archive. For another platform, take the
matching archive from the same release and record its SHA-256 when you install it.

Check the shell utilities before launching:

```bash
command -v git python3 bash curl
date +%s%N
```

If you plan to use `magnolia-run`, `date +%s%N` must print digits only (a result
ending in `N` indicates BSD `date` without GNU nanosecond timestamps). `setsid` and
GNU `timeout` are used when present; both `compchem-tools-daemon.sh` and `magnolia`
fall back to Python when they are absent.

**macOS:** `compchem-tools-daemon.sh` falls back to Python `os.setsid()` and portable
UTC timestamps, and `magnolia setup` falls back to Python when GNU `timeout` is
absent. Launch sessions through `./opencode_cc_mem/softwares/bin/magnolia <project>`
rather than bare `opencode` so the per-project tools daemon and plugin markers are
started automatically. If you use `magnolia-run`, install GNU `coreutils` with its
unprefixed `date` on `PATH` (installing `gdate` alone is not enough). Linux remains
the primary tested environment.

Scientific programs, a GPU, a cluster and Perspicacité are optional at this stage.
The Python packages expose interfaces; they do not install HADDOCK3, ORCA, GROMACS
or the other scientific executables. Each has its own dependencies and licence.

## 2. Install the Python packages

```bash
git clone https://github.com/HolobiomicsLab/Magnolia-AI.git
cd Magnolia-AI

python3 -m venv .venv
.venv/bin/python3 -m pip install --upgrade pip
.venv/bin/python3 -m pip install \
  -e opencode_cc_mem/mcp-servers/compchem-tools \
  -e opencode_cc_mem/mcp-servers/compchem-memory
```

The repository is public. A clone error concerns network access or Git itself,
before Python is involved.

Install **both packages in the same environment**: execution imports memory. If pip
is absent, run `.venv/bin/python3 -m ensurepip --upgrade` and retry. Use the explicit
interpreter path to avoid installing into a different Python.

Verify imports against a disposable project. Importing the servers starts background
workers, so give them an empty directory rather than a research notebook:

```bash
MAGNOLIA_CHECK_DIR="$(mktemp -d)"
MAGNOLIA_PROJECT_DIR="$MAGNOLIA_CHECK_DIR" \
MAGNOLIA_RULES_DIR="$PWD/opencode_cc_mem/rules" \
  .venv/bin/python3 -c \
  "import compchem_tools.server, compchem_memory.server; print('Helper programs are ready.')"
.venv/bin/magnolia-memory --help
.venv/bin/python3 -m pip check
```

Expected: the readiness message, CLI subcommands, and no broken package requirements.
This checks Python imports, not OpenCode connectivity, model authentication or
scientific binaries. Resolve a `ModuleNotFoundError`, including one for `httpx`, before
continuing; both editable installs should use the current checkout.

## 3. Check capture without a model

This works without OpenCode or an API key. It records an explicitly executed command;
`log-bash` itself does **not** execute the command supplied to it.

```bash
MAGNOLIA_DEMO_DIR="$(mktemp -d)"
printf 'Magnolia capture check\n'
.venv/bin/magnolia-memory log-bash \
  --project-dir "$MAGNOLIA_DEMO_DIR" \
  --working-dir "$PWD" \
  --command "printf 'Magnolia capture check\\n'" \
  --exit 0 --result-summary 'Magnolia capture check'

.venv/bin/python3 - "$MAGNOLIA_DEMO_DIR" <<'PY'
import json
import pathlib
import sys
logs = list((pathlib.Path(sys.argv[1]) / '.magnolia' / 'sessions').glob('*.jsonl'))
events = [json.loads(line) for log in logs for line in log.read_text().splitlines()]
assert any(e['event_type'] == 'bash_execution' and e['exit_code'] == 0 for e in events)
print('Recorded command found in', logs[0])
PY
```

Expected: a JSONL file under `.magnolia/sessions/` containing the command and exit status.
This proves local logging only. Step 6 checks the additional interactive behaviour.

## 4. Configure the two model roles

| Role | Configuration | Credentials |
|---|---|---|
| Main agent | OpenCode provider/model ID | OpenCode authentication |
| Background memory | `magnolia setup` or `magnolia memory set` | Variables read by Magnolia's Python client |

Authenticate the main model with `opencode auth login`, then inspect IDs with
`opencode models` ([OpenCode CLI](https://opencode.ai/docs/cli/)). Choose an ID available
to your account; this guide does not prescribe a subscription.

What each vendor's account allows for the main agent (OpenCode providers page and vendor
terms, checked 2026-11-15; Magnolia has not been run end to end on every row):

| Vendor | Main agent through OpenCode | Example model ID |
|---|---|---|
| OpenAI | ChatGPT Plus/Pro login, or an API key | `openai/<model>` |
| Z.ai | GLM Coding Plan (`zai-coding-plan` provider), or a pay-as-you-go key (`zai`) | `zai-coding-plan/glm-5.3` |
| Mistral | API key created in Mistral Studio; usage draws on the account's plan, which is shared across Vibe, Studio and the API | `mistral/mistral-large-latest` |
| Anthropic | API key from the Claude Console only. Anthropic does not permit Claude Pro/Max subscription logins in third-party tools, and OpenCode removed its bundled login plugins in 1.3.0 | `anthropic/<model>` |
| DeepSeek, Kimi, OpenRouter | API key (Kimi: Kimi-for-Coding plan login) | `deepseek/deepseek-flash` |

A campaign reviewer must come from another model family than the worker
(`campaign_runner/reviewers.py`), so a single-vendor setup needs an `alternate_model`
from a second vendor.

The memory client implements seven provider routes:

| Provider argument | Credential variable | Endpoint override | Default model |
|---|---|---|---|
| `deepseek` | `DEEPSEEK_API_KEY` | `DEEPSEEK_BASE_URL` | `deepseek-flash` |
| `anthropic` | `ANTHROPIC_API_KEY` | No dedicated override in this client | `claude-haiku-4-5-20251001` |
| `openai` | `OPENAI_API_KEY` | `OPENAI_BASE_URL` | `gpt-4o-mini` |
| `kimi` | `KIMI_PLAN_MAGNOLIA_API_KEY` or `KIMI_API_KEY` | `KIMI_BASE_URL` | `k3` |
| `openrouter` | `OPENROUTER_API_KEY` | `OPENROUTER_BASE_URL` | `deepseek/deepseek-v4.1-flash` |
| `mistral` | `MISTRAL_API_KEY` | `MISTRAL_BASE_URL` | `mistral-small-latest` |
| `zai` | `ZHIPU_API_KEY` or `ZAI_API_KEY` | `ZAI_BASE_URL` | `glm-5.3-flash` |

The provider follows from the model name (`mistral-*`, `devstral-*` and the other Mistral
families → `mistral`; `glm-*` → `zai`; `vendor/model` → `openrouter`), or from
`--provider`. Z.ai defaults to the pay-as-you-go endpoint. A GLM Coding Plan key needs
`ZAI_BASE_URL=https://api.z.ai/api/coding/paas/v4`; check the plan's terms before pointing
background work at it. The Mistral and Z.ai routes are covered by unit tests with a
simulated endpoint; no live call has been made through them yet.

Kimi uses its coding endpoint and Anthropic-style messages. Another OpenAI-compatible
service may work through `--provider openai` and `OPENAI_BASE_URL`, but must pass the
real probe. Compatibility with every local or hosted server is not established.
The routes are defined in
[`llm.py`](../opencode_cc_mem/mcp-servers/compchem-memory/src/compchem_memory/llm.py).

Supply the chosen credential through your local environment or secret manager before
launch. Keep keys out of the tracked template, prompts and notebook. OpenCode login
does not automatically configure the Python client, and background calls may have
separate billing. Setup performs real model calls.

```bash
./opencode_cc_mem/softwares/bin/magnolia setup onboarding_demo
```

The current launcher requires a project name even with `setup`. Accept the scaffold
prompt, but press Enter when asked for a goal. Scaffolding happens before model setup;
a nonempty goal can trigger an extra call using ambient credentials/defaults rather
than the model you are about to select. Fill the goal after configuration. Setup opens
OpenCode afterwards.

When deliberately testing a feature branch, apply the
[non-master override](#5-locate-and-reopen-the-first-project) to this setup invocation too.

Setup asks for the main model and verifies an explicitly entered ID, then probes the
memory model. Leaving the main field empty keeps OpenCode's default without testing
it. The current memory default is `deepseek-flash`; choose another model if appropriate.
A failed memory probe leaves memory disabled. You can converse in that state, but it
is not a working persistent-memory setup.

Inspect the saved selection in another terminal, from the repository root:

```bash
./opencode_cc_mem/softwares/bin/magnolia memory status
```

To change only the background model (replace this example ID with your provider's ID):

```bash
./opencode_cc_mem/softwares/bin/magnolia memory set deepseek-flash --provider deepseek
```

This writes the selection only after a successful call. Restart the client and any
separately managed processes after changing their model environment.

## 5. Locate and reopen the first project

If setup already opened `onboarding_demo`, keep that session for step 6. To return
to the project after quitting, launch without `setup`:

```bash
./opencode_cc_mem/softwares/bin/magnolia onboarding_demo
```

For a new project name, the launcher asks to scaffold it and creates
`opencode_cc_mem/projects/onboarding_demo/.magnolia/`, its subdirectories and `GOAL.md`,
renders the configuration, starts the tools daemon and opens OpenCode. For this demo,
edit `.magnolia/GOAL.md` to state “Verify that a reviewed learning survives a restart.”
For later projects, the scaffold's optional goal expansion uses ambient model settings;
leave it blank and edit the file if you need to choose the model first.

The launcher normally requires the code checkout to be on `master`. To deliberately
test a reviewed feature branch, use the existing override for that invocation:

```bash
MAGNOLIA_ALLOW_NONMASTER=1 ./opencode_cc_mem/softwares/bin/magnolia onboarding_demo
```

Do not switch or reset a working tree merely to silence the branch check. For a real
project, create `projects/<name>/raw_input/` for inputs and keep each calculation under
`runs/YYYY-MM-DD_description/` within that project. OpenCode starts in `opencode_cc_mem/`,
so give the agent the project path explicitly.

### Configuration that persists

| File | Purpose | How to change it |
|---|---|---|
| `opencode_cc_mem/.magnolia/llm-setup.json` | Local model selections and memory-enabled flag | Setup or `magnolia memory set`; ignored by Git |
| `opencode_cc_mem/opencode.json.template` | MCP connections, plugins, instruction paths and permissions | Review an intentional configuration change |
| `opencode_cc_mem/projects/<name>/opencode.json` | Generated per-project client configuration | Inspect; edits are overwritten on launch |
| `projects/<name>/.magnolia/GOAL.md` | Project purpose and criteria | Review and edit with the project |

The template enables optional Perspicacité at `localhost:8000/mcp`. If you do not run
it, set that server's `enabled` field to `false` in your template and review the diff.
Also review `permission.external_directory`: inherited paths are not a portable
access policy for your machine. Keep personal paths and keys out of shared config.
The launcher uses one generated config and active-project marker per checkout;
use one project session at a time.

## 6. Verify a complete first session

In another terminal, from the repository root:

```bash
MAGNOLIA_OPENCODE_V2=1 MAGNOLIA_PROJECT_DIR=projects/onboarding_demo \
  ./opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh status
(cd opencode_cc_mem/projects/onboarding_demo && opencode mcp list)
```

*(Run `./opencode_cc_mem/softwares/bin/magnolia --print-env onboarding_demo` to see the
resolved OpenCode binary, config path and per-project tools URL.)*

The first checks a supervisor; the second checks client connections
([OpenCode MCP docs](https://opencode.ai/docs/mcp-servers/)). Neither alone proves a
successful tool invocation. In the conversation, ask:

> In `projects/onboarding_demo`, retrieve context for this installation check. Use
> Magnolia's recorded shell tool to run `printf 'capture works\n'`, with its working
> directory set to that project. Show the exit status and the session file containing
> the event. Do not install scientific software or submit jobs.

Then exercise reviewed memory:

> Record a learning titled “Onboarding output convention”: this demo writes checked
> results under `runs/`, and this convention applies to this demo only. Show me the
> staging entry and its identifier before confirming it.

After checking it, request confirmation of that exact entry with `memory_confirm`.
Quit normally, reopen `magnolia onboarding_demo`, and ask:

> Retrieve the onboarding output convention, identify its source entry and explain
> its scope. Do not infer it from this message or create a new entry.

| Check | Evidence |
|---|---|
| Memory and execution connections | Successful `memory_get_context` and `run_shell` calls |
| Recorded execution | Command/result events in this project's `.magnolia/sessions/` |
| Explicit learning | Proposed Markdown under `.magnolia/staging/` |
| Confirmed learning | That entry under `.magnolia/entries/` |
| Continuity | New-session retrieval identifies the entry and its limited scope |

Tools may carry a client/server prefix. `memory_confirm` moves staging into project
memory; elevation into shared `rules/` is a separate review/apply operation. No rule
promotion is needed for this exercise. A missing event or memory is a failed check
even if the assistant produces a plausible answer.

## 7. Troubleshooting

| Symptom | Check and next action |
|---|---|
| Python import fails | Repeat both installs in the same `.venv`; record Python/package versions |
| Tools or plugins missing after running bare `opencode` | Launch via `./opencode_cc_mem/softwares/bin/magnolia <project>` so the per-project `opencode.json`, plugin markers and `compchem-tools` daemon are started |
| `magnolia-run` timestamp arithmetic fails on macOS | Install GNU `coreutils` with unprefixed `date` on `PATH` (see step 1) |
| Main model works, memory does not | Check the separate key/model route and `magnolia memory status`; rerun its probe |
| Memory tools absent | Inspect generated `projects/<name>/opencode.json` (`mcp.servers.compchem-memory.disabled` in v2, `mcp.compchem-memory.enabled` in v1); restart after successful setup |
| Execution tools absent | Run `magnolia --print-env <project>`, check daemon status for that project's port, and inspect `opencode_cc_mem/logs/compchem-tools-http.log` |
| Daemon says UP but calls fail | Status checks the supervisor, not an MCP round trip; inspect its log and port ownership (base `8201` in v2, `8001` on `master` v1) |
| Shell wrapper missing | Service `PATH` needs this checkout's `.venv/bin` and `opencode_cc_mem/softwares/bin` |
| Records in the wrong notebook | Pass absolute `project_dir`; for shell, also set `cwd` to that project; restart for another project |
| `project_switch_blocked` | Start a new session for the intended project rather than retrying the write |
| Long command times out | `run_shell` defaults to 90 s and caps foreground work at 110 s; use `background=true` or a scheduler job and track completion |
| Missing notes or retrieval | Check capture and model errors separately; follow the [hook diagnostics](harness-adaptation.md#diagnose-opencode-hooks) |
| Changes to `opencode.json` disappear | Edit the persistent source described in step 5 |
| Scientific tool fails | Its underlying executable/environment may still need installing; follow its skill |

Do not restart a shared daemon during another person's run. Report the code revision,
OpenCode/Python versions, failing command, expected/actual result and a small redacted
log excerpt. Avoid uploading a whole notebook.

## 8. Record, update and back up

Record the working installation with the project, alongside scientific software versions:

```bash
git rev-parse HEAD
opencode --version
.venv/bin/python3 --version
.venv/bin/python3 -m pip freeze
```

Requirements have lower bounds, not a complete lockfile. The supported OpenCode v2
version is 2.3.0 (step 1); an OpenCode installed through npm is not pinned.
Record the working combination. Before updating, preserve local changes, back up the
project and review upstream changes. Reinstall both editable packages and repeat step 6.
Rolling back source does not roll back packages, client versions or project data.

The main repository does not back up ignored research data. The Git history inside
`.magnolia/` covers staged/confirmed entries, not all notebook files or run outputs.
Back up the **whole project**, including `.magnolia/`, inputs and runs, to a destination
approved for that research. Keep machine credentials separate.

Continue with [worked use cases](use-cases.md#two-worked-continuity-examples),
[domain adaptation](domain-adaptation.md), [memory](memory.md) or [cluster setup](hpc.md).

## 9. MCP skills (opt-in, experimental)

OpenCode treats MCP skills as beta. Magnolia's default stays at OpenCode 2.3.0.
To opt in, select OpenCode 2.4.4 or newer with `MAGNOLIA_OPENCODE_V2_BIN` and
launch with `MAGNOLIA_MCP_SKILLS=1 magnolia PROJECT`. Magnolia adds
`mcp_skills` to the launch flags and records it in the OpenCode service's flags.
Recording it stops a running service, which every project shares, so a launch refuses
to do that: run `MAGNOLIA_MCP_SKILLS=1 magnolia service restart` once, when no other
project is at work, then launch.

Put the servers for a project in its local `.magnolia/mcp-skills.json`. Magnolia
merges them on each opted-in launch and keeps the template's entries on name collisions.

```json
{
  "servers": {
    "collegium": {
      "type": "local",
      "command": ["collegium", "mcp", "serve", "--profile", "default", "--skills-project", "PROJECT"],
      "enabled": true
    }
  }
}
```

Run `MAGNOLIA_MCP_SKILLS=1 magnolia doctor PROJECT` to check the OpenCode version,
the recorded flag, the running service's flag on Linux, and the project's MCP
connections and skill listings.

Unset `MAGNOLIA_MCP_SKILLS` to make Magnolia ignore the side file. The flag stays
recorded in the OpenCode service until you run `magnolia service mcp-skills off`,
which turns off only `mcp_skills` and keeps the other flags. Changing the flags
stops the service for every project, so the command refuses while the service
runs unless you pass `--restart`. `magnolia doctor` warns while the switch is off
and the service still has the flag enabled.

A withdrawn skill stays loadable until its server reconnects or the OpenCode service
restarts. Use `magnolia service mcp-reconnect collegium --project <dir>` to refresh
only that server for that project; `<dir>` is the project's directory
(`opencode_cc_mem/projects/PROJECT`), not its name. The command works with the switch
off, and never reloads the whole service. Magnolia treats text from MCP skills as
untrusted data. [MCP skills rule](../opencode_cc_mem/rules/mcp-skills.md)
