/*
 * Turning truck notifications on for this phone. Shows the card in
 * _notify_card.html only when it is useful: the account gets notifications and
 * this phone isn't set up yet. Exposed as window.TT.notify.
 */
(function () {
  const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const installed = navigator.standalone === true
    || matchMedia("(display-mode: standalone)").matches;
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

  function keyBytes(b64) {
    const s = atob(b64.replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(s, (c) => c.charCodeAt(0));
  }
  async function config() {
    const res = await fetch("/api/push/config");
    if (!res.ok) throw new Error("server said " + res.status);
    return res.json();
  }
  async function register(key) {
    const reg = await navigator.serviceWorker.ready;
    const options = { userVisibleOnly: true, applicationServerKey: keyBytes(key) };
    let sub;
    try {
      sub = await reg.pushManager.subscribe(options);
    } catch (e) {
      // Subscribed with an older server key: drop that one and start again.
      const old = await reg.pushManager.getSubscription();
      if (!old) throw e;
      await old.unsubscribe();
      sub = await reg.pushManager.subscribe(options);
    }
    const res = await fetch("/api/push/subscribe", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub),
    });
    if (!res.ok) throw new Error("server said " + res.status);
  }
  // iPhones only show the question as a direct result of the tap, so ask first
  // and do everything else after.
  async function enable() {
    const answer = await Notification.requestPermission();
    if (answer !== "granted") return answer;
    await register((await config()).key);
    return "granted";
  }

  async function init() {
    const card = document.getElementById("notify-card");
    if (!card) return;
    const text = document.getElementById("notify-text");
    const btn = document.getElementById("notify-on");
    let cfg;
    try { cfg = await config(); } catch (e) { return; }        // offline: next visit
    if (!cfg.key || !cfg.wanted) return;

    if (supported && Notification.permission === "granted") {
      // Quietly refresh: phones change address now and then, and a shared phone
      // must follow whoever is logged in.
      register(cfg.key).catch(() => {});
      return;
    }
    if (isIOS && !installed) {
      text.textContent = "To get truck notifications, put this app on your home screen first.";
      btn.textContent = "Show me how";
      btn.onclick = () => { location.href = "/install"; };
    } else if (!supported) {
      return;
    } else if (Notification.permission === "denied") {
      text.textContent = "Truck notifications are blocked on this phone. Allow them for this app in the phone's settings.";
      btn.classList.add("d-none");
    } else {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const answer = await enable();
          if (answer === "granted") {
            card.className = "alert alert-success";
            text.textContent = "Truck notifications are on.";
            btn.classList.add("d-none");
          } else {
            text.textContent = "Not turned on: the phone didn't give permission.";
          }
        } catch (e) {
          text.textContent = "That didn't work. Check your connection and try again.";
        }
        btn.disabled = false;
      };
    }
    card.classList.remove("d-none");
  }

  window.TT = window.TT || {};
  window.TT.notify = { enable, supported, isIOS, installed };
  init();
})();
