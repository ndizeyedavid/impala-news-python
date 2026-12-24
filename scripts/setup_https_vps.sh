#!/usr/bin/env bash
# Enable HTTPS (Let's Encrypt via certbot webroot) for the Express backend on an
# Ubuntu VPS without systemd. Installs certbot + cron, issues the certificate if
# missing, switches nginx to HTTP->HTTPS redirect + TLS reverse proxy, updates
# PUBLIC_API_BASE in the app .env, and schedules automatic renewal.
#
# Usage (as root, after setup_express_vps.sh):
#   DOMAIN=api.example.com LETSENCRYPT_EMAIL=you@example.com bash setup_https_vps.sh
#   DOMAIN=api.example.com bash setup_https_vps.sh   # when cert already exists
set -euo pipefail

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "Run this script as root." >&2
  exit 1
fi

DOMAIN="${DOMAIN:-}"
LETSENCRYPT_EMAIL="${LETSENCRYPT_EMAIL:-}"
APP_DIR="${APP_DIR:-/opt/impala-backend}"
APP_NAME="${APP_NAME:-impala-backend}"
PORT="${PORT:-4000}"
WEBROOT="${WEBROOT:-/var/www/certbot}"
CERT_DIR="/etc/letsencrypt/live/${DOMAIN}"

if [[ -z "$DOMAIN" ]]; then
  echo "DOMAIN is required, e.g. DOMAIN=api.example.com LETSENCRYPT_EMAIL=you@example.com bash $0" >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive

write_http_config() {
  cat >/etc/nginx/sites-available/impala-backend <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name ${DOMAIN} _;

    client_max_body_size 10m;

    location /.well-known/acme-challenge/ {
        root ${WEBROOT};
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
}

write_https_config() {
  cat >/etc/nginx/sites-available/impala-backend <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name ${DOMAIN} _;

    location /.well-known/acme-challenge/ {
        root ${WEBROOT};
    }

    location / {
        return 301 https://\$host\$request_uri;
    }
}

server {
    listen 443 ssl http2 default_server;
    listen [::]:443 ssl http2 default_server;
    server_name ${DOMAIN} _;

    ssl_certificate ${CERT_DIR}/fullchain.pem;
    ssl_certificate_key ${CERT_DIR}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

    client_max_body_size 10m;

    location /.well-known/acme-challenge/ {
        root ${WEBROOT};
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
}

echo "[1/6] Installing certbot + cron..."
apt-get update -y
apt-get install -y --no-install-recommends certbot cron
rm -rf /var/lib/apt/lists/*
mkdir -p "$WEBROOT/.well-known/acme-challenge"

echo "[2/6] Obtaining certificate (if needed) for ${DOMAIN}..."
if [[ ! -f "${CERT_DIR}/fullchain.pem" ]]; then
  if [[ -z "$LETSENCRYPT_EMAIL" ]]; then
    echo "LETSENCRYPT_EMAIL is required to issue a new certificate." >&2
    exit 1
  fi
  write_http_config
  ln -sfn /etc/nginx/sites-available/impala-backend /etc/nginx/sites-enabled/impala-backend
  rm -f /etc/nginx/sites-enabled/default
  nginx -t
  service nginx restart >/dev/null 2>&1 || nginx
  certbot certonly --webroot -w "$WEBROOT" -d "$DOMAIN" \
    --non-interactive --agree-tos --no-eff-email -m "$LETSENCRYPT_EMAIL"
else
  echo "Certificate already exists at ${CERT_DIR}; skipping issuance."
fi

echo "[3/6] Writing HTTPS nginx configuration..."
write_https_config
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
service nginx restart >/dev/null 2>&1 || nginx

echo "[4/6] Updating PUBLIC_API_BASE and restarting PM2 app..."
if [[ -f "${APP_DIR}/.env" ]]; then
  python3 - "$APP_DIR/.env" "$DOMAIN" "$PORT" <<'PY'
import re, sys
path, domain, port = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path, encoding="utf-8-sig").read()
def set_key(text, key, value):
    if re.search(rf"^{key}=.*$", text, flags=re.M):
        return re.sub(rf"^{key}=.*$", f"{key}={value}", text, count=1, flags=re.M)
    return text.rstrip("\n") + f"\n{key}={value}\n"
text = set_key(text, "PUBLIC_API_BASE", f"https://{domain}")
text = set_key(text, "PORT", port)
open(path, "w", encoding="utf-8").write(text)
PY
  chmod 600 "${APP_DIR}/.env"
fi
if command -v pm2 >/dev/null 2>&1 && pm2 pid "$APP_NAME" >/dev/null 2>&1; then
  pm2 restart "$APP_NAME" --update-env >/dev/null 2>&1 || true
  pm2 save >/dev/null 2>&1 || true
fi

echo "[5/6] Scheduling certificate renewal (cron)..."
cat >/etc/cron.d/impala-certbot <<'EOF'
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/sbin:/bin:/usr/sbin:/usr/bin
17 3,15 * * * root certbot renew --quiet --deploy-hook "service nginx reload" >> /var/log/letsencrypt/renew.log 2>&1
EOF
chmod 644 /etc/cron.d/impala-certbot
if ! pgrep -x cron >/dev/null 2>&1; then
  service cron start >/dev/null 2>&1 || cron >/dev/null 2>&1 || true
fi

echo "[6/6] Installing boot helper..."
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

echo "--- HTTPS check ---"
for _ in $(seq 1 15); do
  if curl -fsS --max-time 5 -H "Host: ${DOMAIN}" "https://127.0.0.1/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
curl -fsS --max-time 8 -H "Host: ${DOMAIN}" "https://127.0.0.1/api/health"; echo
echo "HTTPS enabled: https://${DOMAIN}"
