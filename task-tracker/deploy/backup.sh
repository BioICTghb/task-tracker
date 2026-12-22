#!/usr/bin/env bash
# Nightly backup of the database and photos to ~/backups on the same server.
# Installed in the crontab, see SERVER.md. Restoring is described there too.
set -euo pipefail
umask 077                       # the database holds wages and password hashes

APP="$HOME/task-tracker/task-tracker"
DEST="$HOME/backups"
mkdir -p "$DEST/uploads"
exec 9>"$DEST/.lock"
flock -n 9 || exit 0

# A consistent copy even while the app is writing. Checked before it counts.
NEW="$DEST/dev-$(date +%F).db"
sqlite3 "$APP/dev.db" ".timeout 10000" ".backup '$NEW.tmp'"
[ "$(sqlite3 "$NEW.tmp" 'PRAGMA integrity_check')" = ok ]
mv "$NEW.tmp" "$NEW"

# No --delete: a photo removed by accident stays in the backup.
rsync -a --exclude=.thumbs "$APP/uploads/" "$DEST/uploads/"

find "$DEST" -maxdepth 1 -name 'dev-*.db' -mtime +30 -delete
echo "$(date '+%F %T')  ok: $(basename "$NEW"), $(find "$DEST/uploads" -type f | wc -l) photos"
