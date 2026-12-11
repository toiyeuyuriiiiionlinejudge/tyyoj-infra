#!/usr/bin/env bash
# Script: run_isolated_tests.sh
# Description: Provisions an ephemeral, production-isolated test environment
#              (DB: tyyoj_test, Redis DB 1, temp storage dirs, Nginx :17729),
#              executes the provided command/suite, and cleans up on exit.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
    TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
    TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
PROJECT_DIR="$TYYOJ_ROOT"

# 0. Strict Production Safety Guard
for VAR_VAL in "${TYYOJ_ENV:-}" "${NODE_ENV:-}"; do
    LOWER_VAL="$(printf '%s' "$VAR_VAL" | tr '[:upper:]' '[:lower:]')"
    if [ "$LOWER_VAL" = "production" ] || [ "$LOWER_VAL" = "prod" ]; then
        echo "ABORT: run_isolated_tests.sh refuses to run when TYYOJ_ENV/NODE_ENV='$VAR_VAL'." >&2
        exit 1
    fi
done

for DB_VAR in "${TYYOJ_DATABASE_URL:-}" "${DATABASE_URL:-}"; do
    if [ -n "$DB_VAR" ]; then
        DB_TAIL="${DB_VAR%%\?*}"
        DB_NAME="${DB_TAIL##*/}"
        if [ "$DB_NAME" != "tyyoj_test" ]; then
            echo "ABORT: Database URL targets '$DB_NAME' instead of isolated 'tyyoj_test'." >&2
            exit 1
        fi
    fi
done

USE_PODMAN="${TYYOJ_TEST_MODE:-host}"
if [ "${1:-}" = "--podman" ]; then
    USE_PODMAN="podman"
    shift
fi

if [ "$USE_PODMAN" = "podman" ]; then
    echo "=== ISOLATED TEST STACK (PODMAN COMPOSE -> PORT 17729, DB tyyoj_test) ==="
    COMPOSE_FILE="$INFRA_DIR/podman/podman-compose.test.yml"
    cleanup_podman() {
        podman rm -f tyyoj-cloudflared-test >/dev/null 2>&1 || true
        podman-compose -f "$COMPOSE_FILE" down -v >/dev/null 2>&1 || true
    }
    trap cleanup_podman EXIT
    podman-compose -f "$COMPOSE_FILE" up -d --build
    export TYYOJ_ENV="test"
    export TYYOJ_BASE_URL="http://127.0.0.1:17729"
    export TYYOJ_LIVE_URL="http://127.0.0.1:7729"
    export TYYOJ_BRIDGE_HOST="127.0.0.1"
    export TYYOJ_BRIDGE_PORT="19999"
    export TYYOJ_MEDIA_URL="http://127.0.0.1:18081"
    export TYYOJ_REDIS_DB="1"
    export TYYOJ_DATABASE_URL="postgres://tyyoj_test:tyyoj_test_password@127.0.0.1:15432/tyyoj_test"
    export TYYOJ_CLOUDFLARED_CONTAINER="tyyoj-cloudflared-test"
    for _ in $(seq 1 40); do
        if curl -sf "$TYYOJ_BASE_URL/api/health" >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    if [ "$#" -gt 0 ]; then
        "$@"
    else
        echo "Podman test stack ready at $TYYOJ_BASE_URL"
    fi
    exit 0
fi

echo "=== ISOLATED TEST HARNESS (DB: tyyoj_test, Redis DB: 1, Port: 17729) ==="
TEST_TMP="$(mktemp -d /tmp/tyyoj_test_XXXXXX)"
mkdir -p "$TEST_TMP"/{problems,media/avatars,media/backgrounds,uploads,cloudflared,ide_work,nginx_cache,nginx_body,nginx_proxy,nginx_fcgi,nginx_uwsgi,nginx_scgi}
chmod 700 "$TEST_TMP/cloudflared"

BACKEND_PID=""
IDE_RUNNER_PID=""
REALTIME_PID=""
MEDIA_PID=""
JUDGE_PID=""
NGINX_PID=""

cleanup_isolated() {
    set +e
    if [ -n "$NGINX_PID" ] && kill -0 "$NGINX_PID" 2>/dev/null; then
        /usr/local/bin/nginx -p "$TEST_TMP" -c "$TEST_TMP/test_nginx.conf" -s quit >/dev/null 2>&1 || kill "$NGINX_PID" 2>/dev/null || true
    fi
    for P in "$JUDGE_PID" "$IDE_RUNNER_PID" "$MEDIA_PID" "$REALTIME_PID" "$BACKEND_PID"; do
        if [ -n "$P" ] && kill -0 "$P" 2>/dev/null; then
            kill "$P" 2>/dev/null || true
        fi
    done
    wait >/dev/null 2>&1 || true
    podman rm -f tyyoj-cloudflared-test >/dev/null 2>&1 || true
    redis-cli -n 1 FLUSHDB >/dev/null 2>&1 || true
    PGPASSWORD=tyyoj psql -h 127.0.0.1 -U tyyoj -d postgres -c "DROP DATABASE IF EXISTS tyyoj_test WITH (FORCE);" >/dev/null 2>&1 || true
    rm -rf "$TEST_TMP"
}
trap cleanup_isolated EXIT

# 1. Start DB & Redis dependencies and reset strictly the isolated tyyoj_test DB + Redis DB 1
sudo systemctl start postgresql >/dev/null 2>&1 || true
sudo systemctl start redis-server >/dev/null 2>&1 || true
PGPASSWORD=tyyoj psql -h 127.0.0.1 -U tyyoj -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS tyyoj_test WITH (FORCE);" >/dev/null
PGPASSWORD=tyyoj psql -h 127.0.0.1 -U tyyoj -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE tyyoj_test OWNER tyyoj;" >/dev/null
redis-cli -n 1 FLUSHDB >/dev/null 2>&1 || true

# 2. Export isolated runtime environment variables
export TYYOJ_ENV="test"
export TYYOJ_PORT="17729"
export TYYOJ_API_PORT="18000"
export TYYOJ_BRIDGE_PORT="19999"
export TYYOJ_BRIDGE_HOST="127.0.0.1"
export TYYOJ_DATABASE_URL="postgres://tyyoj:tyyoj@127.0.0.1:5432/tyyoj_test"
export TYYOJ_REDIS_URL="redis://127.0.0.1:6379/1"
export TYYOJ_REDIS_DB="1"
export TYYOJ_PROBLEMS_DIR="$TEST_TMP/problems"
export TYYOJ_MEDIA_DIR="$TEST_TMP/media"
export TYYOJ_AVATARS_DIR="$TEST_TMP/media/avatars"
export TYYOJ_BACKGROUNDS_DIR="$TEST_TMP/media/backgrounds"
export TYYOJ_UPLOAD_TMP_DIR="$TEST_TMP/uploads"
export TYYOJ_CLOUDFLARED_DIR="$TEST_TMP/cloudflared"
export TYYOJ_CLOUDFLARED_CONTAINER="tyyoj-cloudflared-test"
export IDE_RUNNER_URL="http://127.0.0.1:18090"
export IDE_RUNNER_PORT="18090"
export IDE_RUNNER_WORK_DIR="$TEST_TMP/ide_work"
export IDE_RUNNER_SECRET="tyyoj-test-ide-runner-secret"
export TYYOJ_REALTIME_INTERNAL_URL="http://127.0.0.1:13000/internal/broadcast"
export TYYOJ_BACKEND_INTERNAL_URL="http://127.0.0.1:18000"
export TYYOJ_BASE_URL="http://127.0.0.1:17729"
export TYYOJ_LIVE_URL="http://127.0.0.1:7729"
export TYYOJ_MEDIA_URL="http://127.0.0.1:18081"
export MEDIA_BASE_URL="http://127.0.0.1:17729"
export TYYOJ_PROBLEMS_SEED_ONCE="0"
export JUDGE_WATCHDOG_BOOT_GRACE_SECS="4"
export JUDGE_WATCHDOG_INTERVAL_SECS="2"
export JUDGE_WATCHDOG_DISCONNECT_GRACE_SECS="2"
export JUDGE_START_VERIFY_SECS="3"
export JUDGE_START_STABILIZE_SECS="0"

# 3. Generate isolated unprivileged Nginx configuration on Port 17729
cat > "$TEST_TMP/test_nginx.conf" <<EOF
worker_processes 2;
pid $TEST_TMP/nginx.pid;
error_log $TEST_TMP/nginx_error.log warn;

events {
    worker_connections 2048;
}

http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    access_log off;

    sendfile on;
    tcp_nopush on;
    keepalive_timeout 65;

    gzip on;
    gzip_vary on;
    gzip_comp_level 5;
    gzip_min_length 1024;
    gzip_types text/plain text/css application/json application/javascript text/xml application/xml application/xml+rss text/javascript image/svg+xml;

    client_body_temp_path $TEST_TMP/nginx_body;
    proxy_temp_path $TEST_TMP/nginx_proxy;
    fastcgi_temp_path $TEST_TMP/nginx_fcgi;
    uwsgi_temp_path $TEST_TMP/nginx_uwsgi;
    scgi_temp_path $TEST_TMP/nginx_scgi;

    proxy_cache_path $TEST_TMP/nginx_cache levels=1:2 keys_zone=tyyoj_test_cache:10m max_size=128m inactive=30m use_temp_path=off;

    server_tokens off;
    proxy_hide_header X-Powered-By;
    proxy_hide_header Server;

    limit_conn_zone \$binary_remote_addr zone=addr_conn:10m;
    limit_req_zone \$binary_remote_addr zone=api_auth_burst:10m rate=120r/m;
    limit_req_zone \$binary_remote_addr zone=api_general_burst:10m rate=120r/s;
    limit_req_status 429;
    limit_conn_status 429;

    add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:; frame-src 'self' https: http:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "SAMEORIGIN" always;
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;
    add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;

    upstream test_backend_api {
        server 127.0.0.1:18000;
        keepalive 16;
    }
    upstream test_realtime_socketio {
        server 127.0.0.1:13000;
        keepalive 16;
    }
    upstream test_media_service {
        server 127.0.0.1:18081;
    }

    server {
        listen 17729 default_server;
        server_name localhost _;
        client_max_body_size 260M;
        limit_conn addr_conn 100;

        root $PROJECT_DIR/tyyoj-frontend/dist;
        index index.html;

        location = /api/media/upload {
            limit_req zone=api_general_burst burst=40 nodelay;
            client_max_body_size 260M;
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto \$scheme;
        }
        location /api/v2/uploads/ {
            limit_req zone=api_general_burst burst=150 nodelay;
            client_max_body_size 16M;
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto \$scheme;
        }
        location /api/media/ {
            limit_req zone=api_general_burst burst=120 nodelay;
            proxy_cache tyyoj_test_cache;
            proxy_cache_valid 200 10m;
            proxy_pass http://test_media_service;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
        }
        location ~ ^/api/(v2/)?(auth/|login\$|register\$) {
            limit_req zone=api_auth_burst burst=30 nodelay;
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto \$scheme;
        }
        location /api/ {
            limit_req zone=api_general_burst burst=120 nodelay;
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto \$scheme;
        }
        location /socket.io/ {
            proxy_pass http://test_realtime_socketio;
            proxy_http_version 1.1;
            proxy_set_header Upgrade \$http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_cache_bypass \$http_upgrade;
            proxy_read_timeout 86400s;
        }
        location /camo/ {
            limit_req zone=api_general_burst burst=60 nodelay;
            proxy_pass http://test_media_service;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
        }
        location /docs/ {
            alias $PROJECT_DIR/tyyoj-docs/docs/;
            index index.html;
        }
        location /static/ {
            alias $PROJECT_DIR/tyyoj-frontend/dist/assets/;
            add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:; frame-src 'self' https: http:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'" always;
            add_header X-Content-Type-Options "nosniff" always;
            add_header X-Frame-Options "SAMEORIGIN" always;
        }
        location = /media {
            add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:; frame-src 'self' https: http:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'" always;
            add_header X-Content-Type-Options "nosniff" always;
            add_header X-Frame-Options "SAMEORIGIN" always;
            add_header Referrer-Policy "strict-origin-when-cross-origin" always;
            add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
            add_header Cache-Control "no-cache, no-store, must-revalidate, no-transform" always;
            try_files /index.html =404;
        }
        location = /media/logo.webp {
            alias $PROJECT_DIR/tyyoj-backend/assets/logo.webp;
        }
        location = /media/sample_statement.pdf {
            alias $PROJECT_DIR/tyyoj-backend/assets/sample_statement.pdf;
        }
        location /media/ {
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
        }
        location /avatars/ {
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
        }
        location /backgrounds/ {
            add_header X-Content-Type-Options "nosniff" always;
            proxy_pass http://test_backend_api;
            proxy_http_version 1.1;
            proxy_set_header Host \$http_host;
            proxy_set_header X-Real-IP \$remote_addr;
        }
        location = /custom-script-sandbox.html {
            add_header Content-Security-Policy "default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'unsafe-inline'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'" always;
            add_header X-Content-Type-Options "nosniff" always;
            add_header X-Frame-Options "SAMEORIGIN" always;
            add_header Referrer-Policy "no-referrer" always;
            try_files /custom-script-sandbox.html =404;
        }
        location = /logo.webp {
            alias $PROJECT_DIR/tyyoj-frontend/public/logo.webp;
            default_type image/webp;
        }
        location = /favicon.ico {
            alias $PROJECT_DIR/tyyoj-frontend/public/favicon.ico;
        }
        location = /index.html {
            add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:; frame-src 'self' https: http:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'" always;
            add_header X-Content-Type-Options "nosniff" always;
            add_header X-Frame-Options "SAMEORIGIN" always;
            add_header Referrer-Policy "strict-origin-when-cross-origin" always;
            add_header Permissions-Policy "camera=(), microphone=(), geolocation=(), payment=(), usb=()" always;
            add_header Cache-Control "no-cache, no-store, must-revalidate, no-transform" always;
            try_files /index.html =404;
        }
        location / {
            try_files \$uri \$uri/ /index.html;
        }
    }
}
EOF

# 4. Launch isolated test daemons
BACKEND_BIN="$PROJECT_DIR/tyyoj-backend/target/release/tyyoj-backend"
if [ ! -f "$BACKEND_BIN" ]; then
    BACKEND_BIN="$PROJECT_DIR/tyyoj-backend/target/debug/tyyoj-backend"
fi
JUDGE_BIN="$PROJECT_DIR/tyyoj-judge/target/release/tyyoj-judge"
if [ ! -f "$JUDGE_BIN" ]; then
    JUDGE_BIN="$PROJECT_DIR/tyyoj-judge/target/debug/tyyoj-judge"
fi
IDE_RUNNER_BIN="$PROJECT_DIR/tyyoj-judge/target/release/tyyoj-ide-runner"
if [ ! -f "$IDE_RUNNER_BIN" ]; then
    IDE_RUNNER_BIN="$PROJECT_DIR/tyyoj-judge/target/debug/tyyoj-ide-runner"
fi

(cd "$PROJECT_DIR/tyyoj-judge" && "$IDE_RUNNER_BIN" >"$TEST_TMP/ide_runner.log" 2>&1) &
IDE_RUNNER_PID=$!
(cd "$PROJECT_DIR/tyyoj-backend" && "$BACKEND_BIN" >"$TEST_TMP/backend.log" 2>&1) &
BACKEND_PID=$!
(cd "$PROJECT_DIR/tyyoj-realtime" && PORT=13000 node src/server.js >"$TEST_TMP/realtime.log" 2>&1) &
REALTIME_PID=$!
(cd "$PROJECT_DIR/tyyoj-media" && PORT=18081 node src/server.js >"$TEST_TMP/media.log" 2>&1) &
MEDIA_PID=$!

for _ in $(seq 1 30); do
    if curl -sf "http://127.0.0.1:18090/health" >/dev/null 2>&1 \
        && curl -sf "http://127.0.0.1:18000/api/health" >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done

(cd "$PROJECT_DIR/tyyoj-judge" && "$JUDGE_BIN" >"$TEST_TMP/judge.log" 2>&1) &
JUDGE_PID=$!

/usr/local/bin/nginx -p "$TEST_TMP" -c "$TEST_TMP/test_nginx.conf" -g "daemon off;" >"$TEST_TMP/nginx.log" 2>&1 &
NGINX_PID=$!

for _ in $(seq 1 20); do
    if curl -sf "$TYYOJ_BASE_URL/api/health" | grep -q '"test"'; then
        break
    fi
    sleep 0.5
done

if ! curl -sf "$TYYOJ_BASE_URL/api/health" | grep -q '"environment":"test"'; then
    echo "FAILED: Isolated test stack failed health check!" >&2
    cat "$TEST_TMP/backend.log" "$TEST_TMP/nginx.log" >&2 || true
    exit 1
fi

echo "Isolated test stack ready: $TYYOJ_BASE_URL (env=test, db=tyyoj_test, redis_db=1)"
if [ "$#" -gt 0 ]; then
    "$@"
fi
