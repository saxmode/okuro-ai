// Okuro service worker — pass-through + per-build version stamp + okuro's own
// notifications (push / notificationclick, at the end of this file).
// The BUILD_ID below changes every build so the browser detects a new SW,
// installs it, and clients.claim() triggers `controllerchange` in the page —
// which the inline bootstrap in index.html turns into a single reload.
// Vite plugin `okuro-sw-build-stamp` replaces __BUILD_ID__ at build time.
const BUILD_ID = "__BUILD_ID__";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) =>
  e.waitUntil(
    (async () => {
      // Purge ALL Cache Storage left by an older caching SW (pre-kill-switch
      // builds shipped a workbox/precache worker that served stale bundles
      // for-ever — the source of "my fix didn't show up after a hard
      // refresh"). The no-op fetch handler below never populates a cache, so
      // deleting every entry is safe and evicts any poisoned bundle the
      // moment this worker takes over.
      try {
        const keys = await caches.keys();
        await Promise.all(keys.map((k) => caches.delete(k)));
      } catch (_) {
        /* caches API unavailable — nothing to purge */
      }
      await self.clients.claim();
    })(),
  ),
);

// No caching. Okuro is a local server — always reachable.
//
// Do NOT intercept Server-Sent Events: routing an EventSource through
// respondWith(fetch()) makes the browser buffer the streamed body, so
// token-by-token responses (Studio chat) arrive all at once. Returning
// without calling respondWith lets the browser handle the EventSource
// natively, preserving the stream.
//
// Do NOT intercept anything but GET (2026-11-15, Make image upload 422): a
// POST/PUT re-issued with fetch(e.request) loses its body in WebKit (Safari
// 26.5-26.7, every iPad/iPhone browser) — a multipart upload arrives with
// Content-Length: 0 and okuro answers "file: Field required". WebKit bugs
// 319985 / 319396. A write the worker does not touch goes out as the page sent it.
self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  const accept = e.request.headers.get("accept") || "";
  if (accept.includes("text/event-stream")) return;
  e.respondWith(fetch(e.request));
});

// okuro's own notifications (okuro.notify.push). The payload is
// {title, body, url, tag} — okuro.notify.render.push.
//
// EVERY PUSH SHOWS A NOTIFICATION. iOS counts a push that shows none as
// "silent", and the third silent push removes every subscription okuro has on
// that phone. So a payload that cannot be read still shows a plain okuro
// notification, and a showNotification that fails is retried with that one.
const PUSH_ICON = "/icons/icon-192.png";
const PUSH_FALLBACK = { title: "okuro", body: "Open okuro to see what's new.", url: "/", tag: "okuro" };

// Only a path inside okuro opens; anything else opens okuro's start page.
function okuroUrl(url) {
  try {
    const u = new URL(typeof url === "string" && url ? url : "/", self.location.origin);
    return u.origin === self.location.origin ? u.href : new URL("/", self.location.origin).href;
  } catch (_) {
    return new URL("/", self.location.origin).href;
  }
}

function readPush(data) {
  let m = null;
  try {
    m = data ? data.json() : null;
  } catch (_) {
    m = null;
  }
  if (!m || typeof m !== "object") return PUSH_FALLBACK;
  const text = (v) => (typeof v === "string" ? v : "");
  return {
    title: text(m.title) || PUSH_FALLBACK.title,
    body: text(m.body),
    url: text(m.url) || "/",
    tag: text(m.tag) || PUSH_FALLBACK.tag,
  };
}

function showPush(n) {
  return self.registration.showNotification(n.title, {
    body: n.body,
    tag: n.tag,
    icon: PUSH_ICON,
    data: { url: okuroUrl(n.url) },
  });
}

self.addEventListener("push", (e) => {
  e.waitUntil(showPush(readPush(e.data)).catch(() => showPush(PUSH_FALLBACK)));
});

// A tap: bring an open okuro window forward and take it to the notice's page;
// with none open, open one there.
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const href = okuroUrl(e.notification.data && e.notification.data.url);
  e.waitUntil(
    (async () => {
      const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      const win = wins.find((c) => {
        try {
          return new URL(c.url).origin === self.location.origin;
        } catch (_) {
          return false;
        }
      });
      if (win) {
        try {
          await win.focus();
          if (win.url !== href) await win.navigate(href);
          return;
        } catch (_) {
          /* a window this worker does not control cannot be navigated — open one */
        }
      }
      await self.clients.openWindow(href);
    })(),
  );
});
