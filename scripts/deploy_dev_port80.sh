#!/usr/bin/env bash
# Script: deploy_dev_port80.sh
# Description: Starts the live TYYOJ stack (PostgreSQL, Redis, backend, realtime, media, judge, Nginx :80).
set -e

echo "=== TYYOJ DEPLOY DEV PORT 80 ==="
PROJECT_DIR="/home/nomoka/projects/tyyoj"
INFRA_DIR="$PROJECT_DIR/tyyoj-infra"

# 1. Allow port 80 and ensure permissions
sudo sysctl -w net.ipv4.ip_unprivileged_port_start=80 >/dev/null 2>&1 || true
chmod 755 /home/nomoka
sudo mkdir -p /var/problems /var/media/avatars /tmp/tyyoj_uploads
sudo chown -R "${USER}":"${USER}" /var/problems /var/media /tmp/tyyoj_uploads 2>/dev/null || sudo chmod -R 777 /var/problems /var/media /tmp/tyyoj_uploads 2>/dev/null || true

# 2. Cleanup stale background processes safely without killing caller shells
echo "Cleaning up any stale processes on ports 80, 8000, 3000, 8081, 9999..."
pkill -x tyyoj-judge 2>/dev/null || true
pkill -x tyyoj-backend 2>/dev/null || true
pkill -f "node src/server.js" 2>/dev/null || true
sudo fuser -k 80/tcp 2>/dev/null || true
fuser -k 8000/tcp 2>/dev/null || true
fuser -k 3000/tcp 2>/dev/null || true
fuser -k 8081/tcp 2>/dev/null || true
fuser -k 9999/tcp 2>/dev/null || true
sleep 1

# 3. Ensure PostgreSQL and Redis are active
sudo systemctl start postgresql 2>/dev/null || true
sudo systemctl start redis-server 2>/dev/null || true
export TYYOJ_DATABASE_URL="postgres://tyyoj:tyyoj@localhost:5432/tyyoj"
export TYYOJ_REDIS_URL="redis://127.0.0.1:6379/0"
redis-cli --scan --pattern 'tyyoj:rl:*' | xargs -r redis-cli DEL >/dev/null 2>&1 || true
redis-cli --scan --pattern 'tyyoj:lock:*' | xargs -r redis-cli DEL >/dev/null 2>&1 || true

# 4. Start backend
echo "Starting tyyoj-backend on port 8000 & TCP bridge :9999..."
cd "$PROJECT_DIR/tyyoj-backend"
source "$HOME/.cargo/env"
BACKEND_BIN="./target/release/tyyoj-backend"
if [ ! -f "$BACKEND_BIN" ]; then
    BACKEND_BIN="./target/debug/tyyoj-backend"
fi
setsid "$BACKEND_BIN" </dev/null > /tmp/tyyoj-backend.log 2>&1 &
sleep 2

# 5. Start realtime
echo "Starting tyyoj-realtime on port 3000..."
cd "$PROJECT_DIR/tyyoj-realtime"
setsid node src/server.js </dev/null > /tmp/tyyoj-realtime.log 2>&1 &
sleep 1

# 6. Start media
echo "Starting tyyoj-media on port 8081..."
cd "$PROJECT_DIR/tyyoj-media"
setsid node src/server.js </dev/null > /tmp/tyyoj-media.log 2>&1 &
sleep 1

# 7. Start judge daemon
echo "Starting tyyoj-judge connecting to :9999..."
cd "$PROJECT_DIR/tyyoj-judge"
JUDGE_BIN="./target/release/tyyoj-judge"
if [ ! -f "$JUDGE_BIN" ]; then
    JUDGE_BIN="./target/debug/tyyoj-judge"
fi
setsid "$JUDGE_BIN" </dev/null > /tmp/tyyoj-judge.log 2>&1 &
sleep 1

disown -a 2>/dev/null || true

# 8. Start Nginx
echo "Starting Nginx Reverse Proxy on port 80..."
sudo nginx -s stop 2>/dev/null || true
sudo nginx -c "$INFRA_DIR/nginx.conf"

echo "=== TYYOJ PORT 80 DEV DEPLOYMENT SUCCESSFUL ==="
echo "Live URLs ready for browser testing:"
echo "  - Web App:      http://localhost/"
echo "  - Docs Site:    http://localhost/docs/"
echo "  - REST API:     http://localhost/api/v2/problems"
echo "  - Real-time:    http://localhost/socket.io/"
echo "  - Logo Asset:   http://localhost/logo.webp"
