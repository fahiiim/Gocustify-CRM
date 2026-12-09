#!/usr/bin/env bash
set -euo pipefail
umask 077

# ==============================================================================
# GoCustify CRM - Production Deployment Script for AWS EC2
# ==============================================================================
APP_DIR="/home/ubuntu/Mabdel"
PERSISTENT_ENV_DIR="/home/ubuntu/persistent_env"

echo "=========================================================="
echo " Starting GoCustify CRM Deployment on AWS EC2"
echo " Timestamp: $(date)"
echo " Host: $(hostname)"
echo "=========================================================="

# ------------------------------------------------------------------------------
# 1. Back up existing manual .env files to persistent directory
# ------------------------------------------------------------------------------
mkdir -p "$PERSISTENT_ENV_DIR"
chmod 700 "$PERSISTENT_ENV_DIR"

if [ -f "$APP_DIR/Mabdel Backend/.env" ]; then
  echo "[*] Safeguarding active backend .env to $PERSISTENT_ENV_DIR/backend.env..."
  cp "$APP_DIR/Mabdel Backend/.env" "$PERSISTENT_ENV_DIR/backend.env"
fi

if [ -f "$APP_DIR/Mabdel Website/.env" ]; then
  echo "[*] Safeguarding active website .env to $PERSISTENT_ENV_DIR/website.env..."
  cp "$APP_DIR/Mabdel Website/.env" "$PERSISTENT_ENV_DIR/website.env"
fi

if [ -f "$APP_DIR/madbel-dashboard/.env" ]; then
  echo "[*] Safeguarding active dashboard .env to $PERSISTENT_ENV_DIR/dashboard.env..."
  cp "$APP_DIR/madbel-dashboard/.env" "$PERSISTENT_ENV_DIR/dashboard.env"
fi

# ------------------------------------------------------------------------------
# 2. Deploy the current checkout. The workflow synchronizes source once, using
#    sync_checkout.py, which preserves runtime media even if it is tracked.
# ------------------------------------------------------------------------------
cd "$APP_DIR"
echo "[*] Deploying commit: $(git log -1 --oneline)"

# ------------------------------------------------------------------------------
# 3. Restore manual .env files from persistent vault
# ------------------------------------------------------------------------------
echo "[*] Restoring manual .env files..."
if [ -f "$PERSISTENT_ENV_DIR/backend.env" ]; then
  cp "$PERSISTENT_ENV_DIR/backend.env" "$APP_DIR/Mabdel Backend/.env"
  chmod 600 "$APP_DIR/Mabdel Backend/.env"
  echo "[✓] Backend .env restored from persistent vault."
elif [ -f "$APP_DIR/Mabdel Backend/.env.example" ] && [ ! -f "$APP_DIR/Mabdel Backend/.env" ]; then
  cp "$APP_DIR/Mabdel Backend/.env.example" "$APP_DIR/Mabdel Backend/.env"
  echo "[!] Initialized default backend .env from example. Please edit with 'nano Mabdel\\ Backend/.env'."
fi

if [ -f "$PERSISTENT_ENV_DIR/website.env" ]; then
  cp "$PERSISTENT_ENV_DIR/website.env" "$APP_DIR/Mabdel Website/.env"
fi

if [ -f "$PERSISTENT_ENV_DIR/dashboard.env" ]; then
  cp "$PERSISTENT_ENV_DIR/dashboard.env" "$APP_DIR/madbel-dashboard/.env"
fi

# Ensure uploads directories exist with proper permissions (writable by host and Docker app user)
mkdir -p "$APP_DIR/Mabdel Backend/uploads" "$APP_DIR/Mabdel Backend/private_uploads"
# Permissions are set after the image UID/GID is known.

# ------------------------------------------------------------------------------
# 4. Build and restart Docker containers
# ------------------------------------------------------------------------------
echo "[*] Building and restarting Docker containers..."
cd "$APP_DIR/Mabdel Backend"
docker compose -f docker-compose.prod.yml build
# Refuse an automatic rollout that would cut off an active customer call.
if docker compose -f docker-compose.prod.yml ps --status running --services | grep -qx api; then
  ACTIVE_CALLS="$(docker compose -f docker-compose.prod.yml exec -T api python -c '
import asyncio
from app.core.database import get_database
async def run():
    db = await get_database()
    print(await db.call_logs.count_documents({"status": {"$in": ["in_progress", "answered", "ringing"]}}))
asyncio.run(run())')"
  if ! [[ "$ACTIVE_CALLS" =~ ^[0-9]+$ ]] || [ "$ACTIVE_CALLS" -gt 0 ]; then
    echo "Active calls or an unavailable call-status check prevent rollout. Retry in a quiet window."
    exit 1
  fi
fi
APP_UID="$(docker compose -f docker-compose.prod.yml run --rm --no-deps --entrypoint id api -u)"
APP_GID="$(docker compose -f docker-compose.prod.yml run --rm --no-deps --entrypoint id api -g)"
[[ "$APP_UID" =~ ^[0-9]+$ && "$APP_GID" =~ ^[0-9]+$ ]] || exit 1
sudo chown -R "$APP_UID:$APP_GID" "$APP_DIR/Mabdel Backend/uploads" "$APP_DIR/Mabdel Backend/private_uploads"
docker compose -f docker-compose.prod.yml up -d --build
sudo chmod -R u=rwX,g=rX,o= "$APP_DIR/Mabdel Backend/uploads" "$APP_DIR/Mabdel Backend/private_uploads"

# ------------------------------------------------------------------------------
# 5. Build and deploy Frontend Website (gocustify.com)
# ------------------------------------------------------------------------------
echo "[*] Building and deploying Frontend Website..."
# Public static assets must remain readable by Nginx; secret backups above used 077.
umask 022
cd "$APP_DIR/Mabdel Website"
if command -v npm &> /dev/null; then
  npm install --prefer-offline --no-audit
  npm run build
  sudo mkdir -p /var/www/gocustify
  sudo cp -r dist/* /var/www/gocustify/
  echo "[✓] Website deployed to /var/www/gocustify."
fi

# ------------------------------------------------------------------------------
# 6. Build and deploy Dashboard Frontend (admin / owner portals)
# ------------------------------------------------------------------------------
echo "[*] Building and deploying Admin / Owner Dashboard..."
cd "$APP_DIR/madbel-dashboard"
if command -v npm &> /dev/null; then
  npm install --prefer-offline --no-audit
  npm run build
  sudo mkdir -p /var/www/admin.gocustify.com /var/www/owner.gocustify.com
  sudo cp -r dist/* /var/www/admin.gocustify.com/
  sudo cp -r dist/* /var/www/owner.gocustify.com/
  echo "[✓] Dashboard deployed to /var/www/admin.gocustify.com and owner.gocustify.com."
fi

# ------------------------------------------------------------------------------
# 7. Reload Nginx
# ------------------------------------------------------------------------------
echo "[*] Verifying and reloading Nginx..."
if [ -f "$APP_DIR/deploy/nginx/gocustify.conf" ]; then
  sudo cp "$APP_DIR/deploy/nginx/gocustify.conf" /etc/nginx/sites-available/gocustify.conf
  sudo ln -sf /etc/nginx/sites-available/gocustify.conf /etc/nginx/sites-enabled/gocustify.conf
fi
sudo nginx -t
sudo systemctl reload nginx

# ------------------------------------------------------------------------------
# 8. Verify Backend Health
# ------------------------------------------------------------------------------
echo "[*] Verifying backend container health..."
BACKEND_READY=false
for i in $(seq 1 15); do
  if curl --fail --silent --show-error --connect-timeout 3 --max-time 5 http://127.0.0.1:8000/ready; then
    BACKEND_READY=true
    echo ""
    echo "[✓] Backend is ready and responding on http://127.0.0.1:8000/ready!"
    break
  fi
  echo "Waiting for backend service to report healthy ($i/15)..."
  sleep 4
done
if [ "$BACKEND_READY" != true ]; then
  echo "Backend readiness failed. Deployment is incomplete; inspect API/database status on EC2."
  docker compose -f "$APP_DIR/Mabdel Backend/docker-compose.prod.yml" ps
  exit 1
fi

# ------------------------------------------------------------------------------
# 9. Clean up dangling images & caches to protect EC2 disk
# ------------------------------------------------------------------------------
echo "[*] Pruning dangling Docker images and build caches..."
docker image prune -f
docker builder prune -f --keep-storage 1GB || true

echo "=========================================================="
echo " [✓] Deployment finished successfully at $(date)"
echo "=========================================================="
