"""
Database helper. Two backends:
  - mysql  (production, default) via PyMySQL
  - sqlite (zero-setup local dev/testing) via stdlib sqlite3

Backend is chosen by Config.DB_BACKEND. The app uses %s placeholders and dict
rows for both; for sqlite we translate placeholders and use a Row factory.
"""
from flask import g
from config import Config

IS_SQLITE = Config.DB_BACKEND == "sqlite"


# --------------------------------------------------------------------- sqlite
def _sqlite_connect():
    import sqlite3

    conn = sqlite3.connect(Config.SQLITE_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # busy_timeout waits briefly instead of erroring if another connection is writing.
    # (WAL is intentionally NOT enabled here: it misbehaves on OneDrive-synced folders.
    #  On a dedicated Linux server you can re-enable it — see deploy notes.)
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _sqlite_init_schema(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tasks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          title TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'open',
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          started_at TIMESTAMP,
          completed_at TIMESTAMP,
          is_extra INTEGER NOT NULL DEFAULT 0,
          client_key TEXT
        );
        CREATE TABLE IF NOT EXISTS task_photos (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          task_id INTEGER NOT NULL,
          photo_type TEXT NOT NULL,
          file_path TEXT NOT NULL,
          timestamp TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE (task_id, photo_type),
          FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          display_name TEXT NOT NULL,
          role TEXT NOT NULL DEFAULT 'technician',
          active INTEGER NOT NULL DEFAULT 1,
          created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS shifts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          started_at TIMESTAMP NOT NULL,
          ended_at TIMESTAMP,
          -- 1 when the clock-out was generated because the rostered hours ran out
          -- rather than the operator pressing the button.
          auto_closed INTEGER NOT NULL DEFAULT 0,
          -- Id minted on the phone, so replaying a punch queued offline cannot
          -- create the same shift twice.
          client_key TEXT
        );
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_shifts_client_key ON shifts(client_key)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pay_rates (
          -- Hourly rate per operator, for the weekly HR hours export. Its own
          -- table, so wages never ride along in ordinary queries about users, and
          -- only the HR role (and the developer) can read or write it.
          user_id INTEGER PRIMARY KEY,
          rate REAL NOT NULL,
          updated_at TIMESTAMP,
          updated_by TEXT
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shift_colors (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          -- '#rrggbb', lowercase. Matched against a cell's fill by nearest colour,
          -- because the same "colour" pastes slightly differently between files.
          hex TEXT NOT NULL UNIQUE,
          label TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS import_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          ran_at TIMESTAMP NOT NULL,
          ok INTEGER NOT NULL DEFAULT 0,
          -- One sentence for the Schedule page, plus any warnings (one per line).
          -- A refused run records why, so a blocked import is visible rather than silent.
          summary TEXT,
          warnings TEXT
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_columns (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          -- Matches schedule_cells.col_index. Never renumber: the stored cells are
          -- keyed on it, so changing a position would scramble the history.
          position INTEGER NOT NULL UNIQUE,
          -- Header shown in the grid. Free text, so a column kept for someone who
          -- has left keeps their name.
          label TEXT NOT NULL,
          -- The operator account this column pushes shifts to. NULL = pushes to
          -- nobody (a former colleague's column, or one not linked yet).
          user_id INTEGER,
          -- Kept for the book year but greyed out; hidden once retired and cleared.
          retired INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_cells (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          work_date TEXT NOT NULL,
          col_index INTEGER NOT NULL,
          shift TEXT NOT NULL DEFAULT '',
          color TEXT NOT NULL DEFAULT '',
          UNIQUE (work_date, col_index)
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS truck_deliveries (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          -- Minted on the phone before anything is sent, so a submission replayed
          -- from the offline queue updates this row instead of creating a second
          -- delivery. Also how queued photos find their delivery: they carry the
          -- key, not an id the phone could not know while offline.
          client_key TEXT NOT NULL UNIQUE,
          truck_number TEXT NOT NULL,
          -- Folder name in the SharePoint library, e.g. 'Bradford incoming'.
          supplier TEXT NOT NULL,
          created_by TEXT,
          created_at TIMESTAMP NOT NULL,
          -- What the operator said they were sending, so a delivery that is still
          -- missing photos reads as incomplete rather than as finished.
          papers_expected INTEGER NOT NULL DEFAULT 0,
          photos_expected INTEGER NOT NULL DEFAULT 0,
          -- pending -> uploading -> done | failed. Never deleted on failure: a
          -- delivery nobody can see is worse than one that shows as broken.
          upload_state TEXT NOT NULL DEFAULT 'pending',
          uploaded_at TIMESTAMP,
          -- Where it ended up, so the manager list can link straight into SharePoint.
          sp_folder_url TEXT,
          last_error TEXT
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS truck_photos (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          delivery_id INTEGER NOT NULL,
          -- 'papers' or 'truck'.
          slot TEXT NOT NULL,
          -- 1-based position within its slot, taken from the phone, so a photo
          -- that uploads twice overwrites itself instead of duplicating.
          idx INTEGER NOT NULL,
          file_path TEXT NOT NULL,
          taken_at TIMESTAMP,
          -- 1 once this file is in SharePoint. The local copy is kept either way:
          -- the share is a delivery target, not the record.
          pushed INTEGER NOT NULL DEFAULT 0,
          UNIQUE (delivery_id, slot, idx),
          FOREIGN KEY (delivery_id) REFERENCES truck_deliveries(id) ON DELETE CASCADE
        );
        """
    )
    # Phones that said yes to notifications. The address belongs to one browser on
    # one phone; user_id follows whoever is logged in on it.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS push_subs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          endpoint TEXT NOT NULL UNIQUE,
          p256dh TEXT NOT NULL,
          auth TEXT NOT NULL,
          created_at TIMESTAMP NOT NULL
        );
        """
    )
    # What truck_notify.py already sent, so nobody hears the same thing twice.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS truck_notices (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          delivery_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          sent_at TIMESTAMP NOT NULL,
          UNIQUE (delivery_id, user_id, kind)
        );
        """
    )
    # Idempotent migrations for databases created before these columns existed.
    for ddl in (
        "ALTER TABLE tasks ADD COLUMN is_extra INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN client_key TEXT",
        "ALTER TABLE tasks ADD COLUMN started_by TEXT",
        "ALTER TABLE tasks ADD COLUMN completed_by TEXT",
        "ALTER TABLE tasks ADD COLUMN on_hold INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN hold_started_at TIMESTAMP",
        "ALTER TABLE tasks ADD COLUMN held_seconds INTEGER NOT NULL DEFAULT 0",
        # Set when a manager edits the time by hand, so later photo uploads
        # don't overwrite it ("manual time wins").
        "ALTER TABLE tasks ADD COLUMN started_manual INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN completed_manual INTEGER NOT NULL DEFAULT 0",
        # Operator-created 'rent' jobs (hours worked to pay on-site rent),
        # tracked separately from unplanned 'extra' jobs.
        "ALTER TABLE tasks ADD COLUMN is_rent INTEGER NOT NULL DEFAULT 0",
        # Daily recurring tasks: is_daily=1 marks a (hidden) template; each day an
        # instance is generated with daily_of set to that template's id.
        "ALTER TABLE tasks ADD COLUMN is_daily INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE tasks ADD COLUMN daily_of INTEGER",
        # 1 when a daily instance was closed by the end-of-day sweep rather than
        # by an operator finishing it. Invisible in the UI (it counts as a normal
        # completion), but it keeps the two apart when digging through the data.
        "ALTER TABLE tasks ADD COLUMN auto_closed INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE schedule_cells ADD COLUMN color TEXT NOT NULL DEFAULT ''",
        # Operator a job was tagged for with "@Name" in the published line, so
        # their own jobs sort first and stand out in their list.
        "ALTER TABLE tasks ADD COLUMN assigned_to TEXT",
        # When a cell's shift/color last actually changed, so operators can be
        # warned about swaps to their own upcoming shifts (see /api/schedule-changes).
        "ALTER TABLE schedule_cells ADD COLUMN updated_at TEXT",
        # Last time an operator acknowledged seeing their schedule. Changes with
        # updated_at newer than this raise the "your schedule changed" banner.
        "ALTER TABLE users ADD COLUMN schedule_seen_at TEXT",
        # 0 = on the roster but not paid through the weekly hours export (an agency
        # worker, say). Deliberately separate from "has no rate set": a missing rate
        # is a mistake worth warning about, while this is a decision. Defaults to 1,
        # so nobody drops off payroll unless somebody says so.
        "ALTER TABLE users ADD COLUMN on_payroll INTEGER NOT NULL DEFAULT 1",
        # A truck is started (papers in, clock running) and later stopped. The
        # default is 'completed' on purpose: rows from before the split, and
        # one-step submissions still queued on a phone, were already unloaded.
        "ALTER TABLE truck_deliveries ADD COLUMN status TEXT NOT NULL DEFAULT 'completed'",
        "ALTER TABLE truck_deliveries ADD COLUMN finished_at TIMESTAMP",
        "ALTER TABLE truck_deliveries ADD COLUMN finished_by TEXT",
        # Minted on the phone per photo. The server numbers keyed photos itself,
        # so two phones adding to one truck can't overwrite each other.
        "ALTER TABLE truck_photos ADD COLUMN photo_key TEXT",
        # Approval step: waiting -> approved -> started -> completed. created_at is
        # the arrival. No unload_started_at = from before this step existed.
        "ALTER TABLE truck_deliveries ADD COLUMN approved_at TIMESTAMP",
        "ALTER TABLE truck_deliveries ADD COLUMN approved_by TEXT",
        "ALTER TABLE truck_deliveries ADD COLUMN unload_started_at TIMESTAMP",
        "ALTER TABLE truck_deliveries ADD COLUMN unload_started_by TEXT",
        # off | silent | sound; NULL = the default for the role (truck_notify.wants).
        "ALTER TABLE users ADD COLUMN notify_arrived TEXT",
        "ALTER TABLE users ADD COLUMN notify_ready TEXT",
        "ALTER TABLE users ADD COLUMN truck_approver INTEGER NOT NULL DEFAULT 0",
    ):
        try:
            conn.execute(ddl)
        except Exception:
            pass  # column already present
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_client_key ON tasks(client_key)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_truck_photo_key ON truck_photos(photo_key)")
    conn.commit()


# ---------------------------------------------------------------------- mysql
def _mysql_connect():
    import pymysql

    return pymysql.connect(
        host=Config.DB_HOST,
        port=Config.DB_PORT,
        user=Config.DB_USER,
        password=Config.DB_PASSWORD,
        database=Config.DB_NAME,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )


# --------------------------------------------------------------------- shared
def get_db():
    if "db" not in g:
        g.db = _sqlite_connect() if IS_SQLITE else _mysql_connect()
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def _prep(sql):
    # sqlite uses ? placeholders; the app writes %s everywhere
    return sql.replace("%s", "?") if IS_SQLITE else sql


def query(sql, args=None, one=False):
    db = get_db()
    cur = db.cursor()
    cur.execute(_prep(sql), args or ())
    rows = cur.fetchall()
    if IS_SQLITE:
        rows = [dict(r) for r in rows]
    cur.close()
    return (rows[0] if rows else None) if one else rows


def execute(sql, args=None):
    """Run a write statement, commit, return lastrowid."""
    db = get_db()
    cur = db.cursor()
    cur.execute(_prep(sql), args or ())
    last_id = cur.lastrowid
    db.commit()
    cur.close()
    return last_id


def execute_many(sql, rows):
    """Run one write statement for many rows in a SINGLE transaction.

    execute() commits per statement, which is right for one row and ruinous for a
    thousand. The roster import writes a cell at a time - around a thousand of them
    once the window reached 17 weeks - so it paid a thousand commits and took the
    "Import now" request past gunicorn's 30s timeout; the worker was killed mid-write
    and the browser got an Internal Server Error.
    """
    rows = list(rows)
    if not rows:
        return 0
    db = get_db()
    cur = db.cursor()
    cur.executemany(_prep(sql), rows)
    db.commit()
    cur.close()
    return len(rows)


def init_app(app):
    app.teardown_appcontext(close_db)
    if IS_SQLITE:
        conn = _sqlite_connect()
        _sqlite_init_schema(conn)
        conn.close()
