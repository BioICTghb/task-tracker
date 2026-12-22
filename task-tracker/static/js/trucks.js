/*
 * Trucks as this phone knows them: the last list from the server with whatever
 * is still in the outbox laid over it, so a truck started or stopped with no
 * signal shows up straight away. Exposed as window.TT.trucks.
 *
 * status: waiting (for approval) -> approved -> started (unloading) -> completed,
 * or waiting -> rejected (not OK). onSite() is false for the last two.
 * startMs is the start of the phase it is in: arrival while waiting or approved,
 * unloading after that. Times are on this phone's clock.
 */
(function () {
  const LS = "tt-trucks";

  const onSite = (t) => t.status !== "completed" && t.status !== "rejected";

  function cached() {
    try { return JSON.parse(localStorage.getItem(LS) || "[]"); } catch (e) { return []; }
  }
  function store(rows) {
    try { localStorage.setItem(LS, JSON.stringify(rows)); } catch (e) { /* online-only */ }
  }
  // Remember a local change at once: between the outbox item syncing and the next
  // refresh there would otherwise be a moment where the truck is nowhere.
  let version = 0;           // bumped on every local change, see refresh()
  function remember(key, changes) {
    version += 1;
    const rows = cached();
    const row = rows.find((t) => t.client_key === key);
    if (row) Object.assign(row, changes);
    else rows.push(Object.assign({ client_key: key, photos: 0 }, changes));
    store(rows);
  }

  async function list() {
    const rows = cached();
    const byKey = {};
    rows.forEach((t) => { byKey[t.client_key] = t; });
    for (const i of await TT.db.getOutbox()) {
      let t = byKey[i.client_key];
      if (i.kind === "truck" && i.status && !t) {
        t = byKey[i.client_key] = {
          client_key: i.client_key, truck_number: i.truck_number, supplier: i.supplier,
          status: i.status, startMs: Date.parse(i.timestamp), photos: 0, papers: [],
        };
        rows.push(t);
      }
      if (!t || !["truck", "truckstart", "truckstop", "truckphoto"].includes(i.kind)) continue;
      t.pending = true;
      if (i.kind === "truckstart" && t.status === "approved") {
        t.status = "started";
        t.startMs = Date.parse(i.timestamp);
      }
      if (i.kind === "truckstop" && t.status === "started") {
        t.status = "completed";
        t.endMs = Date.parse(i.timestamp);
      }
      if (i.kind === "truckphoto" && i.slot === "truck") t.photos += 1;
    }
    // What an operator can act on first, longest on top; then recently stopped.
    const order = { approved: 0, started: 1, waiting: 2, completed: 3, rejected: 3 };
    return rows.sort((a, b) => order[a.status] - order[b.status]
      || (!onSite(a) ? (b.endMs || 0) - (a.endMs || 0) : a.startMs - b.startMs));
  }

  async function queuedKeys() {
    return (await TT.db.getOutbox())
      .filter((i) => ["truck", "truckstart", "truckstop"].includes(i.kind)).map((i) => i.key);
  }

  // Fetch the live list. Throws when offline; the caller keeps what it has.
  // An answer that overlapped a start or stop may predate it, and storing it
  // would make a new truck vanish or a stopped one run again: ask once more.
  async function refresh() {
    let rows;
    for (let attempt = 0; attempt < 3; attempt++) {
      const before = version;
      const queued = await queuedKeys();
      const res = await fetch("/api/trucks");
      if (!res.ok) throw new Error("server said " + res.status);
      rows = await res.json();
      const still = await queuedKeys();
      if (version === before && queued.every((k) => still.includes(k))) break;
    }
    store(rows.map((r) => {
      const [y, mo, d, h, mi] = r.started_at.split(/[- T:]/).map(Number);
      // A running truck counts from the server's elapsed time, so a phone with
      // the wrong clock still shows the right duration.
      const running = onSite(r);
      const startMs = running
        ? Date.now() - (r.seconds || 0) * 1000
        : new Date(y, mo - 1, d, h, mi).getTime();
      return {
        client_key: r.client_key, truck_number: r.truck_number, supplier: r.supplier,
        status: r.status, started_by: r.started_by, photos: r.photos, startMs,
        approved_by: r.approved_by, papers: r.papers || [],
        endMs: running ? null : startMs + (r.seconds || 0) * 1000,
      };
    }));
  }

  function duration(t) {
    const m = Math.max(0, Math.floor(((t.endMs || Date.now()) - t.startMs) / 60000));
    return m < 60 ? `${m} min` : `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
  }
  function clock(ms) {
    const d = new Date(ms);
    const hm = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
    return d.toDateString() === new Date().toDateString()
      ? hm : `${d.getDate()}/${d.getMonth() + 1} ${hm}`;
  }

  window.TT = window.TT || {};
  window.TT.trucks = { list, refresh, remember, duration, clock, onSite };
})();
