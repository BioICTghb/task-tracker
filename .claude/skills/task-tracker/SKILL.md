---
name: task-tracker
description: >-
  Operate and maintain the Biopower Task Tracker — an offline-first Flask PWA where
  managers publish tasks and operators document jobs with before/after/progress photos.
  Use for routine data edits (delete/reopen tasks, fix photos/timestamps), feature work,
  the commit-to-GitHub flow, the Cloudflare tunnel/hosting, and deployment. Triggers on
  "task tracker", "biopower-tasks", a job/task number to edit, tunnel/502/1033 issues,
  or the daily/rent/extra/on-hold/report features.
---

# Task Tracker — operating manual

Offline-first Flask PWA (SQLite, service worker, IndexedDB outbox), live at
**https://biopower-tasks.org** on an Ubuntu VM. The rules behind each feature are in
`CLAUDE.md`; the server (deploy, cron, troubleshooting, backup, rebuild) is in
`task-tracker/deploy/SERVER.md`. This file holds the recipes.

- **Edit code** in the clone, under `task-tracker/`. Commit and push to `main`.
- **Live data is on the VM** (`/home/sebastien/task-tracker/task-tracker`: `dev.db`,
  `uploads/`). A local `dev.db` never affects the site.
- `sudo` on the VM asks for a password, so the user runs `systemctl restart` themselves.

## Editing live data

Prefer the app's own buttons. Otherwise over SSH, from the app folder on the VM, after
taking a copy with `bash deploy/backup.sh`:

```bash
.venv/bin/python -c "
import sqlite3
from config import Config
con=sqlite3.connect(Config.SQLITE_PATH); con.row_factory=sqlite3.Row
con.execute('PRAGMA busy_timeout=8000')
# ... work ...
"
```

- `Config.SQLITE_PATH` = the live `dev.db`; `Config.UPLOAD_ROOT` = the live `uploads`.
- **Deleting a task** = delete photo FILES on disk + `task_photos` rows + cached thumbnails
  under `uploads/.thumbs/w*/…/<id>_*` + the `tasks` row. Always show the task first.
- **Removing photos** = delete the files + rows + the matching `.thumbs` cache entries.
- **Never lose field photos.** A test once ran `rm -rf uploads/2026` and destroyed real
  ones. Never run destructive filesystem commands against the live `uploads`, and test with
  an isolated temp `UPLOAD_ROOT`. The nightly copy is in `~/backups/uploads`.

### Reopening a task (the timestamp rule)
Set `status='open'`. Then: if `started_manual=1`/`completed_manual=1`, **keep** those
timestamps (a manager set them by hand); if `0`, **clear** the corresponding
`started_at`/`completed_at` (+ `started_by`/`completed_by`) since they came from photos.

## Testing (always, before committing)

Use a temp database with Flask's test client, never live data. Seed login: `manager` /
`biopower`.

```python
import os, sys, tempfile
sys.path.insert(0, "<clone>/task-tracker")
tmp = tempfile.mkdtemp()
os.environ.update({"SQLITE_PATH": os.path.join(tmp, "t.db"), "UPLOAD_ROOT": os.path.join(tmp, "up"),
  "SECRET_KEY": "t", "SESSION_COOKIE_SECURE": "0", "FLASK_DEBUG": "0",
  "WEBPUSH_KEY": os.path.join(tmp, "k.pem")})
import app as m; app = m.app; import db as d
c = app.test_client()
c.post("/login", data={"username": "manager", "password": "biopower"}, follow_redirects=True)
```

- `node --check` every changed script, and look at changed pages in light and dark, on a
  phone width too.
- For a refactor, run one scenario against the old and the new code and compare every
  response and table.
- `sync.js` and `db.js` also run inside the service worker, where there is no `window` or
  `document`.

## Commit

- Bump `APP_VERSION` in `app.py` on a release. The cache name follows the static files by itself.
- Commit author is `sebastien.poncelet@biopower.be`, already configured. `CLAUDE.md` has the
  attribution line.
- Never commit `.env`, `dev.db`, `uploads/`, logs or backups. Data edits are not commits.
