#!/usr/bin/env bash
# Shell functions below are called through run_step.
# shellcheck disable=SC2329
set -euo pipefail

# core: install.sh, then OpenCode by hand. one-stop: magnolia-install does both.
mode=${1:-core}
case $mode in
    core|one-stop) ;;
    *) echo "Usage: $0 [core|one-stop]" >&2; exit 2 ;;
esac

if (( EUID == 0 )); then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        git curl ca-certificates python3 python3-venv python3-pip

    ci_user=ci-user
    useradd --create-home --shell /bin/bash "$ci_user"
    checkout="$(getent passwd "$ci_user" | cut -d: -f6)/Magnolia-AI"
    mkdir "$checkout"
    tar -C /src --exclude=.git --exclude=.venv --exclude=.magnolia \
        --exclude=.worktrees --exclude=node_modules --exclude=dist --exclude='*.egg-info' \
        --exclude=./projects --exclude=./opencode_cc_mem/projects \
        --exclude=./opencode_cc_mem/opencode.json -cf - . | tar -xf - -C "$checkout"
    chown -R "$ci_user:$ci_user" "$checkout"
    # Resolve HOME in the new user's shell.
    # shellcheck disable=SC2016
    exec runuser --login "$ci_user" --command \
        'exec bash "$HOME/Magnolia-AI/.github/scripts/new-user-path.sh" '"$mode"
fi

cd "$HOME/Magnolia-AI"
# A new user has a git clone on master: make the copied tree one.
git init -q -b master
git add -A
git -c user.name='CI user' -c user.email='ci-user@example.invalid' commit -q -m 'Checkout under test'
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
step_log="$scratch/step.log"
results=()
failed=0

print_command() {
    printf '+'
    printf ' %q' "$@"
    printf '\n'
}

run_step() {
    local name=$1 verify=$2 result=PASS
    shift 2
    printf '\n=== %s ===\n' "$name"
    print_command "$@"
    step_exit=0
    "$@" </dev/null >"$step_log" 2>&1 || step_exit=$?
    if [[ $verify == doctor_after_opencode ]]; then
        cat "$step_log"
    else
        tail -n 18 "$step_log"
    fi
    if ! "$verify"; then
        if [[ $verify == informational* ]]; then
            result=INFO
        else
            result=FAIL
            failed=1
            if [[ $verify != doctor_after_opencode ]]; then
                printf -- '--- full output of the failed step ---\n'
                cat "$step_log"
            fi
        fi
    fi
    printf '%s (command exit %s)\n' "$result" "$step_exit"
    results+=("$result|$name")
}

succeeded() { [[ $step_exit == 0 ]]; }
informational() { succeeded; }
installation_complete() { succeeded && grep -qF 'Installation complete' "$step_log"; }

capture_bash_event() {
    local demo="$scratch/capture"
    mkdir "$demo" || return
    printf 'Magnolia capture check\n'
    local log_bash=(.venv/bin/magnolia-memory log-bash \
        --project-dir "$demo" --working-dir "$PWD" \
        --command "printf 'Magnolia capture check\\n'" \
        --exit 0 --result-summary 'Magnolia capture check')
    print_command "${log_bash[@]}"
    "${log_bash[@]}" || return
    .venv/bin/python3 - "$demo" <<'PY'
import json
import pathlib
import sys

logs = (pathlib.Path(sys.argv[1]) / '.magnolia' / 'sessions').glob('*.jsonl')
for log in logs:
    for line in log.read_text().splitlines():
        event = json.loads(line)
        if event['event_type'] == 'bash_execution' and event['exit_code'] == 0:
            print('Recorded command found in', log)
            sys.exit(0)
sys.exit('No bash_execution event with exit code 0')
PY
}

doctor_before_opencode() {
    [[ $step_exit == 1 ]] &&
        grep -qE '^[[:space:]]*\[OK\][[:space:]]+Python ' "$step_log" &&
        grep -qE '^[[:space:]]*\[OK\][[:space:]]+Magnolia packages import cleanly' "$step_log" &&
        grep -qE '^[[:space:]]*\[FAIL\][[:space:]]+OpenCode v2 not found' "$step_log" &&
        ! grep -qF 'Traceback (most recent call last):' "$step_log"
}

install_pinned_opencode() (
    local arch asset reported version=2.3.0
    local bin_dir="$HOME/.local/share/magnolia-v2/bin"
    local release="https://github.com/sst/opencode/releases/download/v$version"
    case "$(uname -m)" in
        x86_64) arch=x64 ;;
        aarch64) arch=arm64 ;;
        *) printf 'Unsupported architecture: %s\n' "$(uname -m)" >&2; return 1 ;;
    esac
    asset="opencode-linux-$arch.tar.gz"
    cd "$scratch" || return
    curl -fsSLo "$asset" "$release/$asset" || return
    curl -fsSLo SHA256SUMS "$release/SHA256SUMS" || return
    awk -v asset="$asset" '$2 == asset' SHA256SUMS | sha256sum --check --strict - || return
    mkdir -p "$bin_dir" || return
    tar -xzf "$asset" -C "$bin_dir" opencode || return
    reported=$("$bin_dir/opencode" --version) || return
    printf '%s --version: %s\n' "$bin_dir/opencode" "$reported"
    [[ $reported == "$version" || $reported == "opencode v$version" ]]
)

doctor_after_opencode() {
    succeeded &&
        grep -qE '^[[:space:]]*\[OK\][[:space:]]+OpenCode ' "$step_log" &&
        ! grep -qE '\[FAIL\]|Traceback \(most recent call last\):' "$step_log"
}

# Resolve the launcher inside the new login shell.
# shellcheck disable=SC2016
find_launcher='
    link="$HOME/.local/bin/magnolia"
    test -L "$link" &&
        test "$(readlink -f "$link")" = "$PWD/opencode_cc_mem/softwares/bin/magnolia" &&
        test "$(command -v magnolia)" = "$link" && command -v magnolia'

finish() {
    printf '\n%-6s %s\n' Result Step
    for row in "${results[@]}"; do
        printf '%-6s %s\n' "${row%%|*}" "${row#*|}"
    done
    exit "$failed"
}

one_stop=opencode_cc_mem/softwares/bin/magnolia-install
pinned_opencode="$HOME/.local/share/magnolia-v2/bin/opencode"

informational_plan_changes_nothing() {
    succeeded && grep -qF 'Dry run complete. Nothing changed.' "$step_log" &&
        [[ ! -e .venv && ! -e $pinned_opencode && ! -e opencode_cc_mem/projects/ci_demo ]] &&
        [[ -z $(git status --porcelain) ]]
}

one_stop_complete() {
    succeeded && grep -qF 'Install complete.' "$step_log" &&
        [[ $("$pinned_opencode" --version) == *2.3.0* ]] &&
        [[ -d opencode_cc_mem/projects/ci_demo ]]
}

informational_plugin_built() {
    succeeded && grep -qF 'plugin:  built and installed' "$step_log"
}

if [[ $mode == one-stop ]]; then
    # The flags the README gives for containers and CI: no model question, no GUI, no service.
    container_flags=(--project ci_demo --no-model --no-desktop-app --no-desktop --no-autostart --no-launch)
    run_step 'Print the one-stop plan (informational)' informational_plan_changes_nothing \
        "$one_stop" --project ci_demo
    run_step 'One-stop install' one_stop_complete "$one_stop" --run "${container_flags[@]}"
    run_step 'Find linked launcher in a new login shell' succeeded bash -lc "$find_launcher"
    run_step 'Doctor after the one-stop install' doctor_after_opencode bash -lc 'magnolia doctor ci_demo'
    run_step 'Re-run the one-stop install' one_stop_complete "$one_stop" --run "${container_flags[@]}"
    run_step 'One-stop install with Node and the plugin build (informational)' informational_plugin_built \
        "$one_stop" --run --project ci_demo --no-model --no-desktop-app --no-autostart --no-launch
    finish
fi

run_step 'Install Magnolia' installation_complete ./install.sh --link
run_step 'Find linked launcher in a new login shell' succeeded bash -lc "$find_launcher"
run_step 'Check Python dependencies' succeeded .venv/bin/python3 -m pip check
run_step 'Show memory CLI help' succeeded .venv/bin/magnolia-memory --help
run_step 'Capture a bash_execution event without a model' succeeded capture_bash_event
run_step 'Re-run the installer' succeeded ./install.sh --link
run_step 'Show launcher help' succeeded bash -lc 'magnolia --help'
run_step 'Doctor before OpenCode' doctor_before_opencode bash -lc 'magnolia doctor ci_demo'
run_step 'Verify and install OpenCode 2.3.0' succeeded install_pinned_opencode
run_step 'Doctor after OpenCode' doctor_after_opencode bash -lc 'magnolia doctor ci_demo'
run_step 'Desktop preflight (informational)' informational \
    bash opencode_cc_mem/desktop_plugin/scripts/install-magnolia-desktop.sh --check
finish
