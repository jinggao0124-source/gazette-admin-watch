#!/usr/bin/env bash
# Weekly top-up of Gazette administration notices (notice code 2410).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# Required: a real contact address or URL for the crawler's User-Agent.
: "${GAZETTE_CONTACT:?set GAZETTE_CONTACT to your email address or website}"
export GAZETTE_DB="${GAZETTE_DB:-$ROOT/data/gazette_admin.sqlite3}"

PYTHON="${PYTHON:-$ROOT/.venv/bin/python}"
LOOKBACK_DAYS="${LOOKBACK_DAYS:-14}"
INTERVAL="${GAZETTE_REQUEST_INTERVAL:-10}"

mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/update-$(date +%Y-%m-%d).log"

{
  echo "=== $(date -Is) weekly update starting ==="
  "$PYTHON" -m gazette_admin --interval "$INTERVAL" update \
      --lookback-days "$LOOKBACK_DAYS" --stop-outside-window
  "$PYTHON" -m gazette_admin status
  echo "=== $(date -Is) weekly update finished ==="
} >>"$LOG" 2>&1
