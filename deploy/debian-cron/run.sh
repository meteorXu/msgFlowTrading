#!/usr/bin/env bash
# run.sh - cron entry for msgFlowWeb /api/cron/* routes
# Usage: run.sh <task> [extra-query]
#   task:    brief | research-digest | wordcloud | media-summaries
#   extra:   optional URL query (e.g. force=0 to use cache, force=1 to regenerate)
#
# Environment overrides:
#   BASE_URL    default https://www.msgflow.vip
#   SECRET_FILE default /etc/msgflow-cron.secret
#   LOG_FILE    default /var/log/msgflow-cron.log
#   TIMEOUT     default 320 (research-digest 的 300s + buffer)

set -uo pipefail

TASK="${1:-}"
EXTRA="${2:-}"
BASE_URL="${BASE_URL:-https://www.msgflow.vip}"
SECRET_FILE="${SECRET_FILE:-/etc/msgflow-cron.secret}"
LOG_FILE="${LOG_FILE:-/var/log/msgflow-cron.log}"
TIMEOUT="${TIMEOUT:-320}"

if [[ -z "$TASK" ]]; then
    echo "usage: $0 <task> [extra-query]" >&2
    echo "  task: brief | research-digest | wordcloud | media-summaries" >&2
    exit 2
fi

if [[ ! -r "$SECRET_FILE" ]]; then
    echo "[$(date -Iseconds)] ERROR: cannot read $SECRET_FILE" | tee -a "$LOG_FILE" >&2
    exit 3
fi

SECRET=$(cat "$SECRET_FILE")
URL="$BASE_URL/api/cron/$TASK"
[[ -n "$EXTRA" ]] && URL="$URL?$EXTRA"

TS=$(date '+%Y-%m-%d %H:%M:%S%z')
echo "[$TS] -> $TASK ${EXTRA:+($EXTRA)}" >> "$LOG_FILE"

START=$(date +%s)
TMP=$(mktemp)
HTTP_CODE=$(curl -sS --max-time "$TIMEOUT" -X GET "$URL" \
    -H "Authorization: Bearer $SECRET" \
    -H "Content-Type: application/json" \
    -o "$TMP" -w "%{http_code}" 2>>"$LOG_FILE") || true
END=$(date +%s)
DUR=$((END - START))
BODY=$(cat "$TMP"); rm -f "$TMP"

if [[ "$HTTP_CODE" != "200" ]]; then
    echo "[$TS] $TASK FAIL http=$HTTP_CODE dur=${DUR}s body=$BODY" >> "$LOG_FILE"
    exit 1
fi

SUMMARY=$(printf '%s' "$BODY" | jq -r '"\(.ok // "?") | model=\(.model // "-") | err=\(.error // "-")"' 2>/dev/null || echo "raw: $BODY")
echo "[$TS] $TASK OK dur=${DUR}s $SUMMARY" >> "$LOG_FILE"
exit 0
