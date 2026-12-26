#!/usr/bin/env bash
# Update the running server to the code in this folder, with a safety net. Run from an up-to-date checkout:
#   cd ~/anantam-os && git pull && sudo bash infra/deploy.sh
#   sudo bash infra/deploy.sh --rollback        go back to the code that ran before the last deploy
#
# Order: tests pass here first -> backup of every state store (infra/backup.sh) -> keep the old code -> copy the
# new code -> restart -> /health must answer within 60 seconds, or the old code is put back and restarted. The data
# itself is never changed by a rollback (the backup set is there if a person decides to restore it: aos-restore).
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/anantam}
PREV_DIR=${PREV_DIR:-/opt/anantam.prev}
DATA_DIR=${DATA_DIR:-/var/lib/anantam}
HEALTH_URL=${HEALTH_URL:-http://127.0.0.1:8000/health}
RESTART=${AOS_RESTART:-systemctl restart aos}     # overridable only for a rehearsal without systemd
PY="$APP_DIR/.venv/bin/python"

say() { echo "[deploy] $*"; }

healthy() {
  for _ in $(seq 1 30); do
    curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}

swap_in() {   # $1: folder whose code goes live
  rsync -a --delete --exclude .venv --exclude data --exclude .env "$1/" "$APP_DIR/"
  "$APP_DIR/.venv/bin/pip" install -q --no-cache-dir -r "$APP_DIR/requirements.txt"
}

if [ "${1:-}" = "--rollback" ]; then
  [ -d "$PREV_DIR" ] || { say "No earlier code kept at $PREV_DIR."; exit 1; }
  swap_in "$PREV_DIR"
  $RESTART
  healthy && { say "Rolled back and healthy."; exit 0; }
  say "Rolled back but /health does not answer: journalctl -u aos -n 50"; exit 1
fi

[ -f app/run.py ] && [ -f requirements.txt ] || { say "Run this from the repository folder."; exit 1; }
[ -x "$PY" ] || { say "No $APP_DIR yet: run infra/setup-server.sh first."; exit 1; }
[ "$(realpath .)" != "$(realpath "$APP_DIR")" ] || { say "Run from a checkout, not from $APP_DIR."; exit 1; }

say "1/5 tests on the new code"
"$APP_DIR/.venv/bin/pip" install -q --no-cache-dir -r requirements.txt
env -i PATH=/usr/bin:/bin HOME=/tmp "$PY" -m unittest discover -s tests >/tmp/aos-deploy-tests.log 2>&1 \
  || { say "Tests failed; nothing changed. See /tmp/aos-deploy-tests.log"; exit 1; }

say "2/5 backup of every state store (databases, accounts, studio library, media, photos)"
if [ -z "${AOS_BACKUP:-}" ]; then        # the scripts from this checkout, so a fixed backup is used at once
  install -m 755 infra/backup.sh /usr/local/bin/aos-backup
  install -m 755 infra/restore.sh /usr/local/bin/aos-restore
fi
BACKUP=${AOS_BACKUP:-runuser -u aos -- /usr/local/bin/aos-backup}
export DATA_DIR
$BACKUP pre-deploy || { say "Backup failed; nothing changed."; exit 1; }

say "3/5 keeping the running code at $PREV_DIR"
rsync -a --delete --exclude .venv "$APP_DIR/" "$PREV_DIR/"

say "4/5 new code and restart"
swap_in .
$RESTART

say "5/5 health check"
if healthy; then
  say "Done: $(git rev-parse --short HEAD 2>/dev/null || echo 'new code') is live."
  exit 0
fi
say "/health did not answer: putting the old code back."
swap_in "$PREV_DIR"
$RESTART
healthy && say "Old code is back and healthy. Logs: journalctl -u aos -n 50" \
        || say "Old code is back but /health still fails: journalctl -u aos -n 50"
exit 1
