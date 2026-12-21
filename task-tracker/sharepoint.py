"""Microsoft Graph client for the truck photo uploads.

Credentials live in ~/.sharepoint.env (0600, outside the repo), the same shape as
~/.roster.env:

    SP_TENANT_ID=...
    SP_CLIENT_ID=...
    SP_CLIENT_SECRET=...
    SP_SITE_ID=hostname,siteguid,webguid
    SP_SITE_URL=https://.../sites/transports

The app registration holds Graph's *Sites.Selected* and was granted the `write`
role on that one site, so it can create folders and upload files in this library
and nowhere else in the tenant. Deliberately no Sites.ReadWrite.All: adding it
would switch the restriction off.

Only the standard library is used (urllib), so the VM needs no extra package.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

GRAPH = "https://graph.microsoft.com/v1.0"
CONFIG = os.environ.get("SP_ENV", os.path.expanduser("~/.sharepoint.env"))

# Files above this go through an upload session rather than a single PUT. Graph's
# simple-upload ceiling is 250 MB, but phone photos are ~200 KB after photo.js
# shrinks them, so the chunked path would be dead code we never exercise.
MAX_SIMPLE_UPLOAD = 60 * 1024 * 1024


class SharePointError(RuntimeError):
    """Anything that stopped an upload. Carries a message fit for a manager."""


def load_config(path=None):
    """Read the env file. Returns {} when it isn't there, so a site without the
    SharePoint half configured degrades to 'queued, never pushed' rather than
    crashing every page that touches trucks."""
    path = path or CONFIG
    cfg = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return {}
    for key in ("SP_TENANT_ID", "SP_CLIENT_ID", "SP_CLIENT_SECRET", "SP_SITE_ID"):
        if not cfg.get(key):
            return {}
    return cfg


def configured(path=None):
    return bool(load_config(path))


class Client:
    """Thin Graph wrapper, one token cached for its lifetime."""

    def __init__(self, cfg=None):
        self.cfg = cfg or load_config()
        if not self.cfg:
            raise SharePointError(
                "SharePoint is not configured on this server (~/.sharepoint.env missing "
                "or incomplete)."
            )
        self._token = None
        self._token_until = 0.0

    # ------------------------------------------------------------------ auth
    def token(self):
        # Refresh a minute early rather than discovering expiry mid-upload.
        if self._token and time.time() < self._token_until - 60:
            return self._token
        form = urllib.parse.urlencode({
            "client_id": self.cfg["SP_CLIENT_ID"],
            "client_secret": self.cfg["SP_CLIENT_SECRET"],
            "scope": "https://graph.microsoft.com/.default",
            "grant_type": "client_credentials",
        }).encode()
        url = ("https://login.microsoftonline.com/%s/oauth2/v2.0/token"
               % self.cfg["SP_TENANT_ID"])
        req = urllib.request.Request(
            url, data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            # The overwhelmingly likely cause, and the one that fails silently
            # 24 months after setup, so say it in words a manager can act on.
            raise SharePointError(
                "Could not sign in to SharePoint (%s). The client secret has most "
                "likely expired - create a new one in Entra and update "
                "~/.sharepoint.env. Details: %s" % (e.code, body))
        except Exception as e:
            raise SharePointError("Could not reach Microsoft to sign in: %s" % e)
        self._token = data["access_token"]
        self._token_until = time.time() + float(data.get("expires_in", 3600))
        return self._token

    # ------------------------------------------------------------------ http
    def _call(self, method, url, body=None, ctype="application/json"):
        data = body
        if body is not None and not isinstance(body, (bytes, bytearray)):
            data = json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self.token())
        if data is not None:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                payload = r.read()
                return r.status, (json.loads(payload) if payload else {})
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(body)["error"]["message"]
            except Exception:
                msg = body[:300]
            raise SharePointError("SharePoint refused the request (%s): %s"
                                  % (e.code, msg))
        except Exception as e:
            raise SharePointError("SharePoint could not be reached: %s" % e)

    def _root(self):
        return "%s/sites/%s/drive" % (GRAPH, self.cfg["SP_SITE_ID"])

    # ---------------------------------------------------------------- folders
    def list_root(self):
        """Top-level folder names in the library. Used by the config check."""
        _, data = self._call("GET", self._root() + "/root/children")
        return [c["name"] for c in data.get("value", []) if "folder" in c]

    def ensure_folder(self, parent, name):
        """Return the folder `parent/name`, creating it when it isn't there.

        conflictBehavior=fail means an existing folder comes back as a refusal
        rather than being replaced - replacing one would throw away every photo a
        previous delivery for that truck number had already put in it.
        """
        quoted = urllib.parse.quote(parent)
        try:
            _, item = self._call(
                "POST", "%s/root:/%s:/children" % (self._root(), quoted),
                {"name": name, "folder": {},
                 "@microsoft.graph.conflictBehavior": "fail"})
            return item
        except SharePointError as e:
            if "nameAlreadyExists" not in str(e) and "already exist" not in str(e).lower():
                raise
        path = urllib.parse.quote("%s/%s" % (parent, name))
        _, item = self._call("GET", "%s/root:/%s" % (self._root(), path))
        return item

    # ----------------------------------------------------------------- upload
    def upload(self, folder_path, filename, data):
        """PUT one small file at `folder_path/filename`, replacing a same-named one."""
        if len(data) > MAX_SIMPLE_UPLOAD:
            raise SharePointError("%s is too large to upload in one request" % filename)
        path = urllib.parse.quote("%s/%s" % (folder_path, filename))
        url = ("%s/root:/%s:/content?@microsoft.graph.conflictBehavior=replace"
               % (self._root(), path))
        _, item = self._call("PUT", url, bytes(data), "image/jpeg")
        return item
