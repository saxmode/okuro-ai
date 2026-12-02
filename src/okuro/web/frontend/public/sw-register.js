// Service worker + auto-reload-on-deploy.
//
// Loaded as an EXTERNAL script from /sw-register.js so it satisfies
// `script-src 'self'` without needing 'unsafe-inline' in the CSP.
//
// When a new sw.js is served (byte-diff on BUILD_ID), the browser
// installs it, the new SW calls skipWaiting() + clients.claim(), and
// `controllerchange` fires on every open client. We reload ONCE so
// the tab picks up the new bundle without the user having to hard-refresh.
//
// AT MOST ONE AUTOMATIC RELOAD PER 30 s, PER TAB (2026-10-04). Measured
// 01:51-01:52: an open okuro tab on the owner's iPad reloaded ~42 times, about
// once a second, across a deploy. `refreshing` only guarded one page life, and
// every reload starts a new one, so nothing bounded the loop. The timestamp
// lives in sessionStorage, which survives a reload and is per tab. A reload
// asked for inside the window is DEFERRED to its end, not dropped, so a real
// version change still lands. The key is shared with src/lib/auto-reload.ts
// (the stale-chunk reload), so the two together cannot loop either.
// No sessionStorage (blocked, private mode): no automatic reload at all —
// a stale tab is a nuisance, a reload loop locks the owner out.
var OKURO_RELOAD_KEY = "okuro:auto-reload-at";
var OKURO_RELOAD_MIN_INTERVAL_MS = 30000;

function okuroGuardedReload() {
  var last;
  try {
    last = Number(sessionStorage.getItem(OKURO_RELOAD_KEY)) || 0;
  } catch (e) {
    return;
  }
  var wait = last + OKURO_RELOAD_MIN_INTERVAL_MS - Date.now();
  if (wait > 0) {
    setTimeout(okuroGuardedReload, wait);
    return;
  }
  try {
    sessionStorage.setItem(OKURO_RELOAD_KEY, String(Date.now()));
  } catch (e) {
    return;
  }
  location.reload();
}

// RELOAD ON A NEW BUILD WITH OR WITHOUT THE SERVICE WORKER (2026-11-28, todo
// 9eede385). Measured 2026-11-18: the owner's app window (QtWebEngine) kept
// the old bundle after a deploy — its new service worker installed, but the
// controllerchange reload above never ran. So the page also asks the server
// itself: index.html carries the build it came from (<meta name="okuro-build">,
// put there by the server from dist/build.json), and /build.json says which
// build is served now. They differ → the same guarded reload (one per 30 s).
// A page without the meta (a dev server, an older build) never polls.
var OKURO_BUILD_POLL_MS = 60000;

function okuroBuildCheck() {
  var meta = document.querySelector('meta[name="okuro-build"]');
  var mine = meta && meta.getAttribute("content");
  if (!mine) return;
  fetch("/build.json", { cache: "no-store" })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (b) {
      if (b && b.build && String(b.build) !== mine) okuroGuardedReload();
    })
    .catch(function () {});
}

if (typeof document !== "undefined" && document.querySelector('meta[name="okuro-build"]')) {
  setInterval(okuroBuildCheck, OKURO_BUILD_POLL_MS);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") okuroBuildCheck();
  });
}

if ("serviceWorker" in navigator) {
  var hadController = !!navigator.serviceWorker.controller;
  var refreshing = false;
  navigator.serviceWorker.addEventListener("controllerchange", function () {
    if (!hadController) return; // first-ever install — bundle already fresh
    if (refreshing) return;
    refreshing = true;
    okuroGuardedReload();
  });
  navigator.serviceWorker.register("/sw.js").then(function (reg) {
    // SPA tabs don't reload HTML, so register() only fires once per tab.
    // Poll for a new sw.js every 60s + whenever the tab becomes visible,
    // so long-lived tabs notice deploys and auto-reload shortly after.
    setInterval(function () { reg.update().catch(function () {}); }, 60000);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") reg.update().catch(function () {});
    });
  }).catch(function () {});
}
