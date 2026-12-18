#!/usr/bin/env bash
# Creates a virtual environment, installs the connector, and starts snowqd if needed.
# Idempotent: does nothing if the daemon already responds (no extra browser prompts).
# The virtual environment, socket, and logs live alongside this file.
set -euo pipefail

D="$(cd "$(dirname "$0")" && pwd)"
VENV="$D/venv"
PY="$VENV/bin/python"

if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--setup" ]; }; then
  echo "Usage: $0 [--setup]" >&2
  exit 2
fi

if [ "${1:-}" = "--setup" ]; then
  [ -x "$PY" ] || { echo "creating virtual environment…"; python3 -m venv "$VENV"; }
  "$VENV/bin/pip" install -q --disable-pip-version-check snowflake-connector-python
  exit 0
fi

if [ -S "$D/snowqd.sock" ] && "$D/snowq" "SELECT 1" >/dev/null 2>&1; then
  echo "snowqd is already running ✓"
  exit 0
fi

if [ "$(uname -s)" = "Darwin" ] && [ -f "$HOME/Library/LaunchAgents/local.snowq.snowqd.plist" ]; then
  python3 "$D/service.py" start
else
  "$D/start.sh" --setup
  echo "starting snowqd — sign in through your browser (once)…"
  nohup "$PY" "$D/snowqd.py" >>"$D/snowqd.out" 2>&1 &
  echo "  pid $!"
fi

for _ in $(seq 1 90); do
  if [ -S "$D/snowqd.sock" ] && "$D/snowq" "SELECT 1" >/dev/null 2>&1; then
    echo "snowqd is ready ✓"
    exit 0
  fi
  sleep 2
done
echo "snowqd failed to start — logs: $D/snowqd.log / $D/snowqd.out" >&2
exit 1
