#!/usr/bin/env bash
# Put a backup set (infra/backup.sh) back. Run as root on the server:
#   sudo aos-restore                       list the sets
#   sudo aos-restore 20261224-031700-nightly    restore that set (asks first; --yes to skip the question)
#   sudo aos-restore latest
# Order: check the set -> stop Arthur -> a "pre-restore" backup of what is there now -> put each database and
# folder back where the set's MANIFEST says it came from -> start Arthur -> /health must answer within 60 seconds.
# If anything goes wrong part-way, Arthur stays stopped and the pre-restore set holds the state from before.
set -euo pipefail

DATA_DIR=${DATA_DIR:-/var/lib/anantam}
BACKUP_DIR=${BACKUP_DIR:-$DATA_DIR/backups}
HEALTH_URL=${HEALTH_URL:-http://127.0.0.1:8000/health}
OWNER=${AOS_OWNER:-aos:aos}
STOP=${AOS_STOP:-systemctl stop aos}          # overridable only for a rehearsal without systemd
START=${AOS_START:-systemctl start aos}
BACKUP=${AOS_BACKUP:-runuser -u aos -- /usr/local/bin/aos-backup}
PY=${AOS_PYTHON:-python3}

say() { echo "[restore] $*"; }
sets() { find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*' | sed 's#.*/##' | sort; }

WANT=${1:-}
YES=${2:-}
if [ -z "$WANT" ]; then
  say "Sets in $BACKUP_DIR (newest last):"; sets; say "Restore one with: sudo aos-restore <set> (or latest)"; exit 0
fi
[ "$WANT" = latest ] && WANT=$(sets | grep -v -- '-pre-restore$' | tail -n 1)
SET="$BACKUP_DIR/$WANT"
case "$WANT" in */*|.*|'') say "Give a set name from the list."; exit 1 ;; esac
[ -f "$SET/MANIFEST" ] || { say "No backup set at $SET."; exit 1; }

say "1/6 checking $WANT"
while IFS=$'\t' read -r kind name path; do
  case "$kind" in
    db)   gzip -t "$SET/db/$name.gz" || { say "$name.gz is damaged; nothing changed."; exit 1; } ;;
    tree) [ -d "$SET/files/$name" ] || { say "files/$name is missing; nothing changed."; exit 1; } ;;
  esac
  say "    $kind $name -> $path"
done < "$SET/MANIFEST"

if [ "$YES" != "--yes" ]; then
  read -r -p "[restore] Stop Arthur and replace the data above with $WANT? Type yes: " answer
  [ "$answer" = yes ] || { say "Nothing changed."; exit 1; }
fi

say "2/6 stopping Arthur"
$STOP
trap 'say "Stopped part-way: Arthur is NOT running. What was there before is in the newest *-pre-restore set; start Arthur with: systemctl start aos"' ERR

say "3/6 backing up what is there now (pre-restore)"
$BACKUP pre-restore

say "4/6 databases"
while IFS=$'\t' read -r kind name path; do
  [ "$kind" = db ] || continue
  tmp="$path.restoring"
  mkdir -p "$(dirname "$path")"
  gzip -dc "$SET/db/$name.gz" > "$tmp"
  "$PY" - "$tmp" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1]); r = c.execute("PRAGMA quick_check").fetchone()[0]; c.close()
sys.exit(0 if r == "ok" else f"quick_check: {r}")
PY
  rm -f -- "$path-wal" "$path-shm" "$path-journal"      # an old write-ahead log must not be replayed onto it
  mv -f -- "$tmp" "$path"
  chown "$OWNER" "$path"
  say "    $name -> $path"
done < "$SET/MANIFEST"

say "5/6 folders"
while IFS=$'\t' read -r kind name path; do
  [ "$kind" = tree ] || continue
  mkdir -p "$path"
  # Databases and the backups folder are not in the set; excluded names are also never deleted here.
  rsync -a --delete --exclude='*.db' --exclude='*.db-*' --exclude='*.sqlite' --exclude='*.sqlite-*' \
    --exclude='/backups/' --exclude='/.config/' --exclude='/.cache/' --exclude='*.restoring' --exclude='*.lock' \
    "$SET/files/$name/" "$path/"
  chown -R "$OWNER" "$path"
  say "    files/$name -> $path"
done < "$SET/MANIFEST"
trap - ERR

say "6/6 starting Arthur"
$START
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then say "Restored $WANT and healthy."; exit 0; fi
  sleep 2
done
say "Restored $WANT but /health does not answer: journalctl -u aos -n 50 and curl -s $HEALTH_URL"
exit 1
