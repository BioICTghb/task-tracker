/*
 * Sync engine — drains the IndexedDB outbox to the server.
 * Exposed as TT.sync. Idempotent: each item is removed only after a 2xx.
 * TT.sync.run() returns true if the outbox is empty afterwards.
 *
 * Also loaded by the service worker (Background Sync), so nothing here may assume
 * there is a page: `self`, not `window`, and no document without checking.
 */
(function () {
  // The sync in flight, if any. A second caller joins it instead of being told
  // "failed" — a photo taken while the 30s background poll happened to be
  // running used to report "Saved offline" on a perfectly good connection.
  let inflight = null;

  const LOCK = "tt-sync";

  // Why the server refused a queued item, keyed by outbox key, so the page can
  // explain itself instead of blaming the network.
  const lastErrors = new Map();

  function setStatus(state) {
    const el = self.document && document.getElementById("net-status");
    if (!el) return;
    el.classList.remove("net-online", "net-offline", "net-syncing");
    if (state === "syncing") { el.classList.add("net-syncing"); el.textContent = "SYNCING"; }
    else if (state === "offline") { el.classList.add("net-offline"); el.textContent = "OFFLINE"; }
    else { el.classList.add("net-online"); el.textContent = "ONLINE"; }
  }

  // Create any offline 'extra' jobs on the server, then re-point their queued
  // photos from the temporary local id to the real server id.
  async function createLocalJobs() {
    const jobs = (await TT.db.getLocalJobs()).filter((j) => !j.synced);
    let ok = true;
    for (const j of jobs) {
      try {
        const res = await fetch("/api/tasks/extra", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: j.title, timestamp: j.created_at, client_key: j.localId, kind: j.kind }),
        });
        if (res.ok) {
          const data = await res.json();
          await TT.db.remapOutboxTask(j.localId, data.id);
          // Keep the local record (marked synced + real id) so any further
          // photos taken on the extra page still route to the right server job.
          j.synced = true;
          j.serverId = data.id;
          await TT.db.addLocalJob(j);
        } else { ok = false; }
      } catch (e) { ok = false; break; }
    }
    return ok;
  }

  function postJson(url, item, fields) {
    const body = {};
    for (const f of fields) body[f] = item[f];
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function postPhoto(url, fields, photo, name) {
    const fd = new FormData();
    for (const [k, v] of Object.entries(fields)) fd.append(k, v);
    fd.append("photo", photo, name);
    return fetch(url, { method: "POST", body: fd });
  }

  const jpeg = (buffer) => new Blob([buffer], { type: "image/jpeg" });
  const TRUCK_STEP = ["client_key", "timestamp"];

  // How each kind of queued item is sent. `never` lists the answers that no retry can
  // change (job deleted, malformed, too large): those items are dropped, or they would
  // make every later photo look like a failure. Anything else stays queued - a truck's
  // 409 means the step before it hasn't landed yet, a job's 409 that it is on hold.
  const KINDS = {
    shift: { never: [400, 403],
      send: (i) => postJson("/api/shift", i, ["action", "timestamp", "client_key"]) },
    truck: { never: [400, 403],
      send: (i) => postJson("/api/trucks", i, ["client_key", "truck_number", "supplier",
        "timestamp", "papers_expected", "photos_expected", "status"]) },
    truckstart: { never: [400, 403], send: (i) => postJson("/api/trucks/start", i, TRUCK_STEP) },
    truckstop: { never: [400, 403], send: (i) => postJson("/api/trucks/finish", i, TRUCK_STEP) },
    truckphoto: { never: [400, 413],
      send: (i) => postPhoto("/api/trucks/photo", {
        client_key: i.client_key, slot: i.slot, timestamp: i.timestamp,
        ...(i.photo_key ? { photo_key: i.photo_key } : { idx: i.idx }),
      }, jpeg(i.buffer), `${i.client_key}_${i.slot}.jpg`) },
    photo: { never: [400, 404, 413],
      send: (i) => postPhoto(`/api/tasks/${i.task_id}/photo`,
        { photo_type: i.photo_type, timestamp: i.timestamp },
        i.buffer ? jpeg(i.buffer) : i.blob,        // items queued by old versions hold a blob
        `${i.task_id}_${i.photo_type}.jpg`) },
  };

  async function drain() {
    setStatus("syncing");
    let allOk = await createLocalJobs();

    // Keep draining until nothing new is left: a photo queued *while* this sync
    // was running must not be left sitting until the next 30s poll.
    const attempted = new Set();
    for (let pass = 0; pass < 5; pass++) {
      const items = (await TT.db.getOutbox()).filter((i) => !attempted.has(i.key));
      if (!items.length) break;

      // In queue order: a shift's start before its end, a truck before its photos.
      for (const item of items) {
        attempted.add(item.key);
        const kind = KINDS[item.kind || "photo"];
        // A photo of an extra job the server doesn't have yet (still a local string
        // id) waits until that job syncs.
        if (!kind || (!item.kind && typeof item.task_id !== "number")) { allOk = false; continue; }
        try {
          const res = await kind.send(item);
          const permanent = kind.never.includes(res.status);
          if (res.ok) lastErrors.delete(item.key);
          else { lastErrors.set(item.key, { status: res.status, permanent }); allOk = false; }
          if (res.ok || permanent) await TT.db.removeOutbox(item.key);
        } catch (e) {
          lastErrors.set(item.key, { status: 0, permanent: false });
          return false;                              // network dropped mid-sync
        }
      }
    }
    return allOk;
  }

  // Tells the service worker a page is already sending, so it doesn't send the same
  // items too. A page never waits for this lock: a frozen tab must not block a sync,
  // and the server takes a doubled item as one.
  function marked(fn) {
    return navigator.locks ? navigator.locks.request(LOCK, { ifAvailable: true }, fn) : fn();
  }

  async function run() {
    if (!navigator.onLine) { setStatus("offline"); return false; }
    if (inflight) return inflight;      // join it; don't report a false failure

    inflight = (async () => {
      try {
        return await marked(async () => (await drain()) && (await TT.db.outboxCount()) === 0);
      } finally {
        setStatus(navigator.onLine ? "online" : "offline");
        inflight = null;
      }
    })();
    return inflight;
  }

  // How did *this* queued photo fare? -> "synced" | "offline" | "refused" | "dropped"
  async function statusOf(key) {
    if (key === undefined || key === null) return "synced";
    if (!(await TT.db.hasOutbox(key))) {
      const err = lastErrors.get(key);
      return err && err.permanent ? "dropped" : "synced";
    }
    return navigator.onLine ? "refused" : "offline";
  }

  self.TT = self.TT || {};
  self.TT.sync = { run, setStatus, statusOf, lastErrors };
})();
