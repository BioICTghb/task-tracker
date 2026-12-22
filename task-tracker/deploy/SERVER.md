# The server

Ubuntu 24.04 VM on Proxmox, user `sebastien`. The app is a git checkout in
`~/task-tracker`, with the app itself in `~/task-tracker/task-tracker`.

| What | Where |
|---|---|
| App | systemd `tasktracker`: gunicorn on `127.0.0.1:5000` ([unit](tasktracker.service)) |
| Public address | systemd `cloudflared`, tunnel `tasktracker` ([config](cloudflared-config.yml)) |
| Scheduled jobs | crontab of `sebastien` ([copy](crontab.example)) |
| Database, photos | `dev.db` and `uploads/` in the app folder |
| Settings | `.env` in the app folder ([example](../.env.example)) |
| Credentials, all 0600 and never in git | `~/.roster.env` (file share), `~/.sharepoint.env`, `~/.webpush_key.pem`, `~/.hrmail.env` (unused) |
| Backups | `~/backups` |

Replacing `~/.webpush_key.pem` silently disconnects every phone's notifications.

## Deploy

```bash
cd ~/task-tracker && git pull && sudo systemctl restart tasktracker
```

If `requirements.txt` changed, first run
`~/task-tracker/task-tracker/.venv/bin/pip install -r ~/task-tracker/task-tracker/requirements.txt`.
Database changes apply themselves when the app starts.

## Scheduled jobs

| Job | When (UTC) | Log in `~` |
|---|---|---|
| `roster_import.py`: roster from the master Excel | hourly at :20 | `roster_import.log` |
| `hr_export.py`: last week's hours for HR | Tuesday 06:40 | `hr_export.log` |
| `truck_push.py`: truck photos to SharePoint | every minute | `truck_push.log` |
| `truck_notify.py`: reminders and retries | every minute | `truck_notify.log` |
| `deploy/backup.sh` | 01:30 | `backup.log` |

## When something is wrong

| Symptom | Look at |
|---|---|
| 502 | The app is down: `systemctl status tasktracker`, `journalctl -u tasktracker -n 50` |
| 1033 or 530 | The tunnel is down: `systemctl status cloudflared`, `journalctl -u cloudflared -n 50` |
| Everyone is logged out | `SECRET_KEY` in `.env` changed |
| Roster not updating | The last import on the Schedule page. Usually someone has the master open in Excel |
| Trucks stay QUEUED or FAILED | The reason on the Trucks page, then `truck_push.log`. An expired SharePoint secret is named there |

`curl -s http://127.0.0.1:5000/healthz` on the server answers `{"ok":true}` when the app is up.

## Backup and restore

Every night `~/backups` gets a checked copy of the database (`dev-<date>.db`, the newest 3
are kept) and any new photos. `offsite_backup.py` then copies both to the file share and
reads the database back to compare. Photos are one copy, not three, and photos deleted in
the app stay in it.

The share folder is `BACKUP_SMB_DIR` in `~/.roster.env`, using the login in that file. Only
administrators may have access: the database holds wages. If that account's password
changes, update it there, or this copy, the roster import and the HR export all stop. A
failed backup, or none for two days, shows on the manager dashboard; details are in
`backup.log`. If the VM is lost, copy the files back from the share.

Restore a day's database:

```bash
sudo systemctl stop tasktracker
cd ~/task-tracker/task-tracker
mkdir -p ~/before-restore && mv dev.db dev.db-wal dev.db-shm ~/before-restore/ 2>/dev/null
cp ~/backups/dev-2026-12-22.db dev.db
sudo systemctl start tasktracker
```

Restore photos: `rsync -a --ignore-existing ~/backups/uploads/ ~/task-tracker/task-tracker/uploads/`

## Rebuild on a new VM

1. `sudo apt install -y git python3-venv sqlite3 rsync`
2. ```bash
   cd ~ && git clone https://github.com/BioICTghb/task-tracker.git
   cd task-tracker/task-tracker && python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
3. Put back `.env`, `dev.db`, `uploads/` and the credential files. Use the **same**
   `SECRET_KEY`, and `chmod 600` the credentials.
4. Turn on WAL once: `sqlite3 dev.db "PRAGMA journal_mode=WAL"`
5. Copy [`tasktracker.service`](tasktracker.service) to `/etc/systemd/system/`, then
   `sudo systemctl enable --now tasktracker`.
6. Install `cloudflared` in `/usr/local/bin`. Copy
   [`cloudflared-config.yml`](cloudflared-config.yml) to `/etc/cloudflared/config.yml` with the
   tunnel's `.json` credentials beside it, stop the tunnel on the old machine, then
   `sudo cloudflared service install`.
7. `crontab deploy/crontab.example`, after adding any other jobs the old server ran.
