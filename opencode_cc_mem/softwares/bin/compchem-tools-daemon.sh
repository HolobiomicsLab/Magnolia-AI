#!/usr/bin/env bash
# Supervisor for the compchem-tools MCP server running as an HTTP daemon
# (fastmcp streamable-http on 127.0.0.1, per-tree port: master 8001,
# non-master trees 8011 — see PORT below).
#
# Why a daemon instead of opencode-spawned stdio:
#   opencode aborts tool calls by closing the stdio pipe; the serve-loop
#   watchdog (server.py:_serve_resilient) then sees near-instant disconnects
#   and exits, and opencode never respawns a dropped *local* MCP server —
#   every compchem-tools tool vanishes for the session. As a remote HTTP
#   server the process outlives client aborts, and this supervisor restarts
#   it if it ever does die. opencode.json declares it as
#   {"type": "remote", "url": "http://127.0.0.1:<port>/mcp"} with the port
#   rendered by the `magnolia` wrapper to match this script's choice.
#
# Usage:
#   compchem-tools-daemon.sh start | stop | status | restart
#
# The `magnolia` launch wrapper calls `start` automatically before exec'ing
# opencode (idempotent, ~instant when already running), so no manual step is
# needed in day-to-day use.
#
# NOTE: MAGNOLIA_PROJECT_DIR comes from the caller's environment (the `magnolia`
# wrapper exports it) and defaults to projects/communication. It only pins the
# background poller's default project — tools accept project_dir per-call.

set -u
# softwares/bin/<script> → three levels up = repo root (…/project_magnolia).
# Two levels up would be opencode_cc_mem itself — the .venv and opencode_cc_mem/
# subdir paths below would then double up (bug fixed 2026-08-19).
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
if [ -n "${MAGNOLIA_PYTHON:-}" ]; then
  PY="$MAGNOLIA_PYTHON"
elif [ -x "$ROOT/.venv/bin/python3" ]; then
  PY="$ROOT/.venv/bin/python3"
elif [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python3" ]; then
  PY="$VIRTUAL_ENV/bin/python3"
else
  PY="$(command -v python3 2>/dev/null || echo "$ROOT/.venv/bin/python3")"
fi
# Shared mode (MAGNOLIA_TOOLS_SHARED=1): one daemon per tree serves every
# project; the server binds the project per request (X-Magnolia-Project-Dir
# header or the /p/<name>/mcp route). One tree port (the base). The owner
# sidecar names the tree so a project-pinned daemon or another tree refuses
# to attach to it.
SHARED="${MAGNOLIA_TOOLS_SHARED:-0}"

# Deterministic per-project port. The daemon bakes MAGNOLIA_PROJECT_DIR into a
# long-lived supervisor, so two projects must never share a port (2026-10-05
# cross-tree mix, 2026-11-10 cross-project mix). Bases: master v1 8001,
# non-master v1 8101, v2 8201. Keep in sync with tools_port_for_project() in
# the `magnolia` wrapper. COMPCHEM_TOOLS_PORT still overrides.
project_port() {
  local project="$1" base="$2" hash
  hash="$(printf '%s' "$project" | cksum | awk '{print $1}')"
  echo $((base + hash % 90))
}
DAEMON_BRANCH="$(git -C "$ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo master)"
BASE_PORT=8001
[ "$DAEMON_BRANCH" = "master" ] || BASE_PORT=8101
[ "${MAGNOLIA_OPENCODE_V2:-}" = "1" ] && BASE_PORT=8201
if [ "$SHARED" = "1" ]; then
  PROJECT_DIR=""
  PROJECT_NAME="shared:$(cd "$ROOT" && pwd -P)"
  PORT="${COMPCHEM_TOOLS_PORT:-$BASE_PORT}"
else
  PROJECT_DIR="${MAGNOLIA_PROJECT_DIR:-projects/communication}"
  PROJECT_NAME="$(basename "$PROJECT_DIR")"
  PORT="${COMPCHEM_TOOLS_PORT:-$(project_port "$PROJECT_NAME" "$BASE_PORT")}"
fi
HOST="127.0.0.1"
LOG_DIR="$ROOT/opencode_cc_mem/logs"
OUT_LOG="$LOG_DIR/compchem-tools-http.log"
PIDFILE="${XDG_RUNTIME_DIR:-/tmp}/compchem-tools-daemon-${PORT}.pid"
# The daemon bakes MAGNOLIA_PROJECT_DIR into a long-lived process. The pidfile
# alone says only "a supervisor is alive on this port"; the sidecar records
# which project owns it, so a second project cannot silently attach.
OWNERFILE="${PIDFILE%.pid}.project"

owner() {
  cat "$OWNERFILE" 2>/dev/null || true
}

# Owner of a live supervisor: the sidecar when present, otherwise the
# MAGNOLIA_PROJECT_DIR in its environment (daemons started before the sidecar).
owner_of_pid() {
  local pid="$1" proj=""
  if [ -r "/proc/$pid/environ" ]; then
    proj="$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | sed -n 's/^MAGNOLIA_PROJECT_DIR=//p' | head -1)"
  fi
  if [ -n "$proj" ]; then
    basename "$proj"
    return 0
  fi
  owner
}

is_up() {
  # Proxy-proof liveness: OUR supervisor process must be alive. HTTP port
  # checks are unreliable here — a transparent proxy (Clash TUN) can answer
  # for 127.0.0.1 even when nothing listens locally, producing a false
  # "already running" that prevents the supervisor from ever starting
  # (observed 2026-08-19).
  if [ -f "$PIDFILE" ]; then
    sup="$(cat "$PIDFILE" 2>/dev/null)"
    [ -n "$sup" ] && kill -0 "$sup" 2>/dev/null && return 0
  fi
  return 1
}

port_up() {
  # Readiness only (used in the start() wait loop). Best-effort: a
  # transparent proxy may answer even when the server is down, so start()
  # pairs this with is_up(). Overwrite $code on curl failure rather than
  # appending `|| echo 000` inside $(...), because curl already prints "000"
  # on ECONNREFUSED and appending produced "000000" != "000".
  local code
  code="$(curl --noproxy '*' -s -o /dev/null -w "%{http_code}" --max-time 2 "http://$HOST:$PORT/" 2>/dev/null)" || code="000"
  [ -n "$code" ] && [ "$code" != "000" ]
}

status() {
  if is_up; then
    echo "compchem-tools MCP daemon: UP (supervisor pid $(cat "$PIDFILE")) on http://$HOST:$PORT/mcp"
    return 0
  fi
  echo "compchem-tools MCP daemon: DOWN (no supervisor process)"
  return 1
}

start() {
  if is_up; then
    held="$(owner_of_pid "$(cat "$PIDFILE")")"
    if [ -n "$held" ] && [ "$held" != "$PROJECT_NAME" ]; then
      echo "error: port $PORT is held by project '$held' (supervisor pid $(cat "$PIDFILE")); refusing to attach '$PROJECT_NAME'. Give this project its own port with MAGNOLIA_TOOLS_PORT." >&2
      return 1
    fi
    echo "already running (supervisor pid $(cat "$PIDFILE")) on http://$HOST:$PORT/mcp"
    return 0
  fi
  # No live Magnolia supervisor. If something still answers on the port, it is
  # not ours: starting here would attach to a foreign server and report success.
  if port_up; then
    echo "error: port $PORT answers but no Magnolia supervisor owns it; refusing to start '$PROJECT_NAME'." >&2
    return 1
  fi
  # Clear stale pidfile/owner from a dead supervisor.
  rm -f "$PIDFILE" "$OWNERFILE"
  if [ -z "$PY" ] || [ ! -x "$PY" ]; then
    echo "error: python interpreter not found or not executable: ${PY:-<unset>} (set MAGNOLIA_PYTHON or create $ROOT/.venv)" >&2
    return 1
  fi
  mkdir -p "$LOG_DIR"
  # Supervisor loop: restart the server if it ever exits (crash or wedge).
  # Runs as its own session leader so it survives logout. Pass env directly
  # rather than interpolating into shell strings; use portable UTC ISO-8601
  # timestamps (BSD/macOS `date` rejects GNU `date -Is`).
  LOOP='
    cd "$MAGNOLIA_ROOT/opencode_cc_mem" || exit 1
    echo "[supervisor] $(date -u +%Y-%m-%dT%H:%M:%SZ) start" >> "$COMPCHEM_TOOLS_OUT_LOG"
    while true; do
      "$COMPCHEM_TOOLS_PY" -m compchem_tools.server >> "$COMPCHEM_TOOLS_OUT_LOG" 2>&1
      rc=$?
      echo "[supervisor] $(date -u +%Y-%m-%dT%H:%M:%SZ) server exited rc=$rc; restarting in 2s" >> "$COMPCHEM_TOOLS_OUT_LOG"
      sleep 2
    done
  '
  # `setsid(1)` is util-linux and does not exist on macOS. Fall back to
  # Python's os.setsid() + os.execvp(), which preserves the same PID as the
  # new session leader so $PIDFILE and `stop` (kill -- -$sup) work identically.
  if command -v setsid >/dev/null 2>&1; then
    MAGNOLIA_ROOT="$ROOT" \
    MAGNOLIA_RULES_DIR="rules" \
    MAGNOLIA_PROJECT_DIR="$PROJECT_DIR" \
    MAGNOLIA_TOOLS_SHARED="$SHARED" \
    COMPCHEM_TOOLS_TRANSPORT="http" \
    COMPCHEM_TOOLS_HOST="$HOST" \
    COMPCHEM_TOOLS_PORT="$PORT" \
    COMPCHEM_TOOLS_PY="$PY" \
    COMPCHEM_TOOLS_OUT_LOG="$OUT_LOG" \
    PYTHONPATH="${PYTHONPATH:-}" \
    PATH="$ROOT/opencode_cc_mem/softwares/bin:$PATH" \
      setsid bash -c "$LOOP" </dev/null >/dev/null 2>&1 &
  else
    MAGNOLIA_ROOT="$ROOT" \
    MAGNOLIA_RULES_DIR="rules" \
    MAGNOLIA_PROJECT_DIR="$PROJECT_DIR" \
    MAGNOLIA_TOOLS_SHARED="$SHARED" \
    COMPCHEM_TOOLS_TRANSPORT="http" \
    COMPCHEM_TOOLS_HOST="$HOST" \
    COMPCHEM_TOOLS_PORT="$PORT" \
    COMPCHEM_TOOLS_PY="$PY" \
    COMPCHEM_TOOLS_OUT_LOG="$OUT_LOG" \
    PYTHONPATH="${PYTHONPATH:-}" \
    PATH="$ROOT/opencode_cc_mem/softwares/bin:$PATH" \
      "$PY" -c 'import os, sys
try:
    os.setsid()
except OSError:
    pass
os.execvp(sys.argv[1], sys.argv[1:])' bash -c "$LOOP" </dev/null >/dev/null 2>&1 &
  fi
  sup_pid=$!
  echo "$sup_pid" > "$PIDFILE"
  printf '%s\n' "$PROJECT_NAME" > "$OWNERFILE"
  # Give a broken launcher a moment to exit before probing, so a transparent
  # proxy answering port_up() cannot race ahead of a dying supervisor.
  sleep 0.2
  wait_s="${COMPCHEM_TOOLS_WAIT_SECONDS:-30}"
  for _ in $(seq 1 "$wait_s"); do
    if ! is_up; then
      rm -f "$PIDFILE"
      echo "error: compchem-tools supervisor exited immediately (pid $sup_pid); check $OUT_LOG" >&2
      return 1
    fi
    if port_up; then
      if is_up; then
        echo "started: supervisor pid=$sup_pid, http://$HOST:$PORT/mcp"
        return 0
      fi
      rm -f "$PIDFILE"
      echo "error: compchem-tools supervisor died during startup (pid $sup_pid); check $OUT_LOG" >&2
      return 1
    fi
    sleep 1
  done
  if ! is_up; then
    rm -f "$PIDFILE"
    echo "error: compchem-tools supervisor is not running; check $OUT_LOG" >&2
    return 1
  fi
  echo "error: supervisor pid=$sup_pid running but port $HOST:$PORT not answering after ${wait_s}s; check $OUT_LOG" >&2
  return 1
}

stop() {
  if [ -f "$PIDFILE" ]; then
    sup="$(cat "$PIDFILE" 2>/dev/null || true)"
    if [ -n "${sup:-}" ]; then
      held="$(owner_of_pid "$sup")"
      if [ -n "$held" ] && [ "$held" != "$PROJECT_NAME" ]; then
        echo "error: refusing to stop the daemon for '$held' (supervisor pid $sup) from '$PROJECT_NAME'." >&2
        return 1
      fi
      kill "$sup" 2>/dev/null || true
      # The supervisor is a session leader (setsid): killing its process
      # group takes the `env ... compchem_tools.server` child with it.
      # Scoped by pidfile — never pkill globally (a global pkill would kill
      # the live daemon's server on 8001 when stopping this instance).
      kill -- "-$sup" 2>/dev/null || true
    fi
    rm -f "$PIDFILE" "$OWNERFILE"
  fi
  sleep 1
  if is_up; then echo "still up?"; return 1; fi
  echo "stopped"
}

case "${1:-}" in
  start)   start ;;
  stop)    stop ;;
  restart) stop; start ;;
  status)  status ;;
  *) echo "usage: $0 {start|stop|status|restart}"; exit 2 ;;
esac
