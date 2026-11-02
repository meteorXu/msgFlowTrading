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
log "stopping services"
systemctl stop "$SERVICE" "$WEBHOOK_SERVICE" || true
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
  # Leases and atomic-write leftovers are runtime coordination files. They are
  # intentionally not carried across a deployment and may disappear mid-copy.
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
# 安装 Python 依赖。此前部署完全不动依赖，requirements.txt 改了也不会生效，
# 服务器上的环境只能靠手工维护、无法复现。安装失败即中止部署（fail closed），
# 旧版本继续运行，而不是带着缺依赖的新代码上线。
if [ -f "$APP_DIR/requirements.txt" ]; then
  log "installing python dependencies"
  if ! python3 -m pip install --disable-pip-version-check --no-input -r "$APP_DIR/requirements.txt" >>"$STATE_BACKUP/pip-install.log" 2>&1; then
    log "ERROR: pip install failed; see $STATE_BACKUP/pip-install.log"
    die "dependency install failed"
  fi
  if ! python3 -c "import requests, PIL, cv2, flask, bs4, numpy, sqlalchemy, psycopg" >>"$STATE_BACKUP/pip-install.log" 2>&1; then
    log "ERROR: dependency import verification failed; see $STATE_BACKUP/pip-install.log"
    die "dependency verification failed"
  fi
  log "python dependencies installed and verified"
fi
chmod 600 "$APP_DIR/.env" 2>/dev/null || true
chown -R root:root "$APP_DIR"
systemctl daemon-reload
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
log "worker and webhook are active"
