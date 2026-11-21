#!/usr/bin/env bash
set -e

echo "=== TYYOJ DEPLOY DEV PORT 80 ==="
PROJECT_DIR="/home/nomoka/projects/tyyoj"
INFRA_DIR="$PROJECT_DIR/tyyoj-infra"

# 1. Allow port 80 and ensure permissions
sudo sysctl -w net.ipv4.ip_unprivileged_port_start=80 >/dev/null 2>&1 || true
chmod 755 /home/nomoka

# 2. Cleanup stale background processes
echo "Cleaning up any stale processes on ports 80, 8000, 3000, 8081, 9999..."
sudo fuser -k 80/tcp 2>/dev/null || true
fuser -k 8000/tcp 2>/dev/null || true
fuser -k 3000/tcp 2>/dev/null || true
fuser -k 8081/tcp 2>/dev/null || true
fuser -k 9999/tcp 2>/dev/null || true

# 3. Ensure PostgreSQL is active
sudo systemctl start postgresql 2>/dev/null || true
export TYYOJ_DATABASE_URL="postgres://tyyoj:tyyoj@localhost:5432/tyyoj"

# 4. Start backend
echo "Starting tyyoj-backend on port 8000 & TCP bridge :9999..."
cd "$PROJECT_DIR/tyyoj-backend"
source "$HOME/.cargo/env"
nohup ./target/debug/tyyoj-backend </dev/null > /tmp/tyyoj-backend.log 2>&1 &
sleep 2

# 5. Start realtime
echo "Starting tyyoj-realtime on port 3000..."
cd "$PROJECT_DIR/tyyoj-realtime"
nohup node src/server.js </dev/null > /tmp/tyyoj-realtime.log 2>&1 &
sleep 1

# 6. Start media
echo "Starting tyyoj-media on port 8081..."
cd "$PROJECT_DIR/tyyoj-media"
nohup node src/server.js </dev/null > /tmp/tyyoj-media.log 2>&1 &
sleep 1

# 7. Start judge daemon
echo "Starting tyyoj-judge connecting to :9999..."
cd "$PROJECT_DIR/tyyoj-judge"
nohup ./target/debug/tyyoj-judge </dev/null > /tmp/tyyoj-judge.log 2>&1 &
sleep 1

disown -a 2>/dev/null || true

# 8. Start Nginx
echo "Starting Nginx Reverse Proxy on port 80..."
sudo nginx -s stop 2>/dev/null || true
sudo nginx -c "$INFRA_DIR/nginx.conf"

echo "=== TYYOJ PORT 80 DEV DEPLOYMENT SUCCESSFUL ==="
echo "Live URLs ready for browser testing:"
echo "  - Web App:      http://localhost/"
echo "  - REST API:     http://localhost/api/v2/problems"
echo "  - Real-time:    http://localhost/socket.io/"
echo "  - Logo Asset:   http://localhost/logo.jpg"
