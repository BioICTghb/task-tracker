"""Lock-screen notifications for the truck workflow (Web Push).

A truck arrives   -> everyone whose "arrived" setting is on.
It is approved    -> the operator who registered it, plus operators working now.
It is not OK      -> the same operators, once.
10 minutes later  -> one reminder, only for people on 'sound', and only while the
                     truck is still waiting (or still not being unloaded).

What to send is worked out from the state of the trucks plus the log of what was
already sent (truck_notices), so running this twice, or late, is harmless. The web
app starts it right after an arrival or approval; cron runs it every minute for the
reminders and for anything that failed. Never done inside the request: an operator
must not wait on Apple or Google.

    * * * * * cd ~/task-tracker/task-tracker && .venv/bin/python truck_notify.py >> ~/truck_notify.log 2>&1

The key pair is what the phones trust. It lives outside the repo, and replacing it
silently disconnects every phone: --init-key therefore never overwrites one.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

LOCK = os.path.expanduser("~/.truck_notify.lock")
REMIND_AFTER = timedelta(minutes=10)
# A truck nobody handled for this long is not news any more. Also stops a server
# that was down all night from waking people about yesterday.
MAX_AGE = timedelta(hours=12)
MODES = ("off", "silent", "sound")
# The push services browsers use. A phone hands us the address to post to, so
# without this list a logged-in user could point the server at anything.
PUSH_HOSTS = ("fcm.googleapis.com", "web.push.apple.com", "push.services.mozilla.com",
              "notify.windows.com")
# When each shift is on the floor, as (from, to) hours, an hour wide on both sides
# for handover. Past 24 = into the next day.
SHIFT_HOURS = {"Early": (5, 15), "Day": (6, 18), "Late": (13, 23), "Night": (17, 31),
               "Drive": (5, 20)}
LONG_EARLY = (5, 19)          # the 11,6 h day shift carries the Early colour


def log(msg):
    print("%s  %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------- keys
def key_file():
    return os.environ.get("WEBPUSH_KEY") or os.path.expanduser("~/.webpush_key.pem")


def configured():
    return os.path.exists(key_file())


def public_key():
    """The half the browser needs to subscribe: base64url, uncompressed point."""
    from cryptography.hazmat.primitives import serialization as ser
    with open(key_file(), "rb") as fh:
        key = ser.load_pem_private_key(fh.read(), None)
    raw = key.public_key().public_bytes(ser.Encoding.X962, ser.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def init_key():
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ec
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
    # O_EXCL: refuses to replace an existing key.
    fd = os.open(key_file(), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)


def valid_endpoint(url):
    p = urlparse(url or "")
    host = p.hostname or ""
    return p.scheme == "https" and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)


# ---------------------------------------------------------------- sending
def wants(user):
    """(arrived, ready) for a users row. Unset means the default for the role:
    operators hear about trucks they can unload, nobody else hears anything."""
    arrived = user["notify_arrived"] or "off"
    ready = user["notify_ready"] or ("sound" if user["role"] == "technician" else "off")
    return arrived, ready


def push(sub, payload):
    from pywebpush import webpush
    webpush({"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=json.dumps(payload), vapid_private_key=key_file(),
            vapid_claims={"sub": os.environ.get("WEBPUSH_CONTACT", "https://biopower-tasks.org")},
            ttl=4 * 3600, timeout=10,
            headers={"Urgency": "normal" if payload.get("silent") else "high"})


def send_to_user(db, user_id, payload):
    """Send to every phone of one user. Returns (sent, failed). A phone that has
    withdrawn its permission is forgotten, not counted as a failure."""
    sent = failed = 0
    for sub in db.query("SELECT * FROM push_subs WHERE user_id=%s", (user_id,)):
        try:
            push(sub, payload)
            sent += 1
        except Exception as e:
            if getattr(e, "status_code", None) in (404, 410):
                db.execute("DELETE FROM push_subs WHERE id=%s", (sub["id"],))
                log("user %s: phone no longer subscribed, removed" % user_id)
            else:
                failed += 1
                log("user %s: not delivered: %s" % (user_id, str(e)[:200]))
    return sent, failed


def parse(value):
    return datetime.strptime(str(value)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")


def on_duty(db, now):
    """User ids working right now: clocked in, or rostered for this hour."""
    from app import schedule_shift_label
    # Older open shifts are forgotten clock-outs, not people on the floor.
    since = (now - timedelta(hours=16)).strftime("%Y-%m-%d %H:%M:%S")
    ids = {r["user_id"] for r in db.query(
        "SELECT user_id FROM shifts WHERE ended_at IS NULL AND started_at >= %s", (since,))}
    colors = {r["hex"]: r["label"] for r in db.query("SELECT hex, label FROM shift_colors")}
    for back in (0, 1):                       # yesterday's night shift is still on
        day = now.date() - timedelta(days=back)
        hour = now.hour + now.minute / 60 + 24 * back
        for c in db.query(
                "SELECT s.user_id, c.shift, c.color FROM schedule_cells c "
                "JOIN schedule_columns s ON s.position=c.col_index "
                "WHERE c.work_date=%s AND s.retired=0 AND s.user_id IS NOT NULL",
                (day.isoformat(),)):
            label = schedule_shift_label(c["color"], colors)
            start, end = SHIFT_HOURS.get(label, (0, 24)) if label else (0, 0)
            try:
                if label == "Early" and float(c["shift"].replace(",", ".")) > 9:
                    start, end = LONG_EARLY
            except ValueError:
                pass
            if start <= hour < end:
                ids.add(c["user_id"])
    return ids


def run(now=None):
    import app as application
    import db

    with application.app.app_context():
        now = now or application.now_local().replace(tzinfo=None)
        trucks = db.query("SELECT * FROM truck_deliveries WHERE status IN ('waiting','approved','rejected') "
                          "ORDER BY created_at")
        if not trucks or not configured():
            return 0
        users = db.query("SELECT DISTINCT u.id, u.display_name, u.role, u.notify_arrived, "
                         "u.notify_ready FROM users u JOIN push_subs p ON p.user_id=u.id "
                         "WHERE u.active=1")
        duty = on_duty(db, now)

        for d in trucks:
            waiting = d["status"] == "waiting"
            kind, since = {"waiting": ("arrived", "created_at"), "approved": ("ready", "approved_at"),
                           "rejected": ("rejected", "finished_at")}[d["status"]]
            if now - parse(d[since]) > MAX_AGE:
                continue
            log_rows = {(n["user_id"], n["kind"]): n["sent_at"] for n in db.query(
                "SELECT user_id, kind, sent_at FROM truck_notices WHERE delivery_id=%s", (d["id"],))}
            for u in users:
                mode = wants(u)[0 if waiting else 1]
                if mode == "off":
                    continue
                if not waiting and u["id"] not in duty and u["display_name"] != d["created_by"]:
                    continue
                first = log_rows.get((u["id"], kind))
                reminder = bool(first)
                if reminder and (kind == "rejected" or mode != "sound" or (u["id"], kind + "_again") in log_rows
                                 or now - parse(first) < REMIND_AFTER):
                    continue
                sent, _ = send_to_user(db, u["id"], message(d, u, waiting, reminder, mode))
                if sent:
                    db.execute("INSERT INTO truck_notices (delivery_id, user_id, kind, sent_at) "
                               "VALUES (%s,%s,%s,%s)",
                               (d["id"], u["id"], kind + ("_again" if reminder else ""),
                                now.strftime("%Y-%m-%d %H:%M:%S")))
                    log("truck %s: %s%s -> %s" % (d["truck_number"], kind,
                                                  " (reminder)" if reminder else "",
                                                  u["display_name"]))
    return 0


def message(d, user, waiting, reminder, mode):
    number, at = d["truck_number"], str(d["created_at"])[11:16]
    if waiting:
        title = ("Truck %s is still waiting for approval" if reminder
                 else "Truck %s has arrived") % number
        body = " · ".join(x for x in (d["supplier"], d["created_by"], at) if x)
    elif d["status"] == "rejected":
        title = "Truck %s is NOT approved" % number
        body = "Do not unload · " + d["supplier"]
    else:
        title = ("Truck %s is approved but not started yet" if reminder
                 else "Truck %s is approved") % number
        body = "Ready to unload · " + d["supplier"]
    # ?n= makes the address new each time, so a page already open really reloads.
    url = ("/tech/truck/stop#" + d["client_key"] if user["role"] == "technician"
           else "/trucks?n=%d#t%d" % (d["id"], d["id"]))
    return {"title": title, "body": body, "url": url, "tag": "truck-%d" % d["id"],
            "silent": mode == "silent"}


def kick():
    """Send now instead of at the next minute. Fire and forget; cron is the backup."""
    if os.name != "posix" or not configured():
        return
    try:
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "--wait"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description="Truck notifications")
    ap.add_argument("--init-key", action="store_true", help="create the key pair, once")
    ap.add_argument("--wait", action="store_true", help="wait for a running send to finish")
    args = ap.parse_args()
    if args.init_key:
        init_key()
        print("created", key_file())
        return 0
    import fcntl          # VM only; the module must still import on Windows for tests
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if args.wait else fcntl.LOCK_NB))
    except OSError:
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main())
