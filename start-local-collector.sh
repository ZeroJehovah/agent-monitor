#!/usr/bin/env bash
set -euo pipefail
umask 077

# Restart a collector without systemd, retaining its private configuration.
# With AGENT_MONITOR_FOREGROUND=1 the collector runs in the foreground so a
# supervisor (a systemd user unit) owns and restarts the process.
REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="${AGENT_MONITOR_ENV_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/agent-monitor/collector.env}"

fail() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[[ -r "$CONFIG_FILE" ]] || fail "collector configuration is missing: $CONFIG_FILE"
set -a
source "$CONFIG_FILE"
set +a

[[ "${AGENT_MONITOR_COLLECTOR_ENABLED:-1}" == "1" ]] || fail "collector is disabled in its configuration"
[[ -n "${AGENT_MONITOR_AGGREGATOR_URL:-}" ]] || fail "AGENT_MONITOR_AGGREGATOR_URL is required"
[[ "$AGENT_MONITOR_AGGREGATOR_URL" =~ ^https?:// ]] || fail "aggregator URL must use HTTP or HTTPS"
[[ -n "${AGENT_MONITOR_COLLECTOR_TOKEN:-}" ]] || fail "AGENT_MONITOR_COLLECTOR_TOKEN is required"

PYTHON_BIN="${AGENT_MONITOR_PYTHON:-python3}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/agent-monitor"
SERVER_ID="${AGENT_MONITOR_SERVER_ID:-$(hostname -s)}"
FOREGROUND="${AGENT_MONITOR_FOREGROUND:-0}"

if [[ "$FOREGROUND" != "1" ]]; then
  # Refuse to fight the supervised systemd unit for the same PID file and port.
  SUPERVISED_PID="$(cat "$STATE_DIR/agent-monitor.pid" 2>/dev/null || true)"
  CGROUP_ROOT="${AGENT_MONITOR_CGROUP_ROOT:-/proc}"
  if [[ "$SUPERVISED_PID" =~ ^[0-9]+$ ]] &&
    grep -qa 'agent-monitor-collector\.service' "$CGROUP_ROOT/$SUPERVISED_PID/cgroup" 2>/dev/null; then
    fail "collector is supervised by agent-monitor-collector.service; run: systemctl --user restart agent-monitor-collector.service"
  fi
fi

command -v "$PYTHON_BIN" >/dev/null || fail "Python interpreter is unavailable"
export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

ARGS=(
  --serve
  --ws-enabled
  --host "${AGENT_MONITOR_LOCAL_HOST:-127.0.0.1}"
  --port "${AGENT_MONITOR_LOCAL_PORT:-8765}"
  --server-id "$SERVER_ID"
  --server-name "${AGENT_MONITOR_SERVER_NAME:-$SERVER_ID}"
  --collector-url "$AGENT_MONITOR_AGGREGATOR_URL"
  --collector-interval "${AGENT_MONITOR_COLLECTOR_INTERVAL:-0.5}"
  --cache-seconds "${AGENT_MONITOR_LOCAL_CACHE_SECONDS:-0.05}"
  --pid-file "$STATE_DIR/agent-monitor.pid"
)

if [[ "$FOREGROUND" == "1" ]]; then
  exec "$PYTHON_BIN" -m agent_monitor "${ARGS[@]}"
fi

"$PYTHON_BIN" -m agent_monitor --stop --pid-file "$STATE_DIR/agent-monitor.pid"
exec "$PYTHON_BIN" -m agent_monitor \
  --daemon \
  "${ARGS[@]}" \
  --log-file "$STATE_DIR/agent-monitor.log"
