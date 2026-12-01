#!/usr/bin/env bash
# One-command installer for Project Magnolia (Linux & macOS).
#
# Idempotent and safe: creates a repo-local .venv, installs compchem-tools and
# compchem-memory, verifies imports against a disposable temp directory, and
# optionally links `magnolia` into ~/.local/bin. Never edits shell rc files or
# downloads third-party binaries silently.
#
# Usage:
#   ./install.sh [--link | --no-link] [--python /path/to/python3] [--skip-pip]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
OS="$(uname -s 2>/dev/null || echo Unknown)"
LINK_MODE="ask"   # ask | yes | no
USER_PYTHON=""
SKIP_PIP=0

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

Set up Project Magnolia in one step:
  1. Check prerequisites (Python 3.11+, git, curl, OpenCode)
  2. Create .venv and install compchem-tools + compchem-memory
  3. Verify imports cleanly
  4. Optionally link `magnolia` into ~/.local/bin

Options:
  --link             Symlink ~/.local/bin/magnolia without prompting
  --no-link          Do not symlink ~/.local/bin/magnolia
  --python PATH      Use a specific Python 3.11+ interpreter
  --skip-pip         Skip pip install (verify existing .venv only)
  -h, --help         Show this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --link)     LINK_MODE="yes"; shift ;;
        --no-link)  LINK_MODE="no"; shift ;;
        --python)
            [ $# -ge 2 ] || { echo "error: --python requires a path" >&2; exit 2; }
            USER_PYTHON="$2"; shift 2 ;;
        --skip-pip) SKIP_PIP=1; shift ;;
        -h|--help)  usage; exit 0 ;;
        *) echo "error: unknown option '$1'" >&2; usage >&2; exit 2 ;;
    esac
done

ok()   { printf '  [OK]   %s\n' "$1"; }
warn() { printf '  [WARN] %s\n' "$1"; }
fail() { printf '  [FAIL] %s\n' "$1" >&2; }

echo "=== Project Magnolia installer ==="
echo "  repo: $ROOT"
echo

# ---- 1. Prerequisites -------------------------------------------------------
echo "1. Checking prerequisites…"

missing_fatal=0
for tool in git curl; do
    if command -v "$tool" >/dev/null 2>&1; then
        ok "$tool ($(command -v "$tool"))"
    else
        fail "$tool not found"
        missing_fatal=1
    fi
done

_python_is_311_plus() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

PYTHON_BIN=""
if [ -n "$USER_PYTHON" ]; then
    if [ -x "$USER_PYTHON" ] && _python_is_311_plus "$USER_PYTHON"; then
        PYTHON_BIN="$USER_PYTHON"
    else
        fail "--python '$USER_PYTHON' is missing or older than Python 3.11"
        exit 1
    fi
else
    for cand in python3 python3.13 python3.12 python3.11 \
                /opt/homebrew/bin/python3 /usr/local/bin/python3; do
        resolved="$(command -v "$cand" 2>/dev/null || true)"
        [ -z "$resolved" ] && [ -x "$cand" ] && resolved="$cand"
        if [ -n "$resolved" ] && _python_is_311_plus "$resolved"; then
            PYTHON_BIN="$resolved"
            break
        fi
    done
fi

if [ -n "$PYTHON_BIN" ]; then
    py_ver="$("$PYTHON_BIN" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
    ok "Python $py_ver ($PYTHON_BIN)"
else
    fail "Python 3.11+ not found"
    if [ "$OS" = "Darwin" ]; then
        echo "         Install on macOS: brew install python@3.12" >&2
    else
        echo "         Install on Ubuntu/Debian: sudo apt update && sudo apt install -y python3 python3-venv python3-pip" >&2
    fi
    missing_fatal=1
fi

if [ "$missing_fatal" -ne 0 ]; then
    echo
    echo "Please install the missing prerequisite(s) above and re-run ./install.sh." >&2
    exit 1
fi

OPENCODE_STATUS="missing"
OPENCODE_FOUND=""
OPENCODE_VER=""
if [ -n "${MAGNOLIA_OPENCODE_V2_BIN:-}" ] && [ -x "$MAGNOLIA_OPENCODE_V2_BIN" ]; then
    OPENCODE_FOUND="$MAGNOLIA_OPENCODE_V2_BIN"
elif [ -x "$HOME/.local/share/magnolia-v2/bin/opencode" ]; then
    OPENCODE_FOUND="$HOME/.local/share/magnolia-v2/bin/opencode"
elif command -v opencode >/dev/null 2>&1; then
    OPENCODE_FOUND="$(command -v opencode)"
fi

if [ -n "$OPENCODE_FOUND" ]; then
    OPENCODE_VER="$("$OPENCODE_FOUND" --version 2>/dev/null | head -1 || true)"
    case "$OPENCODE_VER" in
        *2.*|2.*)
            OPENCODE_STATUS="v2"
            ok "OpenCode ${OPENCODE_VER} ($OPENCODE_FOUND)"
            ;;
        *)
            OPENCODE_STATUS="v1"
            warn "OpenCode ${OPENCODE_VER:-unknown} ($OPENCODE_FOUND) — Magnolia defaults to OpenCode v2."
            echo "         Upgrade with: npm install -g opencode-ai  (or launch with MAGNOLIA_OPENCODE_V2=0)"
            ;;
    esac
else
    warn "OpenCode not found yet (needed before starting a session)."
    echo "         Install with: npm install -g opencode-ai  (see https://opencode.ai/docs/#install)"
fi

# ---- 2. Python environment & packages ---------------------------------------
echo
echo "2. Setting up Python virtual environment (.venv)…"

VENV_DIR="$ROOT/.venv"
VENV_PY="$VENV_DIR/bin/python3"

if [ ! -x "$VENV_PY" ]; then
    if ! "$PYTHON_BIN" -m venv "$VENV_DIR"; then
        fail "failed to create $VENV_DIR"
        if [ "$OS" != "Darwin" ]; then
            echo "         On Ubuntu/Debian you may need: sudo apt install -y python3-venv" >&2
        fi
        exit 1
    fi
    ok "created $VENV_DIR"
else
    ok "reusing existing $VENV_DIR"
fi

if [ "$SKIP_PIP" -eq 0 ]; then
    echo "  Installing compchem-tools and compchem-memory (this may take a minute)…"
    if command -v uv >/dev/null 2>&1; then
        echo "  (using uv for faster installation)"
        uv pip install --python "$VENV_PY" \
            -e "$ROOT/opencode_cc_mem/mcp-servers/compchem-tools" \
            -e "$ROOT/opencode_cc_mem/mcp-servers/compchem-memory"
    else
        if ! "$VENV_PY" -m pip --version >/dev/null 2>&1; then
            "$VENV_PY" -m ensurepip --upgrade >/dev/null
        fi
        "$VENV_PY" -m pip install --upgrade pip
        "$VENV_PY" -m pip install \
            -e "$ROOT/opencode_cc_mem/mcp-servers/compchem-tools" \
            -e "$ROOT/opencode_cc_mem/mcp-servers/compchem-memory"
    fi
    ok "installed compchem-tools and compchem-memory"
else
    ok "skipped pip install (--skip-pip)"
fi

# ---- 3. Verify imports cleanly ----------------------------------------------
echo
echo "3. Verifying Magnolia packages…"

CHECK_DIR="$(mktemp -d)"
trap 'rm -rf "$CHECK_DIR"' EXIT

if MAGNOLIA_PROJECT_DIR="$CHECK_DIR" \
   MAGNOLIA_RULES_DIR="$ROOT/opencode_cc_mem/rules" \
   MAGNOLIA_DISABLE_BACKGROUND_POLLER=1 \
   "$VENV_PY" -c "import compchem_tools.server, compchem_memory.server" >/dev/null 2>&1; then
    ok "compchem_tools.server and compchem_memory.server imported cleanly"
else
    fail "package import failed — re-running verbosely:"
    MAGNOLIA_PROJECT_DIR="$CHECK_DIR" \
    MAGNOLIA_RULES_DIR="$ROOT/opencode_cc_mem/rules" \
    MAGNOLIA_DISABLE_BACKGROUND_POLLER=1 \
        "$VENV_PY" -c "import compchem_tools.server, compchem_memory.server"
    exit 1
fi

mkdir -p "$ROOT/opencode_cc_mem/.magnolia"
chmod +x "$ROOT/opencode_cc_mem/softwares/bin/magnolia" \
         "$ROOT/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" \
         "$ROOT/opencode_cc_mem/softwares/bin/magnolia-run" 2>/dev/null || true

# ---- 4. Optional symlink into ~/.local/bin/magnolia -------------------------
echo
echo "4. Launcher command…"

LAUNCHER="$ROOT/opencode_cc_mem/softwares/bin/magnolia"
LINK_TARGET="$HOME/.local/bin/magnolia"
MAG_CMD="./opencode_cc_mem/softwares/bin/magnolia"

do_link=0
case "$LINK_MODE" in
    yes) do_link=1 ;;
    no)  do_link=0 ;;
    ask)
        if [ -L "$LINK_TARGET" ] && [ "$(readlink "$LINK_TARGET")" = "$LAUNCHER" ]; then
            ok "already linked: $LINK_TARGET -> $LAUNCHER"
            MAG_CMD="magnolia"
        elif [ -t 0 ]; then
            printf '  Link `magnolia` into %s so you can run it from anywhere? [Y/n] ' "$HOME/.local/bin"
            IFS= read -r reply || reply=""
            case "$reply" in
                ""|y|Y|yes|YES) do_link=1 ;;
            esac
        fi
        ;;
esac

if [ "$do_link" -eq 1 ]; then
    mkdir -p "$HOME/.local/bin"
    ln -sfn "$LAUNCHER" "$LINK_TARGET"
    ok "linked $LINK_TARGET -> $LAUNCHER"
    MAG_CMD="magnolia"
    case ":${PATH:-}:" in
        *":$HOME/.local/bin:"*) ;;
        *)
            warn "$HOME/.local/bin is not currently on your PATH."
            echo "         Add this line to ~/.zshrc (macOS) or ~/.bashrc (Linux):"
            echo "           export PATH=\"\$HOME/.local/bin:\$PATH\""
            ;;
    esac
else
    [ "$MAG_CMD" = "magnolia" ] || ok "run Magnolia via $MAG_CMD"
fi

# ---- 5. Next steps ----------------------------------------------------------
echo
echo "=== Installation complete ==="
echo
echo "Next steps:"
step=1
if [ "$OPENCODE_STATUS" = "missing" ]; then
    echo "  $step. Install OpenCode:             npm install -g opencode-ai"
    step=$((step + 1))
fi
echo "  $step. Sign in to your AI provider:  opencode auth login"
step=$((step + 1))
echo "  $step. Start your first project:     $MAG_CMD setup my_project"
step=$((step + 1))
echo "  $step. Check health anytime:         $MAG_CMD doctor my_project"
echo
echo "Always launch through \`magnolia <project>\` (not bare \`opencode\`) so plugins"
echo "and the compchem-tools MCP server are configured and started automatically."
