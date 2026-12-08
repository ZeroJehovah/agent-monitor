#!/usr/bin/env bash
set -euo pipefail
umask 077

# Restart a collector without systemd, retaining its private configuration.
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
command -v "$PYTHON_BIN" >/dev/null || fail "Python interpreter is unavailable"
export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/agent-monitor"
SERVER_ID="${AGENT_MONITOR_SERVER_ID:-$(hostname -s)}"

"$PYTHON_BIN" -m agent_monitor --stop --pid-file "$STATE_DIR/agent-monitor.pid"
exec "$PYTHON_BIN" -m agent_monitor \
  --serve --daemon --ws-enabled \
  --host "${AGENT_MONITOR_LOCAL_HOST:-127.0.0.1}" \
  --port "${AGENT_MONITOR_LOCAL_PORT:-8765}" \
  --server-id "$SERVER_ID" \
  --server-name "${AGENT_MONITOR_SERVER_NAME:-$SERVER_ID}" \
  --collector-url "$AGENT_MONITOR_AGGREGATOR_URL" \
  --collector-interval "${AGENT_MONITOR_COLLECTOR_INTERVAL:-0.5}" \
  --cache-seconds "${AGENT_MONITOR_LOCAL_CACHE_SECONDS:-0.05}" \
  --pid-file "$STATE_DIR/agent-monitor.pid" \
  --log-file "$STATE_DIR/agent-monitor.log"
