#!/usr/bin/env bash
# deploy.sh â€” update dependencies, fix ownership, restart systemd service, and verify health on Plesk VPS.
set -Eeuo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"

SERVICE_NAME="${SERVICE_NAME:-stpetebjj-web}"
SITE_USER="${SITE_USER:-tampabusinesswebsites}"
SITE_GROUP="${SITE_GROUP:-psacln}"
PORT="${PORT:-8196}"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3.12}"

log() { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }

# 1. Backup existing SQLite database before restart
mkdir -p "$APP_DIR/backups" "$APP_DIR/data" "$APP_DIR/static/uploads/admin"
if [ -f "$APP_DIR/data/stpetebjj.db" ]; then
  STAMP="$(date +%Y%m%d_%H%M%S)"
  cp -p "$APP_DIR/data/stpetebjj.db" "$APP_DIR/backups/pre-deploy-${STAMP}.db"
  log "Backed up SQLite DB to backups/pre-deploy-${STAMP}.db"
  # Keep last 15 pre-deploy backups
  ls -1t "$APP_DIR/backups"/pre-deploy-*.db 2>/dev/null | tail -n +16 | xargs -r rm -f
fi

# 2. Ensure Python 3.12 virtualenv & install dependencies
if [ ! -x "$APP_DIR/venv/bin/python" ]; then
  log "Creating Python 3.12 virtual environment"
  "$PYTHON_BIN" -m venv "$APP_DIR/venv"
fi

log "Installing Python requirements"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

# 3. Fix ownership so the systemd service (running as SITE_USER) can write SQLite, backups, and uploads
if [ "$(id -u)" = "0" ]; then
  log "Setting ownership ($SITE_USER:$SITE_GROUP)"
  chown -R "$SITE_USER:$SITE_GROUP" "$APP_DIR/data" "$APP_DIR/backups" "$APP_DIR/static/uploads"
  if [ -f "$APP_DIR/.env" ]; then
    chown "$SITE_USER:$SITE_GROUP" "$APP_DIR/.env"
    chmod 600 "$APP_DIR/.env"
  fi
fi

# 4. Restart systemd service
if systemctl list-unit-files | grep -q "^${SERVICE_NAME}.service"; then
  log "Restarting ${SERVICE_NAME}.service"
  systemctl restart "$SERVICE_NAME"
else
  echo "[warn] ${SERVICE_NAME}.service not installed yet â€” skipping restart"
  exit 0
fi

# 5. Local health check
log "Checking http://127.0.0.1:${PORT}/"
for i in $(seq 1 15); do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://127.0.0.1:${PORT}/" || true)"
  if [ "$code" = "200" ]; then
    printf '\033[1;32mâœ“ %s is live and responding 200 on 127.0.0.1:%s\033[0m\n' "$SERVICE_NAME" "$PORT"
    exit 0
  fi
  sleep 1
done

echo "[fail] Health check failed (last HTTP status: ${code:-none})" >&2
journalctl -u "$SERVICE_NAME" -n 30 --no-pager >&2 || true
exit 1
