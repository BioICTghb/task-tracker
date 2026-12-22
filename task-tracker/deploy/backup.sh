#!/usr/bin/env bash
# Nightly backup of the database and photos to ~/backups, then to the file share.
# Installed in the crontab, see SERVER.md. Restoring is described there too.
set -euo pipefail
umask 077                       # the database holds wages and password hashes

APP="$HOME/task-tracker/task-tracker"
DEST="$HOME/backups"
mkdir -p "$DEST/uploads"
exec 9>"$DEST/.lock"
flock -n 9 || exit 0

PY="$APP/.venv/bin/python"
OFFSITE="$APP/offsite_backup.py"
trap '"$PY" "$OFFSITE" --local-failed' ERR      # shown on the dashboard

# A consistent copy even while the app is writing. Checked before it counts.
NEW="$DEST/dev-$(date +%F).db"
sqlite3 "$APP/dev.db" ".timeout 10000" ".backup '$NEW.tmp'"
[ "$(sqlite3 "$NEW.tmp" 'PRAGMA integrity_check')" = ok ]
mv "$NEW.tmp" "$NEW"

# No --delete: a photo removed by accident stays in the backup.
rsync -a --exclude=.thumbs "$APP/uploads/" "$DEST/uploads/"

# The newest 3 databases; the share keeps the same number (KEEP in offsite_backup.py).
find "$DEST" -maxdepth 1 -name 'dev-*.db' | sort -r | tail -n +4 | xargs -r rm --
echo "$(date '+%F %T')  ok: $(basename "$NEW"), $(find "$DEST/uploads" -type f | wc -l) photos"

trap - ERR                      # it reports its own failures
"$PY" "$OFFSITE"
