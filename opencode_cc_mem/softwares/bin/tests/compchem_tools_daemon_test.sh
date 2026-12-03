#!/usr/bin/env bash
# Regression tests for compchem-tools-daemon.sh (Issue #35) and magnolia
# fresh-install launcher behavior.
#
# Run all tests: ./compchem_tools_daemon_test.sh
# Run one test:  ./compchem_tools_daemon_test.sh test_dead_supervisor_with_proxy_faking_port
set -uo pipefail

BIN_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DAEMON="$BIN_DIR/compchem-tools-daemon.sh"
LAUNCHER="$BIN_DIR/magnolia"
TEMPLATE="$(cd "$BIN_DIR/../.." && pwd)/opencode.json.template"

PASS_COUNT=0
FAIL_COUNT=0

pass() {
    PASS_COUNT=$((PASS_COUNT + 1))
    echo "PASS: $1"
}

fail() {
    FAIL_COUNT=$((FAIL_COUNT + 1))
    echo "FAIL: $1${2:+ — $2}"
}

assert_eq() {
    local got="$1" want="$2" name="$3"
    if [ "$got" = "$want" ]; then
        pass "$name"
    else
        fail "$name" "got='$got' want='$want'"
    fi
}

# Build a minimal scratch repo holding compchem-tools-daemon.sh, magnolia, and
# a fake compchem_tools.server module that binds a real local HTTP port.
make_scratch_repo() {
    local root
    root="$(mktemp -d)"
    mkdir -p "$root/opencode_cc_mem/softwares/bin" \
             "$root/opencode_cc_mem/projects/demo/.magnolia" \
             "$root/fake_pkg/compchem_tools"
    cp "$DAEMON" "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh"
    chmod +x "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh"
    cp "$LAUNCHER" "$root/opencode_cc_mem/softwares/bin/magnolia"
    chmod +x "$root/opencode_cc_mem/softwares/bin/magnolia"
    cp "$TEMPLATE" "$root/opencode_cc_mem/opencode.json.template"
    : > "$root/fake_pkg/compchem_tools/__init__.py"
    cat > "$root/fake_pkg/compchem_tools/server.py" <<'PY'
import http.server
import os
import signal
import sys
import time

mode = os.environ.get("FAKE_SERVER_MODE", "http")
if mode == "sleep":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    while True:
        time.sleep(1)

host = os.environ.get("COMPCHEM_TOOLS_HOST", "127.0.0.1")
port = int(os.environ.get("COMPCHEM_TOOLS_PORT", "18999"))

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
    def log_message(self, *args):
        pass

httpd = http.server.HTTPServer((host, port), Handler)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
httpd.serve_forever()
PY
    printf '%s\n' "$root"
}

pick_free_port() {
    python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'
}

# Build a PATH directory containing symlinks to standard tools, explicitly
# excluding `setsid` and replacing `date` with a BSD-strict wrapper that
# rejects GNU `-I` / `-Is`.
make_macos_like_path() {
    local dir="$1"
    mkdir -p "$dir"
    local cmd bin
    for cmd in bash sh env cat rm mkdir sleep seq curl awk cksum basename dirname git kill ps python3; do
        bin="$(command -v "$cmd" 2>/dev/null || true)"
        [ -n "$bin" ] && ln -sf "$bin" "$dir/$cmd"
    done
    local real_date
    real_date="$(command -v date)"
    cat > "$dir/date" <<EOF
#!/usr/bin/env bash
for a in "\$@"; do
    case "\$a" in
        -I|-I*) echo "date: invalid argument for -I (BSD stub)" >&2; exit 1 ;;
    esac
done
exec "$real_date" "\$@"
EOF
    chmod +x "$dir/date"
}

# ---- tests ----

test_executable_bit() {
    if [ -x "$DAEMON" ]; then
        pass "daemon_is_executable"
    else
        fail "daemon_is_executable" "$DAEMON is not +x"
    fi
}

test_missing_setsid_uses_python_fallback_and_portable_date() {
    local root rt mac_path port out rc pid log
    root="$(make_scratch_repo)"
    rt="$(mktemp -d)"
    mac_path="$(mktemp -d)"
    make_macos_like_path "$mac_path"
    port="$(pick_free_port)"
    log="$root/opencode_cc_mem/logs/compchem-tools-http.log"

    out="$(PATH="$mac_path" \
           XDG_RUNTIME_DIR="$rt" \
           MAGNOLIA_PYTHON="$(command -v python3)" \
           PYTHONPATH="$root/fake_pkg" \
           COMPCHEM_TOOLS_PORT="$port" \
           COMPCHEM_TOOLS_WAIT_SECONDS=10 \
           "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" start 2>&1)"
    rc=$?

    assert_eq "$rc" "0" "macos_fallback_start_exit"

    if [ -f "$rt/compchem-tools-daemon-${port}.pid" ]; then
        pid="$(cat "$rt/compchem-tools-daemon-${port}.pid")"
        pass "macos_fallback_pidfile_written"
    else
        pid=""
        fail "macos_fallback_pidfile_written" "missing pidfile; output=$out"
    fi

    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        pass "macos_fallback_supervisor_alive"
    else
        fail "macos_fallback_supervisor_alive" "pid='$pid' not alive; output=$out"
    fi

    if [ -f "$log" ] && grep -Eq '^\[supervisor\] [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z start$' "$log"; then
        pass "macos_fallback_portable_utc_timestamp"
    else
        fail "macos_fallback_portable_utc_timestamp" "log=$(cat "$log" 2>/dev/null || echo missing)"
    fi

    PATH="$mac_path" XDG_RUNTIME_DIR="$rt" COMPCHEM_TOOLS_PORT="$port" \
        "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" stop >/dev/null 2>&1
    assert_eq "$?" "0" "macos_fallback_stop_exit"

    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill -9 "$pid" 2>/dev/null || true
        fail "macos_fallback_supervisor_stopped" "pid $pid still alive"
    else
        pass "macos_fallback_supervisor_stopped"
    fi

    rm -rf "$root" "$rt" "$mac_path"
}

test_dead_supervisor_with_proxy_faking_port() {
    # Exact Issue #35 reproduction: setsid fails immediately AND a transparent
    # proxy makes curl return HTTP 200 on 127.0.0.1. start MUST fail non-zero
    # and leave no pidfile.
    local root rt stub_dir port out rc
    root="$(make_scratch_repo)"
    rt="$(mktemp -d)"
    stub_dir="$(mktemp -d)"
    port="$(pick_free_port)"

    cat > "$stub_dir/setsid" <<'EOF'
#!/usr/bin/env bash
echo "setsid: simulated failure" >&2
exit 127
EOF
    cat > "$stub_dir/curl" <<'EOF'
#!/usr/bin/env bash
printf '200'
exit 0
EOF
    chmod +x "$stub_dir/setsid" "$stub_dir/curl"

    out="$(PATH="$stub_dir:$PATH" \
           XDG_RUNTIME_DIR="$rt" \
           MAGNOLIA_PYTHON="$(command -v python3)" \
           COMPCHEM_TOOLS_PORT="$port" \
           COMPCHEM_TOOLS_WAIT_SECONDS=5 \
           "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" start 2>&1)"
    rc=$?

    if [ "$rc" -ne 0 ]; then
        pass "dead_supervisor_proxy_start_nonzero"
    else
        fail "dead_supervisor_proxy_start_nonzero" "got exit 0; out=$out"
    fi

    if [ ! -e "$rt/compchem-tools-daemon-${port}.pid" ]; then
        pass "dead_supervisor_proxy_no_pidfile"
    else
        fail "dead_supervisor_proxy_no_pidfile" "stale pidfile left behind"
    fi

    rm -rf "$root" "$rt" "$stub_dir"
}

test_missing_python_returns_nonzero_and_no_pidfile() {
    local root rt port rc
    root="$(make_scratch_repo)"
    rt="$(mktemp -d)"
    port="$(pick_free_port)"

    XDG_RUNTIME_DIR="$rt" \
    MAGNOLIA_PYTHON="$root/does-not-exist/python3" \
    COMPCHEM_TOOLS_PORT="$port" \
        "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" start >/dev/null 2>&1
    rc=$?

    if [ "$rc" -ne 0 ]; then
        pass "missing_python_nonzero"
    else
        fail "missing_python_nonzero" "got exit 0"
    fi

    if [ ! -e "$rt/compchem-tools-daemon-${port}.pid" ]; then
        pass "missing_python_no_pidfile"
    else
        fail "missing_python_no_pidfile" "pidfile created despite missing python"
    fi

    rm -rf "$root" "$rt"
}

test_port_timeout_returns_nonzero() {
    local root rt stub_dir port rc
    root="$(make_scratch_repo)"
    rt="$(mktemp -d)"
    stub_dir="$(mktemp -d)"
    port="$(pick_free_port)"

    cat > "$stub_dir/curl" <<'EOF'
#!/usr/bin/env bash
printf '000'
exit 7
EOF
    chmod +x "$stub_dir/curl"

    PATH="$stub_dir:$PATH" \
    XDG_RUNTIME_DIR="$rt" \
    MAGNOLIA_PYTHON="$(command -v python3)" \
    PYTHONPATH="$root/fake_pkg" \
    FAKE_SERVER_MODE="sleep" \
    COMPCHEM_TOOLS_PORT="$port" \
    COMPCHEM_TOOLS_WAIT_SECONDS=2 \
        "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" start >/dev/null 2>&1
    rc=$?

    if [ "$rc" -ne 0 ]; then
        pass "port_timeout_nonzero"
    else
        fail "port_timeout_nonzero" "got exit 0 on timeout"
    fi

    XDG_RUNTIME_DIR="$rt" COMPCHEM_TOOLS_PORT="$port" \
        "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh" stop >/dev/null 2>&1 || true
    rm -rf "$root" "$rt" "$stub_dir"
}

test_magnolia_auto_detects_v2_on_path_and_creates_dot_magnolia() {
    local root fake_home stub_dir out rc
    root="$(make_scratch_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"

    cat > "$stub_dir/opencode" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "--version" ]; then
    echo "opencode 2.4.3"
    exit 0
fi
exit 0
EOF
    chmod +x "$stub_dir/opencode"

    # Fresh clone: opencode_cc_mem/.magnolia does NOT exist, and
    # $HOME/.local/share/magnolia-v2/bin/opencode does NOT exist.
    out="$(HOME="$fake_home" \
           PATH="$stub_dir:$PATH" \
           MAGNOLIA_ALLOW_NONMASTER=1 \
           env -u MAGNOLIA_OPENCODE_V2 -u MAGNOLIA_OPENCODE_V2_BIN \
           "$root/opencode_cc_mem/softwares/bin/magnolia" --print-env demo 2>&1)"
    rc=$?

    assert_eq "$rc" "0" "magnolia_fresh_v2_on_path_exit"

    if printf '%s\n' "$out" | grep -q "binary:  $stub_dir/opencode"; then
        pass "magnolia_uses_v2_from_path"
    else
        fail "magnolia_uses_v2_from_path" "out=$out"
    fi

    if [ -f "$root/opencode_cc_mem/.magnolia/.active-project" ] && \
       [ "$(cat "$root/opencode_cc_mem/.magnolia/.active-project")" = "demo" ]; then
        pass "magnolia_creates_dot_magnolia_marker"
    else
        fail "magnolia_creates_dot_magnolia_marker" "missing or wrong .active-project"
    fi

    if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert "compchem-tools" in d["mcp"]["servers"]' \
        "$root/opencode_cc_mem/projects/demo/opencode.json" 2>/dev/null; then
        pass "magnolia_renders_v2_mcp_servers"
    else
        fail "magnolia_renders_v2_mcp_servers" "opencode.json missing mcp.servers.compchem-tools"
    fi

    rm -rf "$root" "$fake_home" "$stub_dir"
}

test_magnolia_refuses_v1_binary_when_v2_mode_requested() {
    local root fake_home stub_dir out rc
    root="$(make_scratch_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"

    cat > "$stub_dir/opencode" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "--version" ]; then
    echo "1.18.34"
    exit 0
fi
exit 0
EOF
    chmod +x "$stub_dir/opencode"

    out="$(HOME="$fake_home" \
           PATH="$stub_dir:$PATH" \
           MAGNOLIA_ALLOW_NONMASTER=1 \
           env -u MAGNOLIA_OPENCODE_V2 -u MAGNOLIA_OPENCODE_V2_BIN \
           "$root/opencode_cc_mem/softwares/bin/magnolia" --print-env demo 2>&1)"
    rc=$?

    if [ "$rc" -ne 0 ] && printf '%s\n' "$out" | grep -q "MAGNOLIA_OPENCODE_V2=0"; then
        pass "magnolia_refuses_v1_under_v2_mode"
    else
        fail "magnolia_refuses_v1_under_v2_mode" "rc=$rc out=$out"
    fi

    rm -rf "$root" "$fake_home" "$stub_dir"
}

if [ $# -gt 0 ]; then
    "$1"
else
    test_executable_bit
    test_missing_setsid_uses_python_fallback_and_portable_date
    test_dead_supervisor_with_proxy_faking_port
    test_missing_python_returns_nonzero_and_no_pidfile
    test_port_timeout_returns_nonzero
    test_magnolia_auto_detects_v2_on_path_and_creates_dot_magnolia
    test_magnolia_refuses_v1_binary_when_v2_mode_requested
fi

echo ""
echo "Total: $PASS_COUNT passed, $FAIL_COUNT failed"
[ "$FAIL_COUNT" -eq 0 ]
