"""Copy last night's backup from ~/backups to the file share.

Run by deploy/backup.sh, right after the local copy. The folder comes from
BACKUP_SMB_DIR in ~/.roster.env (share first: "Home/someone/Backup"), with the login
that is already there. It must be a folder only administrators can open: the database
holds wages and password hashes.

Keeps the newest KEEP databases. Photos are one growing copy; none is ever deleted.
"""
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime

KEEP = 3
BACKUPS = os.path.expanduser(os.environ.get("BACKUP_DIR", "~/backups"))
DB_NAME = re.compile(r"^dev-\d{4}-\d{2}-\d{2}\.db$")


def write_status(ok, summary):
    """What the dashboard reads (backup_warning in app.py)."""
    path = os.path.join(BACKUPS, "status.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"ok": ok, "at": datetime.now().isoformat(timespec="seconds"),
                   "summary": summary}, f)
    os.replace(path + ".tmp", path)


def too_many(names):
    """The databases to delete: everything but the newest KEEP. Dates sort by name."""
    return sorted(n for n in names if DB_NAME.match(n))[:-KEEP]


def sha256(f):
    h = hashlib.sha256()
    for block in iter(lambda: f.read(1 << 20), b""):
        h.update(block)
    return h.hexdigest()


def put(smb, src, dest):
    """Under a temporary name first, so a dropped connection leaves no half file."""
    with open(src, "rb") as i, smb.open_file(dest + ".tmp", mode="wb") as o:
        shutil.copyfileobj(i, o, 1 << 20)
    smb.replace(dest + ".tmp", dest)


def copy_photos(smb, src, dest):
    """Copy what the share lacks, or has in another size. Returns the number copied."""
    smb.makedirs(dest, exist_ok=True)
    there = {e.name: e for e in smb.scandir(dest)}
    copied = 0
    for e in os.scandir(src):
        target = dest + "\\" + e.name
        if e.is_dir():
            copied += copy_photos(smb, e.path, target)
        elif e.name not in there or there[e.name].stat().st_size != e.stat().st_size:
            put(smb, e.path, target)
            copied += 1
    return copied


def run(smb, dest):
    if not smb.path.isdir(dest):        # a typo must not create a folder somewhere else
        raise RuntimeError("the backup folder does not exist: " + dest)
    newest = sorted(n for n in os.listdir(BACKUPS) if DB_NAME.match(n))[-1]
    local = os.path.join(BACKUPS, newest)
    put(smb, local, dest + "\\" + newest)
    with open(local, "rb") as a, smb.open_file(dest + "\\" + newest, mode="rb") as b:
        if sha256(a) != sha256(b):
            raise RuntimeError(newest + " reads back differently from the share")
    copied = copy_photos(smb, os.path.join(BACKUPS, "uploads"), dest + "\\uploads")
    for name in too_many(smb.listdir(dest)):    # only once the new one is safe
        smb.remove(dest + "\\" + name)
    return "%s and %d new photos copied to the file share" % (newest, copied)


def main():
    import smbclient
    import roster_import
    cfg = roster_import.load_config()
    folder = cfg.get("BACKUP_SMB_DIR", "").strip("/\\")
    if not folder:
        raise RuntimeError("BACKUP_SMB_DIR is not set in ~/.roster.env")
    user, domain = cfg["ROSTER_SMB_USER"], cfg.get("ROSTER_SMB_DOMAIN", "")
    smbclient.register_session(cfg["ROSTER_SMB_HOST"],
                               username=(domain + "\\" + user) if domain else user,
                               password=cfg["ROSTER_SMB_PASSWORD"])
    return run(smbclient, "\\\\%s\\%s" % (cfg["ROSTER_SMB_HOST"], folder.replace("/", "\\")))


if __name__ == "__main__":
    if sys.argv[1:] == ["--local-failed"]:
        write_status(False, "The nightly backup on the server failed.")
        sys.exit(0)
    try:
        summary = main()
    except Exception as e:
        write_status(False, "The nightly backup could not be copied to the file share.")
        print("%s  FAILED: %s: %s" % (datetime.now().isoformat(" ", "seconds"),
                                      type(e).__name__, e))
        sys.exit(1)
    write_status(True, summary)
    print("%s  ok: %s" % (datetime.now().isoformat(" ", "seconds"), summary))
