#!/usr/bin/env bash
# install-magnolia-desktop.sh — Milestone D5 idempotent installer for Magnolia Desktop.
#
# Installs/verifies:
#   1. Node.js (>= 18), npm, Python 3 (+ router_runner.front availability check)
#   2. Pinned OpenCode v2.3.0 CLI at ~/.local/share/magnolia-v2/bin/opencode
#      (isolated from any v1 `opencode` binary; supports offline --opencode-tarball)
#   3. Builds opencode_cc_mem/desktop_plugin (dist/index.js + dist/gui-experimental.cjs)
#      and verifies vendored 3Dmol asset (zero CDN dependency)
#   4. Installs ~/.local/bin/magnolia-desktop launcher symlink and (on Linux) XDG
#      Magnolia Desktop application entry
#   5. Initializes isolated v2 serve config + state dir (and syncs Windows OpenCode
#      Desktop %USERPROFILE%\.config\opencode\opencode.json on WSL2 unless disabled)
set -euo pipefail

resolve_self_dir() {
  local src="${BASH_SOURCE[0]}"
  while [ -L "$src" ]; do
    local dir target
    dir="$(cd -P "$(dirname "$src")" && pwd)"
    target="$(readlink "$src")"
    case "$target" in
      /*) src="$target" ;;
      *)  src="$dir/$target" ;;
    esac
  done
  cd -P "$(dirname "$src")" && pwd
}

SCRIPT_DIR="$(resolve_self_dir)"
PLUGIN_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
SELF_REPO_ROOT="$(cd "$PLUGIN_DIR/../.." && pwd)"

REPO_ROOT="${MAGNOLIA_REPO_ROOT:-$SELF_REPO_ROOT}"
PYTHON_BIN="${MAGNOLIA_PYTHON:-}"
PYTHON_EXPLICIT=0
[ -n "$PYTHON_BIN" ] && PYTHON_EXPLICIT=1
PROJECT="${MAGNOLIA_DESKTOP_PROJECT:-front}"
OPENCODE_BIN="${OPENCODE_BIN:-${MAGNOLIA_OPENCODE_V2_BIN:-$HOME/.local/share/magnolia-v2/bin/opencode}}"
OPENCODE_VERSION="2.3.0"
OPENCODE_TARBALL=""
SKIP_OPENCODE=0
NO_BUILD=0
REINSTALL_NPM=0
BIN_DIR="${MAGNOLIA_BIN_DIR:-$HOME/.local/bin}"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
DESKTOP_ENTRY="auto"
WIN_SYNC="auto"
ALLOW_NONMASTER="${MAGNOLIA_ALLOW_NONMASTER:-0}"
CHECK_ONLY=0
DRY_RUN=0
STATE_DIR="${MAGNOLIA_DESKTOP_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/magnolia-desktop}"
DB_PATH="${OPENCODE_DB:-$HOME/.local/share/opencode/opencode-v2.db}"

usage() {
  cat <<'EOF'
Usage: install-magnolia-desktop.sh [options]

Idempotent installer and preflight checker for Magnolia Desktop (OpenCode v2.3.0+).

Options:
  --repo-root <path>        Magnolia repository root (default: tree containing desktop_plugin)
  --python <path>           Python interpreter with router_runner & PyYAML (default: <repo>/.venv/bin/python3)
  --project <name>          Default workspace project lane (default: front)
  --opencode-bin <path>     Target path for pinned OpenCode v2.3.0 CLI
                            (default: ~/.local/share/magnolia-v2/bin/opencode)
  --opencode-tarball <path> Install pinned OpenCode v2.3.0 binary from a local .tar.gz / .tgz archive
  --skip-opencode           Do not fail if pinned OpenCode v2.3.0 binary is missing
  --no-build                Skip npm install / npm run build (require existing dist/gui-experimental.cjs)
  --reinstall               Force clean npm ci (sets ELECTRON_SKIP_BINARY_DOWNLOAD=1)
  --bin-dir <path>          Directory for magnolia-desktop symlink (default: ~/.local/bin)
  --applications-dir <path> XDG applications directory for Linux desktop entry
  --desktop-entry           Always install Linux .desktop application shortcut
  --no-desktop-entry        Do not create Linux .desktop application shortcut
  --sync-win-config         On WSL2, merge magnolia.desktop into Windows %USERPROFILE%\.config\opencode\opencode.json
  --no-win-sync             Skip Windows opencode.json sync even on WSL2
  --state-dir <path>        Magnolia Desktop state directory (default: ~/.local/state/magnolia-desktop)
  --db <path>               Isolated v2 SQLite path (default: ~/.local/share/opencode/opencode-v2.db)
  --allow-nonmaster         Allow setup against a non-master Magnolia git branch
  --check                   Read-only preflight audit (exits non-zero if prerequisites or build are missing)
  --dry-run                 Print resolved paths and planned actions without modifying disk
  -h, --help                Show this help
EOF
}

log()  { printf '\033[36m[magnolia-install]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[magnolia-install]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31m[magnolia-install] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

is_wsl() {
  # Real WSL signal only: a Docker container on WSL2 sees the host kernel
  # ("microsoft") in /proc/version but has no Windows side. Do not require
  # cmd.exe on PATH (systemd user services and appendWindowsPath=false leave
  # it out); the Windows-only branches guard cmd.exe themselves.
  [ -n "${WSL_DISTRO_NAME:-}" ] || [ -n "${WSL_INTEROP:-}" ] \
    || [ -e /proc/sys/fs/binfmt_misc/WSLInterop ] \
    || [ -e /proc/sys/fs/binfmt_misc/WSLInterop-late ]
}

while [ $# -gt 0 ]; do
  case "$1" in
    --repo-root)        shift; [ $# -gt 0 ] || die "--repo-root requires a value"; REPO_ROOT="$1" ;;
    --python)           shift; [ $# -gt 0 ] || die "--python requires a value"; PYTHON_BIN="$1"; PYTHON_EXPLICIT=1 ;;
    --project)          shift; [ $# -gt 0 ] || die "--project requires a value"; PROJECT="$1" ;;
    --opencode-bin)     shift; [ $# -gt 0 ] || die "--opencode-bin requires a value"; OPENCODE_BIN="$1" ;;
    --opencode-tarball) shift; [ $# -gt 0 ] || die "--opencode-tarball requires a value"; OPENCODE_TARBALL="$1" ;;
    --skip-opencode)    SKIP_OPENCODE=1 ;;
    --no-build)         NO_BUILD=1 ;;
    --reinstall)        REINSTALL_NPM=1 ;;
    --bin-dir)          shift; [ $# -gt 0 ] || die "--bin-dir requires a value"; BIN_DIR="$1" ;;
    --applications-dir) shift; [ $# -gt 0 ] || die "--applications-dir requires a value"; APPS_DIR="$1" ;;
    --desktop-entry)    DESKTOP_ENTRY="1" ;;
    --no-desktop-entry) DESKTOP_ENTRY="0" ;;
    --sync-win-config)  WIN_SYNC="1" ;;
    --no-win-sync)      WIN_SYNC="0" ;;
    --state-dir)        shift; [ $# -gt 0 ] || die "--state-dir requires a value"; STATE_DIR="$1" ;;
    --db)               shift; [ $# -gt 0 ] || die "--db requires a value"; DB_PATH="$1" ;;
    --allow-nonmaster)  ALLOW_NONMASTER=1 ;;
    --check)            CHECK_ONLY=1 ;;
    --dry-run)          DRY_RUN=1 ;;
    -h|--help)          usage; exit 0 ;;
    *)                  die "unknown option: $1 (see --help)" ;;
  esac
  shift
done

if [ -z "$PROJECT" ] || [ "$PROJECT" = "." ] || [ "$PROJECT" = ".." ] || ! [[ "$PROJECT" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
  die "invalid --project '$PROJECT' (expected [A-Za-z0-9][A-Za-z0-9._-]*)"
fi

REPO_ROOT="$(cd "$REPO_ROOT" 2>/dev/null && pwd)" || die "repo root does not exist: $REPO_ROOT"

if [ -z "$PYTHON_BIN" ]; then
  if [ -x "$REPO_ROOT/.venv/bin/python3" ]; then
    PYTHON_BIN="$REPO_ROOT/.venv/bin/python3"
  elif [ -x "$SELF_REPO_ROOT/.venv/bin/python3" ]; then
    PYTHON_BIN="$SELF_REPO_ROOT/.venv/bin/python3"
  else
    PYTHON_BIN="$(command -v python3 || true)"
  fi
fi
if [ -n "$PYTHON_BIN" ] && [ "${PYTHON_BIN#*/}" = "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v "$PYTHON_BIN" 2>/dev/null || echo "$PYTHON_BIN")"
fi

if [ -n "$PYTHON_BIN" ] && [ -x "$PYTHON_BIN" ]; then
  OPENCODE_BIN="$("$PYTHON_BIN" -c 'import os, sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$OPENCODE_BIN")"
  BIN_DIR="$("$PYTHON_BIN" -c 'import os, sys; print(os.path.abspath(os.path.expanduser(sys.argv[1])))' "$BIN_DIR")"
elif [ "${OPENCODE_BIN#/}" = "$OPENCODE_BIN" ]; then
  OPENCODE_BIN="$PWD/$OPENCODE_BIN"
fi

LAUNCHER_SRC="$SELF_REPO_ROOT/opencode_cc_mem/softwares/bin/magnolia-desktop"
if [ -x "$REPO_ROOT/opencode_cc_mem/softwares/bin/magnolia-desktop" ]; then
  LAUNCHER_SRC="$REPO_ROOT/opencode_cc_mem/softwares/bin/magnolia-desktop"
fi

if [ "$WIN_SYNC" = "auto" ]; then
  if is_wsl; then
    WIN_SYNC="1"
  else
    WIN_SYNC="0"
  fi
fi

if [ "$DESKTOP_ENTRY" = "auto" ]; then
  if is_wsl; then
    DESKTOP_ENTRY="0"
  else
    DESKTOP_ENTRY="1"
  fi
fi

check_failures=0
record_issue() {
  warn "$1"
  check_failures=$((check_failures + 1))
}

log "checking prerequisites..."
if ! command -v node >/dev/null 2>&1; then
  record_issue "node not found on PATH (Node.js >= 18 required to build desktop_plugin)"
else
  NODE_MAJOR="$(node -p 'Number(process.versions.node.split(".")[0])' 2>/dev/null || echo 0)"
  if [ "${NODE_MAJOR:-0}" -lt 18 ]; then
    record_issue "Node.js >= 18 required (found $(node -v 2>/dev/null || echo unknown))"
  fi
fi
if [ "$NO_BUILD" != "1" ] && ! command -v npm >/dev/null 2>&1; then
  record_issue "npm not found on PATH"
fi

if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
  record_issue "Python 3 interpreter not found/executable: ${PYTHON_BIN:-unset}"
else
  if ! PYTHONPATH="$REPO_ROOT/opencode_cc_mem${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON_BIN" -c "import router_runner.front, yaml" >/dev/null 2>&1; then
    record_issue "Python interpreter ($PYTHON_BIN) cannot import router_runner.front or PyYAML from $REPO_ROOT/opencode_cc_mem"
  fi
fi

[ -x "$LAUNCHER_SRC" ] || record_issue "launcher not executable: $LAUNCHER_SRC"
[ -f "$PLUGIN_DIR/assets/3Dmol-min.js" ] || record_issue "vendored 3Dmol asset missing at $PLUGIN_DIR/assets/3Dmol-min.js"

if [ -n "$OPENCODE_TARBALL" ] && [ ! -f "$OPENCODE_TARBALL" ]; then
  record_issue "opencode tarball not found: $OPENCODE_TARBALL"
fi

check_opencode_binary() {
  local bin_path="$1" label="$2"
  local actual_ver
  actual_ver="$("$bin_path" --version 2>/dev/null | head -n 1 || true)"
  if [[ "$actual_ver" =~ (^|[[:space:]])v?${OPENCODE_VERSION}([^0-9]|$) ]]; then
    log "${label} OK: $bin_path ($actual_ver)"
    return 0
  fi
  if [ "$label" = "opencode tarball binary" ]; then
    record_issue "tarball binary at $OPENCODE_TARBALL reports '${actual_ver:-unknown}', expected pinned v${OPENCODE_VERSION}"
    return 1
  fi
  if [[ "$actual_ver" =~ (^|[[:space:]])v?2\. ]]; then
    warn "opencode binary at $bin_path reports '$actual_ver' (expected pinned ${OPENCODE_VERSION})"
    return 0
  fi
  record_issue "opencode binary at $bin_path reports '${actual_ver:-unknown}', expected v${OPENCODE_VERSION}"
  return 1
}

if [ "$SKIP_OPENCODE" != "1" ]; then
  if [ -n "$OPENCODE_TARBALL" ] && [ "$CHECK_ONLY" != "1" ]; then
    # Dry-run or install with tarball: defer extraction until all prerequisites pass.
    :
  elif [ ! -x "$OPENCODE_BIN" ]; then
    record_issue "pinned OpenCode v${OPENCODE_VERSION} binary missing at $OPENCODE_BIN; download opencode v${OPENCODE_VERSION} from https://github.com/sst/opencode/releases/tag/v${OPENCODE_VERSION} and re-run with --opencode-tarball <archive> (or set OPENCODE_BIN)"
  else
    check_opencode_binary "$OPENCODE_BIN" "opencode binary" || true
  fi
fi

if [ "$CHECK_ONLY" = "1" ]; then
  [ -f "$PLUGIN_DIR/dist/index.js" ] || record_issue "server entrypoint missing: $PLUGIN_DIR/dist/index.js (run installer without --check)"
  [ -f "$PLUGIN_DIR/dist/gui-experimental.cjs" ] || record_issue "GUI bundle missing: $PLUGIN_DIR/dist/gui-experimental.cjs (run installer without --check)"
  [ -x "$BIN_DIR/magnolia-desktop" ] || warn "launcher symlink not yet installed at $BIN_DIR/magnolia-desktop"
  if [ "$check_failures" -gt 0 ]; then
    die "preflight check failed with $check_failures error(s)"
  fi
  log "preflight check PASSED (plugin=$PLUGIN_DIR, repo=$REPO_ROOT, project=$PROJECT)"
  exit 0
fi

if [ "$check_failures" -gt 0 ]; then
  die "aborting before install due to $check_failures prerequisite error(s)"
fi

if [ "$DRY_RUN" = "1" ]; then
  log "dry-run summary (no files written):"
  printf '  repo_root:         %s\n' "$REPO_ROOT"
  printf '  plugin_dir:        %s\n' "$PLUGIN_DIR"
  printf '  python_bin:        %s\n' "$PYTHON_BIN"
  printf '  project:           %s\n' "$PROJECT"
  printf '  opencode_bin:      %s\n' "$OPENCODE_BIN"
  [ -n "$OPENCODE_TARBALL" ] && printf '  opencode_tarball:  %s\n' "$OPENCODE_TARBALL"
  printf '  launcher_link:     %s/magnolia-desktop -> %s\n' "$BIN_DIR" "$LAUNCHER_SRC"
  printf '  desktop_entry:     %s (%s/magnolia-desktop.desktop)\n' "$DESKTOP_ENTRY" "$APPS_DIR"
  printf '  sync_win_config:   %s\n' "$WIN_SYNC"
  printf '  state_dir:         %s\n' "$STATE_DIR"
  printf '  db_path:           %s\n' "$DB_PATH"
  cfg_args=(--repo-root "$REPO_ROOT" --plugin-dir "$PLUGIN_DIR" --python "$PYTHON_BIN" --project "$PROJECT" --state-dir "$STATE_DIR" --db "$DB_PATH" --dry-run)
  [ "$ALLOW_NONMASTER" = "1" ] && cfg_args+=(--allow-nonmaster)
  exec "$LAUNCHER_SRC" "${cfg_args[@]}"
fi

if [ "$SKIP_OPENCODE" != "1" ] && [ -n "$OPENCODE_TARBALL" ]; then
  target_store="$(dirname "$(dirname "$OPENCODE_BIN")")/opencode-${OPENCODE_VERSION}"
  tmp_extract="$(mktemp -d)"
  trap 'rm -rf "$tmp_extract"' EXIT
  log "validating pinned opencode $OPENCODE_VERSION archive $OPENCODE_TARBALL..."
  tar -xzf "$OPENCODE_TARBALL" -C "$tmp_extract"
  found_bin="$(find "$tmp_extract" -maxdepth 4 -type f -name opencode | head -n 1 || true)"
  [ -n "$found_bin" ] || die "no 'opencode' executable found inside archive $OPENCODE_TARBALL"
  chmod 0755 "$found_bin"
  if ! check_opencode_binary "$found_bin" "opencode tarball binary"; then
    die "aborting before modifying $OPENCODE_BIN"
  fi
  mkdir -p "$target_store" "$(dirname "$OPENCODE_BIN")"
  install -m 0755 "$found_bin" "$target_store/opencode"
  ln -sfn "$target_store/opencode" "$OPENCODE_BIN"
  rm -rf "$tmp_extract"
  trap - EXIT
fi

if [ "$NO_BUILD" = "1" ]; then
  [ -f "$PLUGIN_DIR/dist/index.js" ] || die "--no-build specified, but $PLUGIN_DIR/dist/index.js is missing"
  [ -f "$PLUGIN_DIR/dist/gui-experimental.cjs" ] || die "--no-build specified, but $PLUGIN_DIR/dist/gui-experimental.cjs is missing"
  log "skipping npm build (--no-build); existing bundles verified."
else
  log "building desktop plugin in $PLUGIN_DIR..."
  (
    cd "$PLUGIN_DIR"
    if [ "$REINSTALL_NPM" = "1" ] || [ ! -d "$PLUGIN_DIR/node_modules" ]; then
      ELECTRON_SKIP_BINARY_DOWNLOAD=1 npm ci
    fi
    npm run build
  )
fi

mkdir -p "$BIN_DIR"
ln -sfn "$LAUNCHER_SRC" "$BIN_DIR/magnolia-desktop"
log "installed launcher symlink: $BIN_DIR/magnolia-desktop -> $LAUNCHER_SRC"

if [ "$DESKTOP_ENTRY" = "1" ]; then
  mkdir -p "$APPS_DIR"
  DESKTOP_FILE="$APPS_DIR/magnolia-desktop.desktop"
  "$PYTHON_BIN" - "$DESKTOP_FILE" "$BIN_DIR/magnolia-desktop" "$REPO_ROOT" "$PLUGIN_DIR" "$PYTHON_BIN" "$PYTHON_EXPLICIT" "$PROJECT" "$ALLOW_NONMASTER" <<'PY'
import pathlib, sys
out, launcher, repo_root, plugin_dir, python_bin, py_explicit, project, allow_nonmaster = sys.argv[1:9]
def q(s):
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'
exec_parts = [q(launcher), "--repo-root", q(repo_root), "--project", q(project)]
if plugin_dir != str(pathlib.Path(repo_root) / "opencode_cc_mem" / "desktop_plugin"):
    exec_parts.extend(["--plugin-dir", q(plugin_dir)])
if py_explicit == "1":
    exec_parts.extend(["--python", q(python_bin)])
if allow_nonmaster == "1":
    exec_parts.append("--allow-nonmaster")
content = "\n".join([
    "[Desktop Entry]",
    "Type=Application",
    "Version=1.0",
    "Name=Magnolia Desktop",
    "GenericName=Computational Chemistry Assistant",
    "Comment=Launch Project Magnolia Front Desk with OpenCode Desktop",
    f"Exec={' '.join(exec_parts)}",
    "Terminal=false",
    "Categories=Science;Education;",
]) + "\n"
pathlib.Path(out).write_text(content, encoding="utf-8")
PY
  chmod 0644 "$DESKTOP_FILE"
  log "installed Linux application shortcut: $DESKTOP_FILE"
fi

cfg_args=(
  --repo-root "$REPO_ROOT"
  --plugin-dir "$PLUGIN_DIR"
  --python "$PYTHON_BIN"
  --project "$PROJECT"
  --state-dir "$STATE_DIR"
  --db "$DB_PATH"
  --configure-only
)
[ "$ALLOW_NONMASTER" = "1" ] && cfg_args+=(--allow-nonmaster)
[ "$WIN_SYNC" = "1" ] && cfg_args+=(--sync-win-config)
"$LAUNCHER_SRC" "${cfg_args[@]}"

NEXT_FLAGS="--repo-root \"$REPO_ROOT\" --project \"$PROJECT\""
if [ "$PLUGIN_DIR" != "$REPO_ROOT/opencode_cc_mem/desktop_plugin" ]; then
  NEXT_FLAGS="$NEXT_FLAGS --plugin-dir \"$PLUGIN_DIR\""
fi
if [ "$PYTHON_EXPLICIT" = "1" ]; then
  NEXT_FLAGS="$NEXT_FLAGS --python \"$PYTHON_BIN\""
fi
if [ "$ALLOW_NONMASTER" = "1" ]; then
  NEXT_FLAGS="$NEXT_FLAGS --allow-nonmaster"
fi

printf '\n'
log "Magnolia Desktop installation complete!"
if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
  warn "add $BIN_DIR to PATH (e.g. export PATH=\"$BIN_DIR:\$PATH\")"
fi
if is_wsl; then
  printf '  Next (WSL2 + Windows OpenCode Desktop):\n'
  printf '    1. Start server in WSL: magnolia-desktop %s\n' "$NEXT_FLAGS"
  printf '    2. Open OpenCode Desktop on Windows and connect to http://127.0.0.1:4096\n'
  printf '    3. Check plugin UI in an active session: Front Desk badge, HealthDots strip, and Magnolia Watch panel.\n'
else
  printf '  Next (Linux Desktop):\n'
  printf '    Run: magnolia-desktop %s\n' "$NEXT_FLAGS"
  printf '    Or launch "Magnolia Desktop" from your application menu.\n'
fi
