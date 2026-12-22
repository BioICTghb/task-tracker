# Biopower Task Tracker

An offline-first web app (PWA) for an industrial site, live at **https://biopower-tasks.org**.

- **Managers** paste a job list, follow the day on a dashboard, and read reports.
- **Operators** document each job with before, progress and after photos, clock in and out,
  see their roster, and register incoming trucks. Everything works without a connection and
  syncs by itself.
- **Transport** approves trucks and gets a notification when one arrives.
- **HR** keeps the hourly rates and receives a weekly hours workbook.

## Where to find things

| | |
|---|---|
| [`CLAUDE.md`](CLAUDE.md) | The rules behind each feature and why they are that way. Read before changing behaviour |
| [`task-tracker/deploy/SERVER.md`](task-tracker/deploy/SERVER.md) | The server: deploy, scheduled jobs, troubleshooting, backup, rebuild |
| [`.claude/skills/task-tracker/SKILL.md`](.claude/skills/task-tracker/SKILL.md) | Recipes for testing and for editing live data |

## The code (`task-tracker/`)

| File | What it does |
|---|---|
| `app.py` | All pages and the API |
| `db.py`, `config.py` | SQLite access, schema and migrations; settings from `.env` |
| `roster_import.py`, `schedule_io.py` | Roster from the master Excel |
| `hr_export.py`, `hr_template.xlsx` | Weekly hours workbook for HR |
| `truck_push.py`, `sharepoint.py` | Truck photos to SharePoint |
| `truck_notify.py` | Lock-screen notifications |
| `static/js/db.js`, `sync.js` | What a phone stores, and how it sends it. Shared by the pages and the service worker |
| `static/service-worker.js` | Offline pages, notifications, background sync |

Photos are saved first in an outbox on the phone (IndexedDB) and leave it only once the
server has confirmed them. Every item carries its own key, so sending one twice is harmless.

## Run it locally

```powershell
cd task-tracker
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python app.py
```

Open http://localhost:5000. An empty database starts with the login `manager` / `biopower`;
change that password on any installation others can reach.
