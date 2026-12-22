"""Push recorded truck deliveries to the SharePoint transports library.

Runs from cron every minute. Deliberately *not* done inside the web request: an
operator on the floor must not wait for Microsoft, and a dead share must not cost
us the delivery. The app records everything locally first; this drains it.

    */1 * * * * cd ~/task-tracker/task-tracker && .venv/bin/python truck_push.py >> ~/truck-push.log 2>&1

Rules that matter:
  * A truck's papers go up as soon as it is started. Photos added after stopping
    follow in a later run: each one sets the delivery back to 'pending'.
  * Photos the phone announced up front (the papers) are waited for, so half a
    set isn't filed as if it were complete.
  * The truck-number folder is created if absent and reused if present, so the
    same truck coming back adds to its own history.
  * Filenames carry the date and time, so a second visit never overwrites the
    first - a folder named after a truck number is otherwise a collision waiting
    to happen.
  * The local copies are kept. SharePoint is a delivery target, not the record.
"""

import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sharepoint  # noqa: E402

LOCK = os.path.expanduser("~/.truck_push.lock")
# Deliveries whose photos are still trickling in are left alone for this long
# before being treated as abandoned, so a phone syncing slowly isn't filed
# half-finished.
INCOMPLETE_GRACE_HOURS = 6


def log(msg):
    print("%s  %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def stamp(dt_text):
    """2026-12-21 09:12:44 -> 2026-12-21_091244. Sorts chronologically in Explorer."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(str(dt_text)[:26], fmt).strftime("%Y-%m-%d_%H%M%S")
        except ValueError:
            continue
    return datetime.now().strftime("%Y-%m-%d_%H%M%S")


def push_one(client, db, delivery, upload_root):
    """Upload every not-yet-pushed photo of one delivery. Returns (sent, skipped, folder_url)."""
    photos = db.query(
        "SELECT id, slot, idx, file_path, pushed FROM truck_photos "
        "WHERE delivery_id=%s ORDER BY slot, idx", (delivery["id"],))

    folder = client.ensure_folder(delivery["supplier"], delivery["truck_number"])
    folder_path = "%s/%s" % (delivery["supplier"], delivery["truck_number"])
    when = stamp(delivery["created_at"])

    sent = skipped = 0
    for p in photos:
        if p["pushed"]:
            continue
        local = os.path.join(upload_root, p["file_path"].replace("/", os.sep))
        if not os.path.exists(local):
            log("  missing local file, skipped: %s" % p["file_path"])
            skipped += 1
            continue
        with open(local, "rb") as fh:
            data = fh.read()
        name = "%s_%s%d.jpg" % (when, p["slot"], p["idx"])
        client.upload(folder_path, name, data)
        db.execute("UPDATE truck_photos SET pushed=1 WHERE id=%s", (p["id"],))
        sent += 1
    return sent, skipped, folder.get("webUrl")


def run(once=True):
    cfg = sharepoint.load_config()
    if not cfg:
        log("~/.sharepoint.env missing or incomplete - nothing pushed, nothing lost.")
        return 1

    # Import the app only once we know we have work to do: it pulls in Flask.
    import app as application
    import db

    with application.app.app_context():
        # 'uploading' too: main() holds a lock, so one seen here was left behind by
        # a run that got killed, and nothing else would ever pick it up again.
        pending = db.query(
            "SELECT * FROM truck_deliveries "
            "WHERE upload_state IN ('pending','failed','uploading') "
            "ORDER BY created_at")
        if not pending:
            return 0

        client = sharepoint.Client(cfg)
        upload_root = application.app.config["UPLOAD_ROOT"]

        for d in pending:
            have = db.query("SELECT COUNT(*) AS n FROM truck_photos WHERE delivery_id=%s",
                            (d["id"],), one=True)["n"]
            expected = (d["papers_expected"] or 0) + (d["photos_expected"] or 0)
            if have < expected:
                # Still arriving from the phone. Wait, unless it has been waiting
                # far too long - then send what we have rather than nothing, and
                # say so on the Trucks page.
                age_h = 0
                try:
                    age_h = (datetime.now() - datetime.strptime(
                        str(d["created_at"])[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
                except ValueError:
                    pass
                if age_h < INCOMPLETE_GRACE_HOURS:
                    log("truck %s: %d/%d photos in, waiting" % (d["truck_number"], have, expected))
                    continue
                log("truck %s: only %d/%d photos after %.1fh - sending what we have"
                    % (d["truck_number"], have, expected, age_h))

            db.execute("UPDATE truck_deliveries SET upload_state='uploading' WHERE id=%s",
                       (d["id"],))
            try:
                sent, skipped, url = push_one(client, db, d, upload_root)
            except sharepoint.SharePointError as e:
                # Keep the delivery and the reason. The next run retries; a
                # manager sees why in the meantime instead of a silent gap.
                db.execute("UPDATE truck_deliveries SET upload_state='failed', "
                           "last_error=%s WHERE id=%s", (str(e)[:500], d["id"]))
                log("truck %s FAILED: %s" % (d["truck_number"], e))
                continue
            db.execute(
                "UPDATE truck_deliveries SET upload_state='done', uploaded_at=%s, "
                "sp_folder_url=%s, last_error=NULL WHERE id=%s",
                (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), url, d["id"]))
            # A photo that landed while we were uploading wasn't in our list, and
            # the web side only re-queues deliveries already marked done.
            left = db.query("SELECT COUNT(*) AS n FROM truck_photos WHERE delivery_id=%s "
                            "AND pushed=0", (d["id"],), one=True)["n"]
            if left > skipped:
                db.execute("UPDATE truck_deliveries SET upload_state='pending' WHERE id=%s",
                           (d["id"],))
            log("truck %s (%s): %d photo(s) -> %s"
                % (d["truck_number"], d["supplier"], sent, url))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.parse_args()
    # One run at a time: cron fires every minute and an upload can outlast that.
    # Imported here, not at the top, so the module still imports on Windows for
    # the test suite - it only ever *runs* on the VM.
    import fcntl

    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0           # a previous run is still going; nothing to say
    return run()


if __name__ == "__main__":
    sys.exit(main())
