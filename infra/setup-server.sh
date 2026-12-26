#!/usr/bin/env bash
# One-time setup of the Oracle Always Free server (Ubuntu 24.04, ARM). Run as a sudo user:
#   sudo bash infra/setup-server.sh os.example.org
# Not yet run on a real server: run it together with Claude the first time, step by step.
set -euo pipefail

DOMAIN="${1:-}"
[ -f app/run.py ] && [ -f requirements.txt ] || { echo "Run this from the repository folder."; exit 1; }
APP_DIR=/opt/anantam
DATA_DIR=/var/lib/anantam
ENV_FILE=/etc/anantam/aos.env

apt-get update
apt-get install -y python3-venv python3-pip sqlite3 git rsync cron debian-keyring debian-archive-keyring apt-transport-https curl

# Service user with no login shell.
id -u aos >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin aos
mkdir -p "$APP_DIR" "$DATA_DIR/backups" /etc/anantam
rsync -a --delete --exclude .venv --exclude data --exclude .env ./ "$APP_DIR/"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --no-cache-dir -r "$APP_DIR/requirements.txt"
chown -R aos:aos "$DATA_DIR"

# Secret file: created empty and private. The founder types the values in (never pasted in chat).
if [ ! -f "$ENV_FILE" ]; then
  cp "$APP_DIR/.env.example" "$ENV_FILE"
  sed -i "s#^AOS_DB_PATH=.*#AOS_DB_PATH=$DATA_DIR/aos.db#" "$ENV_FILE"
fi
chown root:aos "$ENV_FILE"
chmod 640 "$ENV_FILE"

install -m 644 "$APP_DIR/infra/aos.service" /etc/systemd/system/aos.service
install -m 755 "$APP_DIR/infra/backup.sh" /usr/local/bin/aos-backup
install -m 755 "$APP_DIR/infra/restore.sh" /usr/local/bin/aos-restore
# Nightly backup at 03:17 India time. Debian/Ubuntu cron can't be relied on for CRON_TZ, so use the server's clock:
# 21:47 on a UTC server (Oracle's default) is 03:17 in India (UTC+5:30, no summer time).
case "$(date +%z)" in
  +0000) BACKUP_AT="47 21" ;;
  +0530) BACKUP_AT="17 3" ;;
  *) BACKUP_AT="47 21"; echo "WARNING: this server's clock is $(date +%Z), not UTC: fix the time in /etc/cron.d/aos-backup" ;;
esac
cat > /etc/cron.d/aos-backup <<CRON
# 03:17 India time (see infra/setup-server.sh). Output goes to the system log: journalctl -t aos-backup
$BACKUP_AT * * * aos /usr/local/bin/aos-backup 2>&1 | logger -t aos-backup
CRON

# HTTPS with automatic certificates, only when a domain is ready.
if [ -n "$DOMAIN" ]; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update && apt-get install -y caddy
  sed "s#{DOMAIN}#$DOMAIN#" "$APP_DIR/infra/Caddyfile" > /etc/caddy/Caddyfile
  systemctl reload caddy
  # Oracle's image blocks 80/443 in iptables by default.
  iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
  iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
  netfilter-persistent save || true
fi

systemctl daemon-reload
systemctl enable --now aos
echo "Done. Edit $ENV_FILE, then: sudo systemctl restart aos && curl -s http://127.0.0.1:8000/health"
