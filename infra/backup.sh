#!/usr/bin/env bash
# Backup of every state store, consistent while Arthur runs; keeps 14 days (and always the newest 3 sets).
# Installed as /usr/local/bin/aos-backup and run as the aos user by cron at 03:17 India time (see setup-server.sh):
#   aos-backup                a nightly set          aos-backup pre-deploy    a set named for deploy.sh
# One set is backups/<stamp>-<label>/:
#   db/aos.db.gz db/identity.sqlite.gz db/library.db.gz   the main database, accounts (passkeys, face templates,
#                                                         audit) and the studio library, copied with SQLite's
#                                                         online backup, then checked
#   files/data/ (files/photos/ files/media/)              the data folder (media, photo library, prefs, logs) and
#                                                         the photo library and media folders if they live
#                                                         elsewhere; unchanged files are hard links to the last set
#   MANIFEST                                              what came from where; infra/restore.sh reads it
# Off-site: set BACKUP_REMOTE (an rclone remote, e.g. "b2:anantam-backups") in the secret file and install rclone
# with a config the aos user can read. Without it the sets live on this server only, and every run says so.
set -euo pipefail
umask 077

ENV_FILE=${AOS_ENV_FILE:-/etc/anantam/aos.env}
APP_DIR=${APP_DIR:-/opt/anantam}
DATA_DIR=${DATA_DIR:-/var/lib/anantam}
KEEP_DAYS=${KEEP_DAYS:-14}
LABEL=${1:-nightly}
PY=${AOS_PYTHON:-python3}

say() { echo "[backup] $*"; }

# A setting from the environment, else from the secret file. The file is read, never sourced: values aren't code.
setting() {
  local v="${!1:-}"
  if [ -z "$v" ] && [ -r "$ENV_FILE" ]; then
    v=$(grep -E "^[[:space:]]*$1[[:space:]]*=" "$ENV_FILE" | tail -n 1 | cut -d= -f2- \
        | sed -E "s/^[[:space:]]+//; s/[[:space:]]+\$//; s/^[\"']//; s/[\"']\$//") || true
  fi
  printf '%s' "$v"
}
absolute() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s/%s' "$APP_DIR" "$1" ;; esac; }
inside() { case "$1/" in "$2"/*) return 0 ;; *) return 1 ;; esac; }   # $1 is $2 or under it

# The same paths the server uses (app/api/identity.py, app/wiring_studio.py, app/wiring_media.py).
AOS_DB_PATH=$(absolute "$(setting AOS_DB_PATH)")
[ "$AOS_DB_PATH" != "$APP_DIR/" ] || AOS_DB_PATH=$DATA_DIR/aos.db
DATA_TREE=$(dirname "$AOS_DB_PATH")
IDENTITY_DB_PATH=$(setting IDENTITY_DB_PATH); IDENTITY_DB_PATH=$(absolute "${IDENTITY_DB_PATH:-$DATA_TREE/identity.sqlite}")
PHOTO_LIBRARY_DIR=$(setting PHOTO_LIBRARY_DIR); PHOTO_LIBRARY_DIR=$(absolute "${PHOTO_LIBRARY_DIR:-$DATA_TREE/photos}")
MEDIA_DIR=$(setting AOS_MEDIA_DIR); MEDIA_DIR=$(absolute "${MEDIA_DIR:-$DATA_TREE/media}")
STUDIO_DB_PATH=$PHOTO_LIBRARY_DIR/.studio/library.db
BACKUP_DIR=${BACKUP_DIR:-$DATA_DIR/backups}

# Databases are copied on their own (consistently); credentials for rclone never go into a backup.
EXCLUDES='*.db
*.db-wal
*.db-shm
*.db-journal
*.sqlite
*.sqlite-wal
*.sqlite-shm
*.sqlite-journal
*.lock
/.config/
/.cache/'
if inside "$BACKUP_DIR" "$DATA_TREE"; then EXCLUDES="$EXCLUDES
/${BACKUP_DIR#"$DATA_TREE"/}/"; fi

mkdir -p "$BACKUP_DIR"
STAMP=$(date +%Y%m%d-%H%M%S)
NAME="$STAMP-$LABEL"
PREV=$(find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort | tail -n 1)
WORK="$BACKUP_DIR/.partial-$NAME"
rm -rf -- "$WORK"
mkdir -p "$WORK/db" "$WORK/files"
: > "$WORK/MANIFEST"
FAILED=0
say "set $NAME"

db_copy() {   # $1 name in the set, $2 the live database
  if [ ! -f "$2" ]; then say "    $1: none at $2 (skipped)"; return 0; fi
  if ! "$PY" - "$2" "$WORK/db/$1" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)                      # SQLite's online backup: a consistent copy while the server writes
check = dst.execute("PRAGMA quick_check").fetchone()[0]
dst.close(); src.close()
sys.exit(0 if check == "ok" else f"quick_check: {check}")
PY
  then say "    $1: the copy FAILED its check"; FAILED=1; return 0; fi
  gzip -f "$WORK/db/$1"
  printf 'db\t%s\t%s\n' "$1" "$2" >> "$WORK/MANIFEST"
  say "    $1 <- $2"
}

tree_copy() {   # $1 name in the set, $2 the live folder
  if [ ! -d "$2" ]; then say "    $1/: no folder at $2 (skipped)"; return 0; fi
  local link=()
  [ -n "$PREV" ] && [ -d "$PREV/files/$1" ] && link=("--link-dest=$PREV/files/$1")
  mkdir -p "$WORK/files/$1"
  rsync -a --delete ${link[@]+"${link[@]}"} --exclude-from=<(printf '%s\n' "$EXCLUDES") "$2/" "$WORK/files/$1/" \
    || { say "    $1/: copy FAILED"; FAILED=1; return 0; }
  printf 'tree\t%s\t%s\n' "$1" "$2" >> "$WORK/MANIFEST"
  say "    $1/ <- $2"
}

db_copy aos.db "$AOS_DB_PATH"
db_copy identity.sqlite "$IDENTITY_DB_PATH"
db_copy library.db "$STUDIO_DB_PATH"
tree_copy data "$DATA_TREE"
inside "$PHOTO_LIBRARY_DIR" "$DATA_TREE" || tree_copy photos "$PHOTO_LIBRARY_DIR"
inside "$MEDIA_DIR" "$DATA_TREE" || tree_copy media "$MEDIA_DIR"

mv -- "$WORK" "$BACKUP_DIR/$NAME"
SET="$BACKUP_DIR/$NAME"
say "saved $SET ($(du -sh "$SET" 2>/dev/null | cut -f1) on disk, shared files counted once per set)"

# Off-site copy of nightly sets: databases per set, folders into one growing copy (rclone copy never deletes).
REMOTE=$(setting BACKUP_REMOTE)
if [ "$LABEL" != nightly ]; then
  :
elif [ -n "$REMOTE" ] && command -v rclone >/dev/null 2>&1; then
  if rclone copy "$SET/db" "$REMOTE/sets/$NAME/db" && rclone copyto "$SET/MANIFEST" "$REMOTE/sets/$NAME/MANIFEST"; then
    for t in "$SET"/files/*/; do
      [ -d "$t" ] || continue
      rclone copy "$t" "$REMOTE/files/$(basename "$t")" || FAILED=1
    done
  else
    FAILED=1
  fi
  [ "$FAILED" = 0 ] && say "copied off-site to $REMOTE" || say "WARNING: the off-site copy to $REMOTE FAILED"
elif [ -n "$REMOTE" ]; then
  say "WARNING: BACKUP_REMOTE is set but rclone is not installed: backups are on-server only."
else
  say "WARNING: BACKUP_REMOTE is not set: backups are on-server only and are lost with this server."
fi

# Keep KEEP_DAYS days, but never fewer than the newest 3 sets (a broken backup must not empty the folder).
SETS=()                                    # (no mapfile, no empty "${a[@]}": macOS still has bash 3.2)
while IFS= read -r s; do SETS+=("$s"); done < <(find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort)
for ((i = 0; i < ${#SETS[@]} - 3; i++)); do
  [ -n "$(find "${SETS[i]}" -maxdepth 0 -mtime +"$KEEP_DAYS")" ] && rm -rf -- "${SETS[i]}"
done
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -name '.partial-*' -mtime +1 -exec rm -rf -- {} +
find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'aos-*.db.gz' -o -name 'pre-deploy-*.db' \) -mtime +"$KEEP_DAYS" -delete

[ "$FAILED" = 0 ] || { say "finished WITH ERRORS (see above)"; exit 1; }
say "done"
