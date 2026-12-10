#!/usr/bin/env bash
# Regression tests for opt-in MCP skills and the scoped reconnect.
set -uo pipefail

TEST_DIR="$(cd "$(dirname "$0")" && pwd)"
BIN_DIR="$(cd "$TEST_DIR/.." && pwd)"
REPO_ROOT="$(cd "$BIN_DIR/../../.." && pwd)"
ROOT="$(mktemp -d)"
HTTP_PID=""
cleanup() {
    if [ -n "$HTTP_PID" ]; then
        kill "$HTTP_PID" 2>/dev/null || true
        wait "$HTTP_PID" 2>/dev/null || true
    fi
    rm -rf "$ROOT"
}
trap cleanup EXIT

PASS_COUNT=0
FAIL_COUNT=0
pass() {
    PASS_COUNT=$((PASS_COUNT + 1))
    echo "PASS: $1"
}
fail() {
    FAIL_COUNT=$((FAIL_COUNT + 1))
    printf 'FAIL: %s — %s\n' "$1" "$2"
}
assert_eq() {
    if [ "$1" = "$2" ]; then
        pass "$3"
    else
        fail "$3" "got='$1' want='$2'"
    fi
}
assert_match() {
    if printf '%s\n' "$1" | grep -Eq -- "$2"; then
        pass "$3"
    else
        fail "$3" "missing '$2' in $1"
    fi
}

prepare() {
    local launcher_dir="$ROOT/opencode_cc_mem/softwares/bin"
    PROJECT="$ROOT/opencode_cc_mem/projects/demo"
    LAUNCHER="$launcher_dir/magnolia"
    CONFIG="$PROJECT/opencode.json"
    SIDE="$PROJECT/.magnolia/mcp-skills.json"
    REAL_CURL="$(command -v curl)"
    export REAL_CURL
    export HOME="$ROOT/home"
    export XDG_CONFIG_HOME="$ROOT/config" XDG_DATA_HOME="$ROOT/data"
    export XDG_CACHE_HOME="$ROOT/cache" XDG_STATE_HOME="$ROOT/state"
    export PYTHONDONTWRITEBYTECODE=1
    export MAGNOLIA_ENV_FILE="$ROOT/no-env" MAGNOLIA_ALLOW_NONMASTER=1
    export MAGNOLIA_OPENCODE_V2=1 MAGNOLIA_OPENCODE_V2_BIN="$ROOT/bin/opencode"
    export STUB_STATE="$ROOT/stub-state" STUB_VERSION="2.4.4"
    unset MAGNOLIA_MCP_SKILLS OPENCODE_FLAGS OPENCODE_CHANNEL OPENCODE_DB OPENCODE_SERVER_PASSWORD
    mkdir -p "$launcher_dir" "$PROJECT/.magnolia" "$ROOT/bin" "$STUB_STATE" "$XDG_STATE_HOME/opencode"
    export PATH="$ROOT/bin:$PATH"
    cp "$BIN_DIR/magnolia" "$LAUNCHER"
    cp "$REPO_ROOT/opencode_cc_mem/opencode.json.template" "$ROOT/opencode_cc_mem/"
    ln -s "$REPO_ROOT/.venv" "$ROOT/.venv"
    printf '#!/bin/bash\nexit 1\n' > "$launcher_dir/compchem-tools-daemon.sh"
    cat > "$MAGNOLIA_OPENCODE_V2_BIN" <<'STUB'
#!/usr/bin/env bash
case "${1:-}" in
    --version) printf '%s\n' "$STUB_VERSION" ;;
    service)
        printf '%s\n' "$*" >> "$STUB_STATE/cli"
        case "$2" in
            get)
                [ "${STUB_FAIL_FLAGS_READ:-0}:$4" != "1:OPENCODE_FLAGS" ] || exit 1
                if [ -f "$STUB_STATE/$4" ]; then cat "$STUB_STATE/$4"; fi
                ;;
            set)
                [ "${STUB_FAIL_FLAGS_WRITE:-0}:$4" != "1:OPENCODE_FLAGS" ] || exit 1
                printf '%s\n' "$5" > "$STUB_STATE/$4"
                ;;
            unset) rm -f "$STUB_STATE/$4" ;;
            status) printf '%s\n' "${STUB_SERVICE_STATUS:-http://127.0.0.1:49999}" ;;
        esac
        ;;
    mcp)
        printf 'mcp list\n' >> "$STUB_STATE/cli"
        if [ "$(grep -c '^mcp list$' "$STUB_STATE/cli")" -lt 3 ]; then
            echo "No MCP servers configured"
        else
            echo "compchem-memory connected"
        fi
        ;;
    *) printf '%s\n' "${OPENCODE_FLAGS:-}" > "$STUB_STATE/launch-flags" ;;
esac
STUB
    cat > "$ROOT/bin/curl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" >> "$STUB_STATE/curl-argv"
exec "$REAL_CURL" "$@"
STUB
    chmod +x "$MAGNOLIA_OPENCODE_V2_BIN" "$launcher_dir/compchem-tools-daemon.sh" "$ROOT/bin/curl"
    touch "$STUB_STATE/cli" "$STUB_STATE/curl-argv"
}

run() {
    OUT="$("$LAUNCHER" "$@" 2>&1)"
    RC=$?
}

write_servers() {
    cat > "$SIDE" <<'JSON'
{"servers":{
  "collegium":{"type":"local","command":["collegium","mcp","serve"],"enabled":true,"timeout":750},
  "compchem-tools":{"type":"local","command":["override"],"enabled":false}
}}
JSON
}

test_launch() {
    run --print-env demo
    assert_eq "$RC" 0 "baseline render succeeds"
    cp "$CONFIG" "$ROOT/baseline.json"
    write_servers
    run demo
    assert_eq "$RC" 0 "switch unset launches"
    cmp -s "$CONFIG" "$ROOT/baseline.json" && pass "switch unset ignores side file byte-for-byte" \
        || fail "switch unset ignores side file byte-for-byte" "render changed"
    assert_eq "$(grep -c 'OPENCODE_FLAGS' "$STUB_STATE/cli")" 0 "switch unset avoids flag service calls"

    export MAGNOLIA_MCP_SKILLS=1
    STUB_VERSION="opencode 2.3.0" run demo
    assert_eq "$RC" 1 "2.3.0 is refused"
    assert_match "$OUT" '2\.3\.0.*2\.4\.4|2\.4\.4.*2\.3\.0' "refusal names found and minimum versions"
    assert_match "$OUT" 'unset.*MAGNOLIA_MCP_SKILLS' "refusal explains the opt-out"
    STUB_VERSION="unreadable" run --print-env demo
    assert_eq "$RC" 1 "unreadable version is refused"
    MAGNOLIA_OPENCODE_V2=0 STUB_VERSION="opencode v2.5.0" run demo
    assert_eq "$RC" 1 "v1 mode is refused even with a newer executable"
    assert_match "$OUT" 'v2 mode' "v1 refusal names the mode"
    assert_match "$OUT" '2\.4\.4' "v1 refusal names the minimum version"
    MAGNOLIA_OPENCODE_V2_BIN="$ROOT/bin/none" run --print-env demo
    assert_eq "$RC" 1 "a missing binary is refused"
    assert_match "$OUT" 'not found' "a missing binary is reported as without the switch"

    STUB_VERSION="opencode v2.5.0" run --print-env demo
    assert_eq "$RC" 0 "prefixed version is accepted in print-env"
    assert_eq "$(grep -c 'OPENCODE_FLAGS' "$STUB_STATE/cli")" 0 "print-env leaves service flags alone"
    assert_match "$OUT" 'warning:.*compchem-tools' "template collision warns"
    if python3 - "$CONFIG" <<'PY'
import json
import sys

with open(sys.argv[1]) as stream:
    servers = json.load(stream)["mcp"]["servers"]
assert servers["compchem-tools"]["type"] == "remote"
assert servers["collegium"] == {
    "type": "local", "command": ["collegium", "mcp", "serve"], "disabled": False,
    "timeout": {"startup": 750, "catalog": 750, "execution": 750},
}
PY
    then
        pass "side file is merged in v2 shape without overriding the template"
    else
        fail "side file is merged in v2 shape without overriding the template" "unexpected rendered servers"
    fi

    printf 'todo\n' > "$STUB_STATE/OPENCODE_FLAGS"
    export OPENCODE_FLAGS="media_blob,mcp_skills,mcp_skills"
    rm -f "$STUB_STATE/launch-flags"
    run demo
    assert_eq "$RC" 1 "a launch does not stop a running service to record the flag"
    assert_match "$OUT" 'MAGNOLIA_MCP_SKILLS=1 magnolia service restart' "the refusal names the service restart"
    assert_eq "$(grep -c '^service set env OPENCODE_FLAGS ' "$STUB_STATE/cli")" 0 "the refused launch leaves persisted flags alone"
    if [ ! -e "$STUB_STATE/launch-flags" ]; then
        pass "the refused launch starts no OpenCode"
    else
        fail "the refused launch starts no OpenCode" "OpenCode was started"
    fi
    STUB_SERVICE_STATUS=unknown run demo
    assert_eq "$RC" 1 "an unexpected service status is not taken for stopped"
    assert_eq "$(grep -c '^service set env OPENCODE_FLAGS ' "$STUB_STATE/cli")" 0 "an unexpected status leaves persisted flags alone"
    STUB_SERVICE_STATUS=stopped run demo
    assert_eq "$RC" 0 "2.4.4 is accepted with the service stopped"
    assert_match "$(cat "$STUB_STATE/OPENCODE_FLAGS")" '^([^,]+,)*todo(,[^,]+)*$' "persisted flags retain existing entry"
    assert_match "$(cat "$STUB_STATE/OPENCODE_FLAGS")" '(^|,)mcp_skills(,|$)' "MCP flag was persisted"
    assert_match "$(cat "$STUB_STATE/launch-flags")" '(^|,)media_blob(,|$)' "launch retains caller flag"
    assert_eq "$(tr ',' '\n' < "$STUB_STATE/launch-flags" | grep -cx mcp_skills)" 1 "launch has one MCP flag"
    STUB_VERSION="2.10.0" run demo
    assert_eq "$RC" 0 "2.10.0 compares numerically"
    assert_eq "$(grep -c '^service set env OPENCODE_FLAGS ' "$STUB_STATE/cli")" 1 "second launch does not rewrite persisted flags"
    assert_eq "$(tr ',' '\n' < "$STUB_STATE/OPENCODE_FLAGS" | grep -cx mcp_skills)" 1 "persistence has one MCP flag"
    for recorded in 'mcp_skills,mcp_skills' 'all' 'todo, mcp_skills'; do
        printf '%s\n' "$recorded" > "$STUB_STATE/OPENCODE_FLAGS"
        run demo
        assert_eq "$RC" 0 "a running service with '$recorded' recorded is accepted"
        assert_eq "$(cat "$STUB_STATE/OPENCODE_FLAGS")" "$recorded" "'$recorded' is left as recorded"
    done
    printf 'all,-mcp_skills\n' > "$STUB_STATE/OPENCODE_FLAGS"
    run demo
    assert_eq "$RC" 1 "a negated flag beside the wildcard is not taken for recorded"

    printf 'todo,-mcp_skills\n' > "$STUB_STATE/OPENCODE_FLAGS"
    STUB_SERVICE_STATUS=stopped run demo
    assert_eq "$RC" 0 "launch persists the flag with the service stopped"
    assert_eq "$(grep -c '^service set env OPENCODE_FLAGS ' "$STUB_STATE/cli")" 2 "a stopped service lets the launch record the flag"
    assert_eq "$(cat "$STUB_STATE/OPENCODE_FLAGS")" "todo,mcp_skills" "opt-in replaces a negated MCP flag"

    printf 'todo\n' > "$STUB_STATE/OPENCODE_FLAGS"
    run service restart
    assert_eq "$RC" 0 "service restart succeeds with the service running"
    assert_match "$(cat "$STUB_STATE/OPENCODE_FLAGS")" '(^|,)mcp_skills(,|$)' "service restart persists MCP flag"

    for damaged in '{' '{"servers":{"collegium":[]}}' '{"servers":{"collegium":{"type":"local","command":"oops"}}}'; do
        printf '%s\n' "$damaged" > "$SIDE"
        run --print-env demo
        assert_eq "$RC" 0 "malformed side file is nonfatal"
        assert_eq "$(printf '%s\n' "$OUT" | grep -c 'warning:.*mcp-skills.json')" 1 "malformed side file warns once"
        cmp -s "$CONFIG" "$ROOT/baseline.json" && pass "malformed side file is ignored" \
            || fail "malformed side file is ignored" "render changed"
    done
    for rejected in \
        '{"servers":{".":{"type":"local","command":["x"]}}}' \
        '{"servers":{"..":{"type":"local","command":["x"]}}}' \
        '{"servers":{"-x":{"type":"local","command":["x"]}}}' \
        '{"servers":{"remote":{"type":"remote","url":"file:///etc/passwd"}}}' \
        '{"servers":{"x":{"type":"local","command":["x"],"disabled":true}}}'; do
        printf '%s\n' "$rejected" > "$SIDE"
        run --print-env demo
        assert_eq "$RC" 0 "invalid side file is nonfatal ($rejected)"
        assert_eq "$(printf '%s\n' "$OUT" | grep -c 'warning:.*mcp-skills.json')" 1 "invalid side file warns once ($rejected)"
        cmp -s "$CONFIG" "$ROOT/baseline.json" && pass "invalid side file is ignored ($rejected)" \
            || fail "invalid side file is ignored ($rejected)" "render changed"
    done
    rm -f "$SIDE"
    printf '%s\n' '{"servers":{"elsewhere":{"type":"local","command":["collegium"],"enabled":true}}}' > "$ROOT/elsewhere.json"
    ln -s "$ROOT/elsewhere.json" "$SIDE"
    run --print-env demo
    assert_eq "$RC" 0 "symlinked side file is nonfatal"
    assert_match "$OUT" 'warning: ignoring symlinked' "symlinked side file is refused"
    cmp -s "$CONFIG" "$ROOT/baseline.json" && pass "symlinked side file is ignored" \
        || fail "symlinked side file is ignored" "render changed"
    rm -f "$SIDE"
    printf '%s\n' '{"servers":{"collegium":{"type":"local","command":["collegium"],"enabled":true}}}' > "$SIDE"
    run --print-env demo
}

start_http() {
    local physical="$1" attempt
    PASSWORD='synthetic "pass\word"'
    printf '%s' "$physical" > "$STUB_STATE/project"
    printf '3' > "$STUB_STATE/ready-after"
    : > "$STUB_STATE/requests"
    MCP_FIXTURE_PASSWORD="$PASSWORD" python3 "$TEST_DIR/mcp_skills_http.py" "$STUB_STATE" > "$ROOT/http.log" 2>&1 &
    HTTP_PID=$!
    attempt=0
    while [ "$attempt" -lt 100 ]; do
        [ ! -s "$STUB_STATE/port" ] || break
        kill -0 "$HTTP_PID" 2>/dev/null || break
        sleep 0.1
        attempt=$((attempt + 1))
    done
    if [ ! -s "$STUB_STATE/port" ]; then
        fail "loopback API fixture starts" "$(cat "$ROOT/http.log")"
        return 1
    fi
    SERVER_URL="http://127.0.0.1:$(cat "$STUB_STATE/port")"
    export OPENCODE_CHANNEL=fixture
    MCP_FIXTURE_PASSWORD="$PASSWORD" python3 - "$SERVER_URL" "$HTTP_PID" > "$XDG_STATE_HOME/opencode/service-fixture.json" <<'PY'
import json
import os
import sys

print(json.dumps({"url": sys.argv[1], "pid": int(sys.argv[2]), "password": os.environ["MCP_FIXTURE_PASSWORD"]}))
PY
    chmod 600 "$XDG_STATE_HOME/opencode/service-fixture.json"
}

test_doctor() {
    run doctor demo
    assert_match "$OUT" '\[OK\].*OPENCODE_FLAGS.*mcp_skills' "doctor checks persisted MCP flag"
    assert_match "$OUT" '\[OK\].*collegium.*connected' "doctor checks server connection"
    assert_match "$OUT" '\[OK\].*collegium.*skill' "doctor sees a served skill after empty responses"
    assert_eq "$(grep -c '^GET /api/skill ' "$STUB_STATE/requests")" 3 "doctor retries empty skill list twice"
    assert_eq "$(grep -c '^mcp list$' "$STUB_STATE/cli")" 3 "doctor retries compchem-memory twice"
    assert_match "$OUT" '\[OK\].*compchem-memory.*connected' "memory check recovers after retry"

    : > "$STUB_STATE/requests"
    printf '4' > "$STUB_STATE/ready-after"
    printf 'todo\n' > "$STUB_STATE/OPENCODE_FLAGS"
    run doctor demo
    assert_match "$OUT" '\[(WARN|FAIL)\].*OPENCODE_FLAGS.*mcp_skills' "doctor diagnoses missing persisted flag"
    assert_match "$OUT" '\[(WARN|FAIL)\].*collegium.*skill' "doctor diagnoses missing served skill"
    assert_eq "$(grep -c '^GET /api/skill ' "$STUB_STATE/requests")" 3 "missing skill stops after three tries"

    printf 'foo,mcp_skills\n' > "$STUB_STATE/OPENCODE_FLAGS"
    : > "$STUB_STATE/cli"
    MAGNOLIA_MCP_SKILLS=0 run doctor demo
    assert_eq "$(printf '%s\n' "$OUT" | grep -cE '\[WARN\].*OPENCODE_FLAGS.*mcp_skills.*magnolia service mcp-skills off')" 1 "switch off: doctor warns once and names the off command"
    assert_eq "$(grep -c '^GET /api/skill ' "$STUB_STATE/requests")" 3 "switch off skips project HTTP checks"
    rm -f "$STUB_STATE/OPENCODE_FLAGS"
    MAGNOLIA_MCP_SKILLS=0 run doctor demo
    assert_eq "$(printf '%s\n' "$OUT" | grep -c 'magnolia service mcp-skills off')" 0 "doctor is quiet with no recorded flags"
    printf 'todo,mcp_skills\n' > "$STUB_STATE/OPENCODE_FLAGS"

    rm -f "$SIDE"
    printf '%s\n' '{"servers":{
      "collegium":{"type":"local","command":["collegium"],"enabled":true},
      "disabled-one":{"type":"local","command":["x"],"enabled":false},
      "compchem-tools":{"type":"local","command":["override"],"enabled":true}
    }}' > "$SIDE"
    printf '3' > "$STUB_STATE/ready-after"
    : > "$STUB_STATE/requests"
    MAGNOLIA_MCP_SKILLS=1 run doctor demo
    assert_eq "$RC" 0 "doctor ignores disabled and template names"
    assert_eq "$(printf '%s\n' "$OUT" | grep -c "MCP skills server 'disabled-one'")" 0 "disabled server is not checked"
    assert_eq "$(printf '%s\n' "$OUT" | grep -c "MCP skills server 'compchem-tools'")" 0 "template name is not checked"
    assert_match "$OUT" '\[OK\].*collegium.*connected' "doctor checks the enabled server"
}

test_reconnect() {
    local physical="$ROOT/project with spaces & [brackets] + plus"
    mkdir -p "$physical"
    physical="$(cd "$physical" && pwd -P)"
    ln -s "$physical" "$ROOT/project-link"
    printf '%s' "$physical" > "$STUB_STATE/project"

    MAGNOLIA_MCP_SKILLS=0 run service mcp-reconnect collegium --project "$ROOT/project-link"
    assert_eq "$RC" 0 "registration reconnect succeeds with switch off"
    assert_match "$OUT" 'collegium.*reconnected|reconnected.*collegium' "reconnect names server"
    if grep -Fqx "POST /api/experimental/mcp/collegium/connect $physical" "$STUB_STATE/requests"; then
        pass "reconnect sends the physical project path"
    else
        fail "reconnect sends the physical project path" "$(cat "$STUB_STATE/requests")"
    fi
    assert_eq "$(grep -Fc -- "$PASSWORD" "$STUB_STATE/curl-argv")" 0 "password is absent from curl arguments"
    assert_eq "$(grep -Fc -- "$(printf 'opencode:%s' "$PASSWORD" | base64)" "$STUB_STATE/curl-argv")" 0 "Basic credential is absent from curl arguments"
    assert_eq "$(printf '%s\n' "$OUT" | grep -Fc -- "$PASSWORD")" 0 "credential is absent from output"

    run service mcp-reconnect absent --project "$physical"
    assert_eq "$RC" 1 "unconfigured server fails"
    assert_match "$OUT" 'not configured' "tagged 404 identifies unconfigured server"
    run service mcp-reconnect older --project "$physical"
    assert_eq "$RC" 1 "missing endpoint fails"
    assert_match "$OUT" '2\.4\.4' "untagged 404 names version with endpoint"
    assert_match "$OUT" 'next restart' "failed reconnect explains next refresh"

    OPENCODE_SERVER_PASSWORD=wrong run service mcp-reconnect collegium --project "$physical" --server-url "$SERVER_URL"
    assert_eq "$RC" 1 "wrong password fails"
    assert_match "$OUT" 'refused.*password' "401 identifies refused password"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "$SERVER_URL"
    assert_eq "$RC" 0 "explicit URL uses the password from the environment"

    : > "$STUB_STATE/requests"
    for name in 'bad/name' '..' '.' '-x'; do
        run service mcp-reconnect "$name" --project "$physical"
        assert_eq "$RC" 1 "server name '$name' fails"
        assert_match "$OUT" 'invalid.*server' "server name '$name' is rejected locally"
    done
    run service mcp-reconnect --project "$physical" collegium
    assert_eq "$RC" 1 "an option in place of the server name fails"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "http://192.0.2.1:9"
    assert_eq "$RC" 1 "plain HTTP to another host fails"
    assert_match "$OUT" 'loopback' "plain HTTP to another host is refused before any request"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "file:///etc/hosts"
    assert_eq "$RC" 1 "a URL that is not http or https fails"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "https://192.0.2.1:9"
    assert_eq "$RC" 1 "HTTPS to another host fails"
    assert_match "$OUT" 'loopback' "HTTPS to another host is refused before any request"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "https://"
    assert_eq "$RC" 1 "an empty host fails"
    assert_match "$OUT" 'loopback|query|fragment|user' "an empty host is refused for a URL reason"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "http://127.0.0.1:9/?x=1"
    assert_eq "$RC" 1 "a query string fails"
    assert_match "$OUT" 'query|fragment|user|loopback' "a query string is refused for a URL reason"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "http://127.0.0.1:9/#frag"
    assert_eq "$RC" 1 "a fragment fails"
    assert_match "$OUT" 'fragment|query|user|loopback' "a fragment is refused for a URL reason"
    OPENCODE_SERVER_PASSWORD="$PASSWORD" run service mcp-reconnect collegium --project "$physical" --server-url "http://user:pass@127.0.0.1:9"
    assert_eq "$RC" 1 "user information fails"
    assert_match "$OUT" 'user|loopback' "user information is refused for a URL reason"
    assert_eq "$(wc -l < "$STUB_STATE/requests" | tr -d ' ')" 0 "refused names and URLs send nothing"
    run service mcp-reconnect collegium
    assert_eq "$RC" 1 "missing project fails"
    assert_match "$OUT" '--project' "missing project is diagnosed"
    run service mcp-reconnect collegium --project "$physical/missing"
    assert_eq "$RC" 1 "a non-directory project fails"

    kill "$HTTP_PID"
    wait "$HTTP_PID" 2>/dev/null || true
    HTTP_PID=""
    run service mcp-reconnect collegium --project "$physical"
    assert_eq "$RC" 1 "unreachable service fails"
    assert_match "$OUT" 'no OpenCode service.*reachable' "unreachable service is diagnosed"
    assert_eq "$(grep -c 'reload' "$STUB_STATE/cli")" 0 "launcher never reloads OpenCode"
}

test_mcp_skills_off() {
    local flags="$STUB_STATE/OPENCODE_FLAGS" cli="$STUB_STATE/cli"
    local writes='^service (set|unset) env OPENCODE_FLAGS( |$)'
    local stopped='stopped' recorded
    unset MAGNOLIA_MCP_SKILLS
    rm -f "$flags"
    : > "$cli"
    run service mcp-skills off
    assert_eq "$RC" 0 "off succeeds with no recorded flags"
    assert_match "$OUT" 'nothing to remove' "off explains the missing flag"
    assert_eq "$(grep -cE "$writes|^service restart$" "$cli")" 0 "off does not write or restart without a flag"

    printf 'foo,mcp_skills,bar\n' > "$flags"
    : > "$cli"
    STUB_SERVICE_STATUS="$stopped" run service mcp-skills off
    assert_eq "$RC" 0 "off succeeds with the service stopped"
    assert_eq "$(grep -E "$writes|^service restart$" "$cli")" 'service set env OPENCODE_FLAGS foo,bar' "off keeps both other flags without restarting"
    assert_match "$OUT" 'foo,bar' "off reports the remaining flags"

    printf 'mcp_skills\n' > "$flags"
    : > "$cli"
    STUB_SERVICE_STATUS="$stopped" run service mcp-skills off
    assert_eq "$RC" 0 "off succeeds with only mcp_skills recorded"
    assert_eq "$(grep -E "$writes" "$cli")" 'service unset env OPENCODE_FLAGS' "off unsets the last flag"
    [ ! -e "$flags" ] && pass "off clears the recorded list" \
        || fail "off clears the recorded list" "OPENCODE_FLAGS is still recorded"

    printf 'all\n' > "$flags"
    STUB_SERVICE_STATUS="$stopped" run service mcp-skills off
    assert_eq "$RC" 0 "off succeeds with the wildcard recorded"
    assert_eq "$(cat "$flags")" 'all,-mcp_skills' "off keeps the wildcard and negates mcp_skills"
    for recorded in 'all,-mcp_skills' 'foo,-mcp_skills'; do
        printf '%s\n' "$recorded" > "$flags"
        : > "$cli"
        run service mcp-skills off
        assert_eq "$RC" 0 "off succeeds with '$recorded' recorded"
        assert_match "$OUT" 'nothing to remove' "off reports mcp_skills already disabled in '$recorded'"
        assert_eq "$(grep -cE "$writes" "$cli")" 0 "off leaves '$recorded' unchanged"
    done

    printf ' mcp_skills , all ,mcp_skills, -media_blob \r\n' > "$flags"
    STUB_SERVICE_STATUS="$stopped" run service mcp-skills off
    assert_eq "$(cat "$flags")" ' all , -media_blob ,-mcp_skills' "off drops duplicates and preserves the other entries verbatim"

    printf 'foo,mcp_skills\n' > "$flags"
    : > "$cli"
    run service mcp-skills off
    assert_eq "$RC" 1 "off refuses while the service is running"
    assert_match "$OUT" 'magnolia service mcp-skills off --restart' "off refusal names the restart command"
    assert_eq "$(grep -cE "$writes|^service restart$" "$cli")" 0 "off refusal leaves the service untouched"

    : > "$cli"
    MAGNOLIA_MCP_SKILLS=1 run service mcp-skills off --restart
    assert_eq "$RC" 0 "off with --restart succeeds while the service is running"
    assert_eq "$(grep -E "$writes|^service restart$" "$cli")" $'service set env OPENCODE_FLAGS foo\nservice restart' "off writes before restarting and does not restore mcp_skills"
    assert_eq "$(cat "$flags")" 'foo' "off keeps mcp_skills disabled after restarting"
    assert_match "$OUT" 'MAGNOLIA_MCP_SKILLS.*still set.*start\|restart' "off warns that the opt-in still records the flag"

    printf 'foo,mcp_skills\n' > "$flags"
    : > "$cli"
    STUB_SERVICE_STATUS="$stopped" run service mcp-skills off --restart
    assert_eq "$RC" 0 "off with --restart succeeds with the service stopped"
    assert_eq "$(grep -E "$writes|^service restart$" "$cli")" 'service set env OPENCODE_FLAGS foo' "off with --restart leaves a stopped service stopped"

    for recorded in '' on; do
        run service mcp-skills ${recorded:+"$recorded"}
        assert_eq "$RC" 1 "off rejects sub-action '$recorded'"
        assert_match "$OUT" 'magnolia service mcp-skills off \[--restart\]' "off reports usage for sub-action '$recorded'"
    done
    run service mcp-skills off --unknown
    assert_eq "$RC" 1 "off rejects unknown options"
    assert_match "$OUT" '--unknown' "off identifies the unknown option"
    MAGNOLIA_OPENCODE_V2=0 run service mcp-skills off
    assert_eq "$RC" 1 "off requires v2 mode"
    assert_match "$OUT" 'requires OpenCode v2' "off names the v2 requirement"
    MAGNOLIA_OPENCODE_V2_BIN="$ROOT/bin/none" run service mcp-skills off
    assert_eq "$RC" 1 "off requires the v2 binary"
    assert_match "$OUT" 'opencode v2 binary not found' "off reports the missing binary"

    printf 'foo,mcp_skills\n' > "$flags"
    : > "$cli"
    STUB_FAIL_FLAGS_READ=1 run service mcp-skills off --restart
    assert_eq "$RC" 1 "off fails when the flags cannot be read"
    assert_match "$OUT" 'could not read persisted OpenCode service OPENCODE_FLAGS' "off reports the read error"
    assert_eq "$(grep -cE "$writes|^service restart$" "$cli")" 0 "off leaves the service untouched after a read error"
    STUB_FAIL_FLAGS_WRITE=1 run service mcp-skills off --restart
    assert_eq "$RC" 1 "off fails when the flags cannot be written"
    assert_match "$OUT" 'could not remove mcp_skills' "off reports the write error"
    assert_eq "$(grep -c '^service restart$' "$cli")" 0 "off does not restart after a write error"
}

prepare
test_launch
if start_http "$(cd "$PROJECT" && pwd -P)"; then
    test_doctor
    test_reconnect
fi
test_mcp_skills_off

echo "Total: $PASS_COUNT passed, $FAIL_COUNT failed"
[ "$FAIL_COUNT" -eq 0 ]
