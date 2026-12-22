/*
 * IndexedDB wrapper. Stores:
 *   tasks     — cached task list (keyPath: id)
 *   outbox    — everything waiting to be sent, in order (auto key). Job photos are
 *               {task_id, photo_type, timestamp, buffer}; the rest carry a `kind`
 *               (shift, truck, truckstart, truckstop, truckphoto), see sync.js
 *   localjobs — extra jobs created offline before they have a server id
 *               (keyPath: localId) {localId, title, status, created_at, synced}
 *
 * Exposed as TT.db. Also loaded by the service worker, hence `self`, not `window`.
 */
(function () {
  const DB_NAME = "task-tracker";
  const DB_VERSION = 2;

  function open() {
    return new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = (e) => {
        const db = e.target.result;
        if (!db.objectStoreNames.contains("tasks")) {
          db.createObjectStore("tasks", { keyPath: "id" });
        }
        if (!db.objectStoreNames.contains("outbox")) {
          db.createObjectStore("outbox", { keyPath: "key", autoIncrement: true });
        }
        if (!db.objectStoreNames.contains("localjobs")) {
          db.createObjectStore("localjobs", { keyPath: "localId" });
        }
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }

  // Set once the phone's IndexedDB has failed (full storage, cleared/corrupt site
  // data, private mode). Pages check it so a broken store degrades to online-only
  // instead of silently killing the task list and the Extra-job button.
  let broken = false;

  function tx(store, mode, fn) {
    return open().then(
      (db) =>
        new Promise((resolve, reject) => {
          const t = db.transaction(store, mode);
          const s = t.objectStore(store);
          let result;
          const req = fn(s);
          // If fn returned an IDBRequest, capture its result (which is
          // `undefined` for a missing key — important so callers can tell
          // "not found" from a real record).
          if (req && typeof req === "object" && "onsuccess" in req) {
            req.onsuccess = () => { result = req.result; };
          }
          t.oncomplete = () => resolve(result);
          t.onerror = () => { broken = true; reject(t.error); };
          t.onabort = () => { broken = true; reject(t.error); };
        })
    ).catch((e) => { broken = true; throw e; });
  }

  // Read helpers used on page load: a dead store must not take the page with it,
  // so these answer with an empty result and raise the flag instead of throwing.
  function txRead(store, fn, fallback) {
    return tx(store, "readonly", fn).catch(() => fallback);
  }

  const api = {
    // ---- tasks cache ----
    async saveTasks(tasks) {
      return tx("tasks", "readwrite", (s) => {
        s.clear();
        tasks.forEach((t) => s.put(t));
      });
    },
    async getTasks() {
      return txRead("tasks", (s) => s.getAll(), []);
    },
    async getTask(id) {
      return txRead("tasks", (s) => s.get(Number(id)), undefined);
    },
    async setTaskStatus(id, status) {
      const t = await api.getTask(id);
      if (!t) return;
      t.status = status;
      return tx("tasks", "readwrite", (s) => s.put(t));
    },

    // ---- outbox ----
    async queuePhoto(item) {
      return tx("outbox", "readwrite", (s) => s.add(item));
    },
    async getOutbox() {
      return txRead("outbox", (s) => s.getAll(), []);
    },
    async removeOutbox(key) {
      return tx("outbox", "readwrite", (s) => s.delete(key));
    },
    // Queue a shift clock-in/out. Shares the photo outbox so it inherits the same
    // retry, ordering and "did mine go through?" handling; sync.js tells the two
    // apart by `kind`.
    async queuePunch(action, clientKey) {
      return tx("outbox", "readwrite", (s) => s.add({
        kind: "shift",
        action: action,
        client_key: clientKey,
        timestamp: new Date().toISOString(),
      }));
    },
    // Queue an incoming-truck delivery, and its photos. Both ride the photo
    // outbox so they inherit its ordering and retries: the delivery is queued
    // first, so by the time a photo is sent the server already knows the
    // client_key it belongs to. The phone never learns the delivery's id — it
    // may well be offline when the form is filled in — so the photos carry the
    // key instead and the server resolves it.
    async queueTruck(item) {
      return tx("outbox", "readwrite", (s) => s.add({
        kind: "truck",
        client_key: item.client_key,
        truck_number: item.truck_number,
        supplier: item.supplier,
        papers_expected: item.papers_expected,
        photos_expected: item.photos_expected,
        status: item.status,
        timestamp: item.timestamp || new Date().toISOString(),
      }));
    },
    // Start unloading ("truckstart") or stop ("truckstop"). Queued in order, so a
    // stop can never arrive before its start.
    async queueTruckStep(kind, clientKey, timestamp) {
      return tx("outbox", "readwrite", (s) => s.add({
        kind: kind, client_key: clientKey, timestamp: timestamp,
      }));
    },
    async queueTruckPhoto(item) {
      return tx("outbox", "readwrite", (s) => s.add({
        kind: "truckphoto",
        client_key: item.client_key,
        slot: item.slot,
        idx: item.idx,
        photo_key: item.photo_key,
        buffer: item.buffer,
        timestamp: new Date().toISOString(),
      }));
    },
    // Is this specific photo still waiting to upload? Lets a page report the fate
    // of the photo just taken instead of the state of the whole outbox.
    async hasOutbox(key) {
      return (await tx("outbox", "readonly", (s) => s.get(key))) !== undefined;
    },
    async outboxCount() {
      const all = await api.getOutbox();
      return all.length;
    },
    // Re-point queued photos from a local job id to its real server id (after sync)
    async remapOutboxTask(oldId, newId) {
      const all = await api.getOutbox();
      return tx("outbox", "readwrite", (s) => {
        all.forEach((item) => {
          if (item.task_id === oldId) { item.task_id = newId; s.put(item); }
        });
      });
    },

    // ---- localjobs (extra jobs created offline) ----
    async addLocalJob(job) {
      return tx("localjobs", "readwrite", (s) => s.put(job));
    },
    async getLocalJobs() {
      return txRead("localjobs", (s) => s.getAll(), []);
    },
    async getLocalJob(localId) {
      return tx("localjobs", "readonly", (s) => s.get(localId));
    },
    async setLocalJobStatus(localId, status) {
      const j = await api.getLocalJob(localId);
      if (!j) return;
      j.status = status;
      return tx("localjobs", "readwrite", (s) => s.put(j));
    },
    async removeLocalJob(localId) {
      return tx("localjobs", "readwrite", (s) => s.delete(localId));
    },
  };

  // True once the phone's offline store has failed; pages warn and carry on online.
  api.storageBroken = () => broken;

  self.TT = self.TT || {};
  self.TT.db = api;
})();
