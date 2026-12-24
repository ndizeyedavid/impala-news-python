#!/usr/bin/env bash
# Provision the legacy Express (JS) backend on an Ubuntu VPS without systemd:
# installs Node.js LTS + nginx + PM2, clones the backend, wires nginx on port 80,
# starts the API with PM2 and registers a best-effort boot hook in /etc/sandbox_run.sh.
#
# Usage (as root):
#   ENV_FILE=/tmp/impala-backend.env bash setup_express_vps.sh
#
# Variables:
#   REPO_URL     git repo to clone (default https://github.com/ndizeyedavid/impala-backend.git)
#   BRANCH       branch to deploy (default main)
#   APP_DIR      install directory (default /opt/impala-backend)
#   APP_NAME     PM2 process name (default impala-backend)
#   PORT         Express listen port (default 4000)
#   ENV_FILE     production .env to install as $APP_DIR/.env (default /tmp/impala-backend.env)
#   SOURCE_ARCHIVE optional .tar.gz of the backend source; when present it is used
#                  instead of git cloning (useful for private repos without VPS Git creds)
#   DOMAIN, LETSENCRYPT_EMAIL  optional; when set and setup_https_vps.sh is next to this
#                  script, HTTPS is enabled automatically via certbot after nginx starts.
set -euo pipefail

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "Run this script as root." >&2
  exit 1
fi

REPO_URL="${REPO_URL:-https://github.com/ndizeyedavid/impala-backend.git}"
BRANCH="${BRANCH:-main}"
APP_DIR="${APP_DIR:-/opt/impala-backend}"
APP_NAME="${APP_NAME:-impala-backend}"
PORT="${PORT:-4000}"
ENV_FILE="${ENV_FILE:-/tmp/impala-backend.env}"
SOURCE_ARCHIVE="${SOURCE_ARCHIVE:-/tmp/impala-backend-src.tar.gz}"
DOMAIN="${DOMAIN:-}"
LETSENCRYPT_EMAIL="${LETSENCRYPT_EMAIL:-}"

export DEBIAN_FRONTEND=noninteractive

echo "[1/7] Installing base packages (git, curl, nginx)..."
apt-get update -y
apt-get install -y --no-install-recommends git curl ca-certificates xz-utils nginx
rm -rf /var/lib/apt/lists/*

echo "[2/7] Installing Node.js LTS..."
if [[ ! -x /usr/local/bin/node ]]; then
  NODE_VERSION="$(curl -fsSL https://nodejs.org/dist/index.json | python3 -c '
import json, sys
data = json.load(sys.stdin)
for major in ("v22.", "v20."):
    for item in data:
        if item.get("lts") and item["version"].startswith(major):
            print(item["version"])
            raise SystemExit
raise SystemExit(1)
')"
  mkdir -p /usr/local/lib/nodejs
  curl -fsSL "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-x64.tar.xz" -o /tmp/node.tar.xz
  tar -xJf /tmp/node.tar.xz -C /usr/local/lib/nodejs
  rm -f /tmp/node.tar.xz
  ln -sfn "/usr/local/lib/nodejs/node-${NODE_VERSION}-linux-x64" /usr/local/lib/nodejs/current
  ln -sf /usr/local/lib/nodejs/current/bin/node /usr/local/bin/node
  ln -sf /usr/local/lib/nodejs/current/bin/npm /usr/local/bin/npm
  ln -sf /usr/local/lib/nodejs/current/bin/npx /usr/local/bin/npx
fi
echo "Node $(node -v), npm $(npm -v)"

echo "[3/7] Installing PM2..."
NPM_PREFIX="$(npm config get prefix)"
if [[ ! -x /usr/local/bin/pm2 && -x "$NPM_PREFIX/bin/pm2" ]]; then
  ln -sf "$NPM_PREFIX/bin/pm2" /usr/local/bin/pm2
fi
if ! command -v pm2 >/dev/null 2>&1; then
  npm install -g pm2 --no-audit --no-fund
  ln -sf "$NPM_PREFIX/bin/pm2" /usr/local/bin/pm2
  if [[ -x "$NPM_PREFIX/bin/pm2-runtime" ]]; then
    ln -sf "$NPM_PREFIX/bin/pm2-runtime" /usr/local/bin/pm2-runtime
  fi
fi
hash -r
echo "PM2 $(pm2 -v 2>/dev/null | tail -1)"
# Keep Prisma's verbose query logs from filling the small overlay disk.
if ! pm2 list 2>/dev/null | grep -q "pm2-logrotate"; then
  pm2 install pm2-logrotate >/dev/null 2>&1 || true
fi
pm2 set pm2-logrotate:max_size 10M >/dev/null 2>&1 || true
pm2 set pm2-logrotate:retain 3 >/dev/null 2>&1 || true
pm2 set pm2-logrotate:compress true >/dev/null 2>&1 || true

echo "[4/7] Cloning/updating Express backend..."
if [[ -f "$SOURCE_ARCHIVE" ]]; then
  echo "Using source archive $SOURCE_ARCHIVE"
  mkdir -p "$APP_DIR"
  tar -xzf "$SOURCE_ARCHIVE" -C "$APP_DIR" --strip-components=1
elif [[ -d "$APP_DIR/.git" ]]; then
  git -C "$APP_DIR" fetch origin "$BRANCH"
  git -C "$APP_DIR" checkout "$BRANCH"
  git -C "$APP_DIR" reset --hard "origin/$BRANCH"
else
  mkdir -p "$(dirname "$APP_DIR")"
  git clone --branch "$BRANCH" --depth 1 "$REPO_URL" "$APP_DIR"
fi

if [[ -f "$ENV_FILE" ]]; then
  install -m 600 "$ENV_FILE" "$APP_DIR/.env"
fi
if [[ ! -f "$APP_DIR/.env" ]]; then
  echo "Missing $APP_DIR/.env (provide ENV_FILE=...)" >&2
  exit 1
fi
# Keep the configured port in sync with the nginx upstream.
python3 - "$APP_DIR/.env" "$PORT" <<'PY'
import re, sys
path, port = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8-sig").read()
if re.search(r"^PORT=.*$", text, flags=re.M):
    text = re.sub(r"^PORT=.*$", f"PORT={port}", text, count=1, flags=re.M)
else:
    text = text.rstrip("\n") + f"\nPORT={port}\n"
open(path, "w", encoding="utf-8").write(text)
PY

echo "[5/7] Installing dependencies and generating Prisma client..."
cd "$APP_DIR"
npm ci --omit=dev --no-audit --no-fund
npx prisma generate
mkdir -p uploads

echo "[6/7] Configuring nginx on port 80 -> 127.0.0.1:${PORT}..."
cat >/etc/nginx/sites-available/impala-backend <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name ${DOMAIN:-_} _;
    client_max_body_size 10m;

    location /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }

    location / {
        proxy_pass http://127.0.0.1:${PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 600s;
        proxy_send_timeout 600s;
    }
}
EOF
ln -sfn /etc/nginx/sites-available/impala-backend /etc/nginx/sites-enabled/impala-backend
rm -f /etc/nginx/sites-enabled/default
# Compress JSON responses (large admin dashboard/analytics payloads).
cat >/etc/nginx/conf.d/impala-gzip.conf <<'EOF'
gzip_vary on;
gzip_proxied any;
gzip_comp_level 5;
gzip_min_length 1024;
gzip_types application/json application/javascript text/css text/plain text/xml application/xml image/svg+xml;
EOF
nginx -t

echo "[7/7] Starting services (PM2 + nginx) and installing boot hook..."
service nginx restart >/dev/null 2>&1 || service nginx start >/dev/null 2>&1 || nginx
pm2 delete "$APP_NAME" >/dev/null 2>&1 || true
pm2 start src/server-prisma.js --name "$APP_NAME" --update-env
pm2 save

cat >/usr/local/bin/impala-start-services <<'EOF'
#!/bin/bash
# Starts nginx, cron and PM2 apps for the Impala VPS (no systemd available).
if ! pgrep -x cron >/dev/null 2>&1; then
  service cron start >/dev/null 2>&1 || cron >/dev/null 2>&1 || true
fi
if ! pgrep -x nginx >/dev/null 2>&1; then
  service nginx start >/dev/null 2>&1 || nginx >/dev/null 2>&1 || true
fi
if [ -d /root/.pm2 ]; then
  pm2 resurrect >/dev/null 2>&1 || true
fi
EOF
chmod +x /usr/local/bin/impala-start-services

python3 - <<'PY'
from pathlib import Path
p = Path("/etc/sandbox_run.sh")
if p.exists():
    s = p.read_text()
    if "impala-start-services" not in s:
        hook = (
            "# impala-services-hook\n"
            "if [ -x /usr/local/bin/impala-start-services ]; then "
            "/usr/local/bin/impala-start-services >/dev/null 2>&1 & fi\n"
        )
        if "while true" in s:
            s = s.replace("while true", hook + "while true", 1)
        else:
            s = s.rstrip("\n") + "\n" + hook
        p.write_text(s)
PY

for _ in $(seq 1 25); do
  if curl -fsS "http://127.0.0.1/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "--- health via nginx ---"
curl -fsS "http://127.0.0.1/api/health"; echo
echo "--- pm2 status ---"
pm2 status

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -n "$DOMAIN" && -f "${SCRIPT_DIR}/setup_https_vps.sh" ]]; then
  if [[ -f "/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" || -n "$LETSENCRYPT_EMAIL" ]]; then
    echo "--- enabling HTTPS for ${DOMAIN} ---"
    DOMAIN="$DOMAIN" LETSENCRYPT_EMAIL="$LETSENCRYPT_EMAIL" \
      APP_DIR="$APP_DIR" APP_NAME="$APP_NAME" PORT="$PORT" \
      bash "${SCRIPT_DIR}/setup_https_vps.sh"
  fi
fi
