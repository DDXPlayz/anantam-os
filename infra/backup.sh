#!/usr/bin/env bash
# Nightly consistent backup of the database; keeps 14 days. Copy off-server weekly (see Setup Guide).
set -euo pipefail
DATA_DIR=/var/lib/anantam
STAMP=$(date +%Y%m%d)
sqlite3 "$DATA_DIR/aos.db" ".backup '$DATA_DIR/backups/aos-$STAMP.db'"
gzip -f "$DATA_DIR/backups/aos-$STAMP.db"
find "$DATA_DIR/backups" -name 'aos-*.db.gz' -mtime +14 -delete
