#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/app/msgflowtrading}"
SOURCE_DIR="${SOURCE_DIR:-}"
DEPLOY_COMMIT="${DEPLOY_COMMIT:-}"
SERVICE="${SERVICE:-msgflow-dynamic-worker.service}"
WEBHOOK_SERVICE="${WEBHOOK_SERVICE:-msgflow-webhook.service}"
LOCK_FILE="/run/msgflowtrading-deploy.lock"
BACKUP_ROOT="/app/backups/trading-deploy"
STAMP="$(date +%Y%m%d_%H%M%S)"

exec 9>"$LOCK_FILE"

# ---------------------------------------------------------------------------
# 2026-12-17: production releases are CI-only.
#
# This script is the one place that stops services, swaps the checkout and
# starts them again. Every hand-run path (the webhook's /deploy/manual, an
# operator typing it from a shell) used to reach it as well. A release that
# skips the gate - unit tests, the ledger check, the staged source - is a
# release nobody verified, so the script now refuses unless the caller says
# it is the GitHub Actions job.
#
# CI sets MSGFLOW_CI_RELEASE=1 in the `Deploy latest master on server` step.
# If that is missing, print what to do instead of guessing:
# ---------------------------------------------------------------------------
if [[ "${MSGFLOW_CI_RELEASE:-}" != "1" ]]; then
  cat >&2 <<'MSG'
trading-deploy.sh refused: manual deployment is disabled.
Production is released by CI only. Push to master and let the
`Deploy Trading` workflow run, or start that workflow by hand from the
Actions tab (workflow_dispatch). If you are the CI job and see this
message, export MSGFLOW_CI_RELEASE=1 before calling the script.
MSG
  exit 3
fi

flock -n 9 || { echo "deployment already running" >&2; exit 2; }

log() { printf '[trading-deploy] %s\n' "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

if [[ -n "$SOURCE_DIR" ]]; then
  [[ -d "$SOURCE_DIR" ]] || die "$SOURCE_DIR is not a deployment source"
else
  [[ -d "$APP_DIR/.git" ]] || die "$APP_DIR is not a Git checkout"
fi

mkdir -p "$BACKUP_ROOT" "$APP_DIR/tmp_state" "$APP_DIR/logs"
STATE_BACKUP="$BACKUP_ROOT/$STAMP"
mkdir -p "$STATE_BACKUP"
chmod 700 "$STATE_BACKUP"
RUNTIME_SOURCE_BACKUP="$STATE_BACKUP/runtime-source"
RUNTIME_SOURCE_EXCLUDES=(
  --exclude='.git/'
  --exclude='.env'
  --exclude='sync_config.json'
  --exclude='tmp_state/'
  --exclude='logs/'
  --exclude='.deployed_commit'
)

SERVICE_WAS_ACTIVE=0
WEBHOOK_WAS_ACTIVE=0
if systemctl is-active --quiet "$SERVICE"; then SERVICE_WAS_ACTIVE=1; fi
if systemctl is-active --quiet "$WEBHOOK_SERVICE"; then WEBHOOK_WAS_ACTIVE=1; fi
OLD_HEAD=""
if [[ -d "$APP_DIR/.git" ]]; then
  OLD_HEAD="$(git -C "$APP_DIR" rev-parse HEAD 2>/dev/null || true)"
fi
SERVICES_STOPPED=0
DEPLOY_OK=0

restore_failed_deploy() {
  local rc="$1"
  set +e
  log "deployment failed; restoring the previous runtime state"
  if (( SERVICES_STOPPED == 1 )); then
    systemctl stop "$SERVICE" "$WEBHOOK_SERVICE" >/dev/null 2>&1 || true
    pkill -TERM -f "$APP_DIR/(msgflow_dynamic_worker|msgflowtrading|msgflow_worker|ocr_queue_consumer)\.py" >/dev/null 2>&1 || true
    sleep 2
    pkill -KILL -f "$APP_DIR/(msgflow_dynamic_worker|msgflowtrading|msgflow_worker|ocr_queue_consumer)\.py" >/dev/null 2>&1 || true
    if [[ -z "$SOURCE_DIR" && -n "$OLD_HEAD" && -d "$APP_DIR/.git" ]]; then
      git -C "$APP_DIR" reset --hard "$OLD_HEAD" >>"$STATE_BACKUP/rollback.log" 2>&1 || true
    fi
    for item in .env sync_config.json; do
      if [[ -e "$STATE_BACKUP/$item" ]]; then
        rm -rf "$APP_DIR/$item"
        cp -a "$STATE_BACKUP/$item" "$APP_DIR/" || true
      fi
    done
    if [[ -d "$STATE_BACKUP/tmp_state" ]]; then
      mkdir -p "$APP_DIR/tmp_state"
      rsync -a \
        --exclude='*.lease.json' \
        --exclude='*.lease.lock' \
        --exclude='*.stale.*' \
        --exclude='*.tmp' \
        "$STATE_BACKUP/tmp_state/" "$APP_DIR/tmp_state/" || true
    fi
    if [[ -d "$RUNTIME_SOURCE_BACKUP" ]]; then
      if ! rsync -a --delete "${RUNTIME_SOURCE_EXCLUDES[@]}" \
        "$RUNTIME_SOURCE_BACKUP/" "$APP_DIR/"; then
        log "ERROR: source rollback failed; services will remain stopped"
        return "$rc"
      fi
    fi
    if (( MEMORY_DROPIN_TOUCHED == 1 )); then
      if (( OLD_MEMORY_DROPIN == 1 )); then
        mkdir -p "$MEMORY_DROPIN_DIR" >/dev/null 2>&1 || true
        install -m 644 -o root -g root "$MEMORY_DROPIN_BACKUP" "$MEMORY_DROPIN" >/dev/null 2>&1 || true
      else
        rm -f "$MEMORY_DROPIN" >/dev/null 2>&1 || true
      fi
    fi
    if [[ -e "$STATE_BACKUP/.deployed_commit" ]]; then
      cp -a "$STATE_BACKUP/.deployed_commit" "$APP_DIR/.deployed_commit" || {
        log "ERROR: deployment marker rollback failed; services will remain stopped"
        return "$rc"
      }
    else
      rm -f "$APP_DIR/.deployed_commit"
    fi
    chmod 600 "$APP_DIR/.env" 2>/dev/null || true
    chown -R root:root "$APP_DIR" >/dev/null 2>&1 || true
    systemctl daemon-reload >/dev/null 2>&1 || true
    if (( WEBHOOK_WAS_ACTIVE == 1 )); then systemctl start "$WEBHOOK_SERVICE" >/dev/null 2>&1 || true; fi
    if (( SERVICE_WAS_ACTIVE == 1 )); then systemctl start "$SERVICE" >/dev/null 2>&1 || true; fi
    sleep 5
    log "rollback service states: worker=$(systemctl is-active "$SERVICE" 2>/dev/null || true) webhook=$(systemctl is-active "$WEBHOOK_SERVICE" 2>/dev/null || true)"
  else
    log "services were not stopped; leaving the running version untouched"
  fi
  return "$rc"
}

trap 'rc=$?; if (( rc != 0 && DEPLOY_OK == 0 )); then restore_failed_deploy "$rc"; fi; exit "$rc"' EXIT

DEPENDENCY_SOURCE="$APP_DIR"
if [[ -n "$SOURCE_DIR" ]]; then DEPENDENCY_SOURCE="$SOURCE_DIR"; fi

MEMORY_DROPIN_DIR="/etc/systemd/system/${SERVICE}.d"
MEMORY_DROPIN="$MEMORY_DROPIN_DIR/10-memory.conf"
MEMORY_DROPIN_BACKUP="$STATE_BACKUP/10-memory.conf"
OLD_MEMORY_DROPIN=0
MEMORY_DROPIN_TOUCHED=0
if [[ -f "$DEPENDENCY_SOURCE/requirements.txt" ]]; then
  log "installing and verifying Python dependencies before stopping services"
  if ! python3 -m pip install --break-system-packages --disable-pip-version-check --no-input -r "$DEPENDENCY_SOURCE/requirements.txt" >>"$STATE_BACKUP/pip-install.log" 2>&1; then
    log "ERROR: pip install failed; see $STATE_BACKUP/pip-install.log"
    die "dependency install failed"
  fi
  if ! python3 -c "import requests, PIL, cv2, flask, bs4, numpy, sqlalchemy, psycopg" >>"$STATE_BACKUP/pip-install.log" 2>&1; then
    log "ERROR: dependency import verification failed; see $STATE_BACKUP/pip-install.log"
    die "dependency verification failed"
  fi
  log "python dependencies installed and verified"
fi

log "backing up active source tree before deployment"
mkdir -p "$RUNTIME_SOURCE_BACKUP"
chmod 700 "$RUNTIME_SOURCE_BACKUP"
rsync -a "${RUNTIME_SOURCE_EXCLUDES[@]}" "$APP_DIR/" "$RUNTIME_SOURCE_BACKUP/" || \
  die "could not back up active source tree"
if [[ -e "$APP_DIR/.deployed_commit" ]]; then
  cp -a "$APP_DIR/.deployed_commit" "$STATE_BACKUP/.deployed_commit" || \
    die "could not back up deployment marker"
fi
if [[ -e "$MEMORY_DROPIN" ]]; then
  cp -a "$MEMORY_DROPIN" "$MEMORY_DROPIN_BACKUP" || \
    die "could not back up memory drop-in"
  OLD_MEMORY_DROPIN=1
fi

log "stopping services"
systemctl stop "$SERVICE" "$WEBHOOK_SERVICE" || true
SERVICES_STOPPED=1
pkill -TERM -f "$APP_DIR/(msgflow_dynamic_worker|msgflowtrading|msgflow_worker|ocr_queue_consumer)\.py" || true
for _ in {1..20}; do
  pgrep -af "$APP_DIR/(msgflow_dynamic_worker|msgflowtrading|msgflow_worker|ocr_queue_consumer)\.py" >/dev/null || break
  sleep 1
done
pkill -KILL -f "$APP_DIR/(msgflow_dynamic_worker|msgflowtrading|msgflow_worker|ocr_queue_consumer)\.py" || true

if [[ -d "$APP_DIR/tmp_state" ]]; then
  find "$APP_DIR/tmp_state" -maxdepth 1 -type f \
    \( -name '*.lease.json' -o -name '*.lease.lock' -o -name '*.stale.*' -o -name '*.tmp' \) \
    -delete || log "warning: could not clean ephemeral tmp_state files"
fi

for item in .env sync_config.json; do
  if [[ -e "$APP_DIR/$item" ]]; then
    cp -a "$APP_DIR/$item" "$STATE_BACKUP/" || {
      log "warning: could not back up $APP_DIR/$item; continuing with stopped services"
    }
  fi
done
if [[ -d "$APP_DIR/tmp_state" ]]; then
  mkdir -p "$STATE_BACKUP/tmp_state"
  rsync -a \
    --exclude='*.lease.json' \
    --exclude='*.lease.lock' \
    --exclude='*.stale.*' \
    --exclude='*.tmp' \
    "$APP_DIR/tmp_state/" "$STATE_BACKUP/tmp_state/" || {
      log "warning: could not fully back up persistent tmp_state; continuing with stopped services"
    }
fi

if [[ -n "$SOURCE_DIR" ]]; then
  log "syncing staged source $SOURCE_DIR"
  rsync -a --exclude=.env --exclude=sync_config.json --exclude=tmp_state/ --exclude=logs/ "$SOURCE_DIR/" "$APP_DIR/"
else
  log "fetching origin/master"
  git -C "$APP_DIR" fetch --prune origin master
  git -C "$APP_DIR" reset --hard origin/master
fi

for item in .env sync_config.json; do
  if [[ -e "$STATE_BACKUP/$item" ]]; then
    rm -rf "$APP_DIR/$item"
    cp -a "$STATE_BACKUP/$item" "$APP_DIR/"
  fi
done
if [[ -d "$STATE_BACKUP/tmp_state" ]]; then
  mkdir -p "$APP_DIR/tmp_state"
  rsync -a \
    --exclude='*.lease.json' \
    --exclude='*.lease.lock' \
    --exclude='*.stale.*' \
    --exclude='*.tmp' \
    "$STATE_BACKUP/tmp_state/" "$APP_DIR/tmp_state/"
fi

chmod 600 "$APP_DIR/.env" 2>/dev/null || true
chown -R root:root "$APP_DIR"

# Install the worker memory cap as a systemd drop-in.  The directory may also
# contain env.conf; never read, print, replace or remove those sibling files.
MEMORY_DROPIN_SOURCE="$DEPENDENCY_SOURCE/deploy/systemd/msgflow-dynamic-worker.service.d/10-memory.conf"
test -f "$MEMORY_DROPIN_SOURCE" || die "memory drop-in source is missing: $MEMORY_DROPIN_SOURCE"
mkdir -p "$MEMORY_DROPIN_DIR"
MEMORY_DROPIN_TOUCHED=1
install -m 644 -o root -g root "$MEMORY_DROPIN_SOURCE" "/etc/systemd/system/${SERVICE}.d/10-memory.conf.new" || \
  die "could not stage worker memory drop-in"
test -s "/etc/systemd/system/${SERVICE}.d/10-memory.conf.new" || \
  die "staged worker memory drop-in is empty"
mv -f "/etc/systemd/system/${SERVICE}.d/10-memory.conf.new" "$MEMORY_DROPIN" || \
  die "could not promote worker memory drop-in"
systemctl daemon-reload
memory_high="$(systemctl show "$SERVICE" -p MemoryHigh --value)"
memory_max="$(systemctl show "$SERVICE" -p MemoryMax --value)"
if [[ -z "$memory_high" || "$memory_high" == "infinity" ]]; then
  die "MemoryHigh is unbounded for $SERVICE: ${memory_high:-unset}"
fi
if [[ -z "$memory_max" || "$memory_max" == "infinity" ]]; then
  die "MemoryMax is unbounded for $SERVICE: ${memory_max:-unset}"
fi
log "memory limits active: MemoryHigh=$memory_high MemoryMax=$memory_max"
systemctl start "$WEBHOOK_SERVICE" "$SERVICE"
sleep 8
systemctl is-active --quiet "$SERVICE" || { journalctl -u "$SERVICE" -n 80 --no-pager; die "$SERVICE failed"; }
systemctl is-active --quiet "$WEBHOOK_SERVICE" || { journalctl -u "$WEBHOOK_SERVICE" -n 80 --no-pager; die "$WEBHOOK_SERVICE failed"; }
if [[ -n "$DEPLOY_COMMIT" ]]; then
  echo "$DEPLOY_COMMIT" > "$APP_DIR/.deployed_commit"
  log "deployed $DEPLOY_COMMIT"
else
  log "deployed $(git -C "$APP_DIR" rev-parse --short HEAD 2>/dev/null || echo staged-source)"
fi
DEPLOY_OK=1
log "worker and webhook are active"
