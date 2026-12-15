#!/usr/bin/env bash
# Regression tests for install.sh, magnolia doctor, and ~/.config/magnolia/env.
set -uo pipefail

BIN_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$BIN_DIR/../../.." && pwd)"
INSTALLER="$REPO_ROOT/install.sh"
LAUNCHER="$BIN_DIR/magnolia"
DAEMON="$BIN_DIR/compchem-tools-daemon.sh"
TEMPLATE="$REPO_ROOT/opencode_cc_mem/opencode.json.template"

# Locate a real venv holding compchem_tools + compchem_memory for offline tests.
REAL_VENV=""
for cand in "$REPO_ROOT/.venv" "/home/tjiang/repos/project_magnolia/.venv"; do
    if [ -x "$cand/bin/python3" ]; then
        REAL_VENV="$cand"
        break
    fi
done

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

make_scratch_install_repo() {
    local root
    root="$(mktemp -d)"
    mkdir -p "$root/opencode_cc_mem/softwares/bin" \
             "$root/opencode_cc_mem/rules" \
             "$root/opencode_cc_mem/projects/demo/.magnolia"
    cp "$INSTALLER" "$root/install.sh"
    chmod +x "$root/install.sh"
    cp "$LAUNCHER" "$root/opencode_cc_mem/softwares/bin/magnolia"
    chmod +x "$root/opencode_cc_mem/softwares/bin/magnolia"
    cp "$DAEMON" "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh"
    chmod +x "$root/opencode_cc_mem/softwares/bin/compchem-tools-daemon.sh"
    cp "$TEMPLATE" "$root/opencode_cc_mem/opencode.json.template"
    if [ -n "$REAL_VENV" ]; then
        ln -s "$REAL_VENV" "$root/.venv"
    fi
    printf '%s\n' "$root"
}

test_syntax_and_executable() {
    bash -n "$INSTALLER" && pass "install_sh_syntax" || fail "install_sh_syntax"
    bash -n "$LAUNCHER" && pass "magnolia_syntax" || fail "magnolia_syntax"
    if [ -x "$INSTALLER" ]; then
        pass "install_sh_executable"
    else
        fail "install_sh_executable" "$INSTALLER is not +x"
    fi
}

test_install_sh_end_to_end_offline() {
    if [ -z "$REAL_VENV" ]; then
        fail "install_sh_end_to_end" "no .venv found for offline import test"
        return
    fi
    local root fake_home stub_dir out rc
    root="$(make_scratch_install_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"

    cat > "$stub_dir/opencode" <<'EOF'
#!/usr/bin/env bash
[ "${1:-}" = "--version" ] && { echo "opencode 2.4.3"; exit 0; }
exit 0
EOF
    chmod +x "$stub_dir/opencode"

    out="$(HOME="$fake_home" \
           PATH="$stub_dir:$PATH" \
           env -u MAGNOLIA_OPENCODE_V2_BIN \
           "$root/install.sh" --link --skip-pip 2>&1)"
    rc=$?

    assert_eq "$rc" "0" "install_sh_exit_0"

    if [ -L "$fake_home/.local/bin/magnolia" ] && \
       [ "$(readlink "$fake_home/.local/bin/magnolia")" = "$root/opencode_cc_mem/softwares/bin/magnolia" ]; then
        pass "install_sh_creates_local_bin_symlink"
    else
        fail "install_sh_creates_local_bin_symlink" "out=$out"
    fi

    if [ -d "$root/opencode_cc_mem/.magnolia" ]; then
        pass "install_sh_creates_dot_magnolia"
    else
        fail "install_sh_creates_dot_magnolia"
    fi

    if printf '%s\n' "$out" | grep -q "Installation complete" && \
       printf '%s\n' "$out" | grep -q "magnolia doctor my_project"; then
        pass "install_sh_prints_next_steps"
    else
        fail "install_sh_prints_next_steps" "out=$out"
    fi

    rm -rf "$root" "$fake_home" "$stub_dir"
}

test_install_sh_rejects_old_python() {
    local root fake_py out rc
    root="$(make_scratch_install_repo)"
    fake_py="$(mktemp)"
    cat > "$fake_py" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
    chmod +x "$fake_py"

    out="$("$root/install.sh" --no-link --python "$fake_py" 2>&1)"
    rc=$?

    if [ "$rc" -ne 0 ] && printf '%s\n' "$out" | grep -q "older than Python 3.11"; then
        pass "install_sh_rejects_old_python"
    else
        fail "install_sh_rejects_old_python" "rc=$rc out=$out"
    fi

    rm -rf "$root" "$fake_py"
}

test_doctor_healthy_and_env_file() {
    if [ -z "$REAL_VENV" ]; then
        fail "doctor_healthy" "no .venv found"
        return
    fi
    local root fake_home stub_dir out rc
    root="$(make_scratch_install_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"

    mkdir -p "$fake_home/.config/magnolia" "$root/opencode_cc_mem/.magnolia"
    cat > "$root/opencode_cc_mem/.magnolia/llm-setup.json" <<'EOF'
{"main_model": "opencode-go/deepseek-v4.1-flash", "memory_model": "opencode-go/deepseek-v4.1-flash", "memory_provider": "opencode", "memory_enabled": true}
EOF
    cat > "$fake_home/.config/magnolia/env" <<'EOF'
# comment line
DEEPSEEK_API_KEY="sk-from-file"
export CUSTOM_TEST_VAR="hello-env"
EOF
    chmod 600 "$fake_home/.config/magnolia/env"

    cat > "$stub_dir/opencode" <<'EOF'
#!/usr/bin/env bash
[ "${1:-}" = "--version" ] && { echo "opencode 2.4.3"; exit 0; }
exit 0
EOF
    chmod +x "$stub_dir/opencode"

    out="$(HOME="$fake_home" \
           PATH="$stub_dir:$PATH" \
           env -u MAGNOLIA_OPENCODE_V2 -u MAGNOLIA_OPENCODE_V2_BIN -u DEEPSEEK_API_KEY \
           "$root/opencode_cc_mem/softwares/bin/magnolia" doctor demo 2>&1)"
    rc=$?

    assert_eq "$rc" "0" "doctor_healthy_exit_0"

    # The import line carries the fastmcp version alone, on one line: stderr
    # chatter from the import (boot-timing) must not leak into it.
    if printf '%s\n' "$out" | grep -qE 'Magnolia packages import cleanly \(fastmcp ([0-9][0-9A-Za-z.]*|unknown)\)$'; then
        pass "doctor_import_line_is_one_clean_line"
    else
        fail "doctor_import_line_is_one_clean_line" "out=$out"
    fi

    if printf '%s\n' "$out" | grep -q "Magnolia packages import cleanly" && \
       printf '%s\n' "$out" | grep -q "OpenCode opencode 2.4.3" && \
       printf '%s\n' "$out" | grep -q "Credential file loaded" && \
       printf '%s\n' "$out" | grep -q "Memory model: opencode-go/deepseek-v4.1-flash" && \
       ! printf '%s\n' "$out" | grep -q "Memory is OFF"; then
        pass "doctor_reports_expected_checks"
    else
        fail "doctor_reports_expected_checks" "out=$out"
    fi

    rm -rf "$root" "$fake_home" "$stub_dir"
}

test_doctor_catches_v1_under_v2_mode() {
    if [ -z "$REAL_VENV" ]; then
        fail "doctor_catches_v1" "no .venv found"
        return
    fi
    local root fake_home stub_dir out rc
    root="$(make_scratch_install_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"

    cat > "$stub_dir/opencode" <<'EOF'
#!/usr/bin/env bash
[ "${1:-}" = "--version" ] && { echo "1.18.34"; exit 0; }
exit 0
EOF
    chmod +x "$stub_dir/opencode"

    out="$(HOME="$fake_home" \
           PATH="$stub_dir:$PATH" \
           env -u MAGNOLIA_OPENCODE_V2 -u MAGNOLIA_OPENCODE_V2_BIN \
           "$root/opencode_cc_mem/softwares/bin/magnolia" doctor demo 2>&1)"
    rc=$?

    if [ "$rc" -ne 0 ] && printf '%s\n' "$out" | grep -q "\[FAIL\].*is not v2"; then
        pass "doctor_catches_v1_under_v2_mode"
    else
        fail "doctor_catches_v1_under_v2_mode" "rc=$rc out=$out"
    fi

    rm -rf "$root" "$fake_home" "$stub_dir"
}

test_env_file_does_not_override_caller_env() {
    local root fake_home stub_dir out
    root="$(make_scratch_install_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"

    mkdir -p "$fake_home/.config/magnolia"
    printf 'DEEPSEEK_API_KEY="from-file"\nONLY_IN_FILE="loaded-from-file"\n' \
        > "$fake_home/.config/magnolia/env"
    chmod 600 "$fake_home/.config/magnolia/env"

    # Extract just _load_magnolia_env by running a quick probe via bash.
    out="$(HOME="$fake_home" DEEPSEEK_API_KEY="from-caller" env -u ONLY_IN_FILE \
        bash -c '
            MAGNOLIA_ENV_FILE="$HOME/.config/magnolia/env"
            eval "$(awk "/^_load_magnolia_env\(\)/,/^\}/" "'"$LAUNCHER"'")"
            _load_magnolia_env
            printf "%s|%s\n" "$DEEPSEEK_API_KEY" "${ONLY_IN_FILE:-}"
        ')"

    assert_eq "$out" "from-caller|loaded-from-file" "env_file_respects_caller_precedence"

    rm -rf "$root" "$fake_home" "$stub_dir"
}

test_provider_picker_sorting_and_filtering() {
    local sample provs filtered
    sample="$(printf '%s\n' \
        'anthropic/claude-opus-4-6' \
        'deepseek/deepseek-v4-pro' \
        'opencode/deepseek-v4.1-flash-free' \
        'opencode-go/glm-5.3' \
        'opencode-go/deepseek-v4.1-flash' \
        'openrouter/openai/gpt-4o')"

    provs="$(printf '%s\n' "$sample" | bash -c '
        PYTHON_CMD=python3
        eval "$(awk "/^_oc_list_providers\(\)/,/^\}/" "'"$LAUNCHER"'")"
        _oc_list_providers
    ' | awk '{print $1}' | paste -sd ',' -)"
    assert_eq "$provs" "opencode-go,opencode,anthropic,deepseek,openrouter" "provider_picker_prioritizes_opencode"

    filtered="$(printf '%s\n' "$sample" | bash -c '
        PYTHON_CMD=python3
        eval "$(awk "/^_oc_filter_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        _oc_filter_models "opencode-go" "" "1"
    ' | paste -sd ',' -)"
    assert_eq "$filtered" "opencode-go/deepseek-v4.1-flash,opencode-go/glm-5.3" "provider_picker_sorts_cheap_first"

    local chosen_back
    chosen_back="$(printf '5\n0\n2\nflash\n1\n' | bash -c '
        PYTHON_CMD=python3
        eval "$(awk "/^_oc_list_providers\(\)/,/^\}/" "'"$LAUNCHER"'")"
        eval "$(awk "/^_oc_filter_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        eval "$(awk "/^_browse_opencode_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        _read_from_tty() { printf "%s" "$1" >&2; IFS= read -r a || return 1; printf "%s" "$a"; }
        _browse_opencode_models "$1" 1 "default"
    ' _ "$sample" 2>/dev/null)"
    assert_eq "$chosen_back" "opencode/deepseek-v4.1-flash-free" "provider_picker_back_to_providers_with_0"

    local cache_dir cached_anth stub_oc listed_models menu_err
    cache_dir="$(mktemp -d)"
    mkdir -p "$cache_dir/opencode"
    cat > "$cache_dir/opencode/models.json" <<'EOF'
{"anthropic":{"models":{"claude-haiku-4-5-20251001":{},"claude-sonnet-4-6":{}}}}
EOF
    cached_anth="$(XDG_CACHE_HOME="$cache_dir" bash -c '
        PYTHON_CMD=python3
        eval "$(awk "/^_cached_provider_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        _cached_provider_models anthropic
    ' | paste -sd ',' -)"
    assert_eq "$cached_anth" "anthropic/claude-haiku-4-5-20251001,anthropic/claude-sonnet-4-6" "cached_provider_models_reads_models_json"

    menu_err="$(printf '\n' | bash -c '
        PYTHON_CMD=python3
        eval "$(awk "/^_oc_list_providers\(\)/,/^\}/" "'"$LAUNCHER"'")"
        eval "$(awk "/^_oc_filter_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        eval "$(awk "/^_browse_opencode_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        _read_from_tty() { printf "%s" "$1" >&2; IFS= read -r a || return 1; printf "%s" "$a"; }
        _browse_opencode_models "$1" 0 "default" "anthropic"
    ' _ "$sample" 2>&1 >/dev/null)"
    if printf '%s\n' "$menu_err" | grep -qE "anthropic.*sign in needed"; then
        pass "provider_picker_marks_unauthenticated_anthropic"
    else
        fail "provider_picker_marks_unauthenticated_anthropic" "err=$menu_err"
    fi

    stub_oc="$(mktemp -d)"
    cat > "$stub_oc/opencode" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "models" ] && [ "${2:-}" = "--standalone" ]; then
    echo "opencode-go/deepseek-v4.1-flash"
    echo "anthropic/claude-sonnet-4-6"
    exit 0
fi
exit 1
EOF
    chmod +x "$stub_oc/opencode"
    listed_models="$(OPENCODE_BIN="$stub_oc/opencode" bash -c '
        eval "$(awk "/^_list_opencode_models\(\)/,/^\}/" "'"$LAUNCHER"'")"
        _list_opencode_models
    ' | paste -sd ',' -)"
    assert_eq "$listed_models" "opencode-go/deepseek-v4.1-flash,anthropic/claude-sonnet-4-6" "list_opencode_models_uses_standalone"

    rm -rf "$cache_dir" "$stub_oc"
}

test_service_subcommand_and_doctor_mcp_check() {
    if [ -z "$REAL_VENV" ]; then
        fail "service_and_doctor_mcp" "no .venv found"
        return
    fi
    local root fake_home stub_dir state_file out rc
    root="$(make_scratch_install_repo)"
    fake_home="$(mktemp -d)"
    stub_dir="$(mktemp -d)"
    state_file="$stub_dir/service_db.txt"

    cat > "$stub_dir/opencode" <<EOF
#!/usr/bin/env bash
case "\${1:-}" in
    --version) echo "opencode 2.4.3"; exit 0 ;;
    service)
        case "\${2:-}" in
            get)
                [ -f "$state_file" ] && cat "$state_file"
                exit 0
                ;;
            set)
                if [ "\${3:-}" = "env" ] && [ "\${4:-}" = "OPENCODE_DB" ]; then
                    printf '%s\n' "\${5:-}" > "$state_file"
                fi
                exit 0
                ;;
            restart|status)
                echo "http://127.0.0.1:49999"
                exit 0
                ;;
        esac
        ;;
    mcp)
        if [ "\${2:-}" = "list" ]; then
            echo "✗ compchem-memory  failed: Connection closed"
            exit 0
        fi
        ;;
esac
exit 0
EOF
    chmod +x "$stub_dir/opencode"

    # 1. `magnolia service restart` persists OPENCODE_DB via `opencode service set env`.
    out="$(HOME="$fake_home" PATH="$stub_dir:$PATH" \
           env -u MAGNOLIA_OPENCODE_V2 -u MAGNOLIA_OPENCODE_V2_BIN -u OPENCODE_DB \
           "$root/opencode_cc_mem/softwares/bin/magnolia" service restart 2>&1)"
    rc=$?
    assert_eq "$rc" "0" "magnolia_service_restart_exit_0"
    assert_eq "$(cat "$state_file" 2>/dev/null || true)" \
        "$fake_home/.local/share/opencode/opencode-v2.db" \
        "magnolia_service_restart_persists_opencode_db"

    # 2. `magnolia doctor <project>` catches a failed compchem-memory MCP and recommends `magnolia service restart`.
    mkdir -p "$root/opencode_cc_mem/projects/demo/.magnolia"
    cat > "$root/opencode_cc_mem/projects/demo/opencode.json" <<'EOF'
{"mcp":{"servers":{"compchem-tools":{"type":"remote"},"compchem-memory":{"type":"local"}}}}
EOF
    out="$(HOME="$fake_home" PATH="$stub_dir:$PATH" \
           env -u MAGNOLIA_OPENCODE_V2 -u MAGNOLIA_OPENCODE_V2_BIN -u OPENCODE_DB \
           "$root/opencode_cc_mem/softwares/bin/magnolia" doctor demo 2>&1)"
    rc=$?
    if [ "$rc" -ne 0 ] && \
       printf '%s\n' "$out" | grep -q "compchem-memory MCP is failed in OpenCode" && \
       printf '%s\n' "$out" | grep -q "magnolia service restart"; then
        pass "doctor_catches_failed_compchem_memory_mcp"
    else
        fail "doctor_catches_failed_compchem_memory_mcp" "rc=$rc out=$out"
    fi

    rm -rf "$root" "$fake_home" "$stub_dir"
}

test_version_reads_the_root_file() {
    local want out rc scratch
    want="magnolia $(tr -d '[:space:]' < "$REPO_ROOT/VERSION")"
    out="$("$LAUNCHER" --version 2>&1)"
    rc=$?
    assert_eq "$rc" "0" "magnolia_version_exit_0"
    assert_eq "$out" "$want" "magnolia_version_prints_the_root_file"

    # As installed: a symlink in another directory still finds the repository.
    scratch="$(mktemp -d)"
    ln -s "$LAUNCHER" "$scratch/magnolia"
    out="$("$scratch/magnolia" --version 2>&1)"
    assert_eq "$out" "$want" "magnolia_version_through_a_symlink"

    # A tree without the VERSION file says so and fails: no second copy to fall back on.
    mkdir -p "$scratch/tree/opencode_cc_mem/softwares/bin"
    cp "$LAUNCHER" "$scratch/tree/opencode_cc_mem/softwares/bin/magnolia"
    out="$(HOME="$scratch" "$scratch/tree/opencode_cc_mem/softwares/bin/magnolia" --version 2>&1)"
    rc=$?
    if [ "$rc" -ne 0 ] && printf '%s\n' "$out" | grep -q "VERSION"; then
        pass "magnolia_version_fails_without_the_file"
    else
        fail "magnolia_version_fails_without_the_file" "rc=$rc out=$out"
    fi
    rm -rf "$scratch"
}

if [ $# -gt 0 ]; then
    "$1"
else
    test_syntax_and_executable
    test_version_reads_the_root_file
    test_install_sh_end_to_end_offline
    test_install_sh_rejects_old_python
    test_doctor_healthy_and_env_file
    test_doctor_catches_v1_under_v2_mode
    test_env_file_does_not_override_caller_env
    test_provider_picker_sorting_and_filtering
    test_service_subcommand_and_doctor_mcp_check
fi

echo ""
echo "Total: $PASS_COUNT passed, $FAIL_COUNT failed"
[ "$FAIL_COUNT" -eq 0 ]
