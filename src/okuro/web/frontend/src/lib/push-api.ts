import { api } from "@/lib/api";

/**
 * okuro's own notifications, client side.
 *
 * Mirrors `/api/push/*` (okuro/orchestrator/api/push_api.py). The private key
 * never reaches the page; `public_key` is the `applicationServerKey` the
 * browser subscribes with. A device is known to okuro by its subscription's
 * `endpoint`, which is why `status` takes it.
 */

export interface PushStatus {
  /** False when okuro cannot send here (e.g. its keyring is locked) — `reason` says why. */
  available: boolean;
  reason: string;
  public_key: string;
  /** Whether okuro knows the subscription whose endpoint was passed. */
  subscribed: boolean;
  /** Devices with notifications on, across all of the owner's devices. */
  devices: number;
}

export interface PushTestResult {
  status: "sent" | "skipped" | "unavailable" | "failed" | "refused";
  /** A plain sentence for the page. */
  message: string;
  sent_to: number;
  devices: number;
}

export const pushApi = {
  status: (endpoint = "") =>
    api<PushStatus>(
      `/api/push/status${endpoint ? `?endpoint=${encodeURIComponent(endpoint)}` : ""}`,
    ),
  subscribe: (subscription: PushSubscriptionJSON, label: string) =>
    api<{ subscribed: boolean; devices: number }>("/api/push/subscribe", {
      method: "POST",
      body: JSON.stringify({ subscription, label }),
    }),
  unsubscribe: (endpoint: string) =>
    api<{ subscribed: boolean; devices: number }>("/api/push/unsubscribe", {
      method: "POST",
      body: JSON.stringify({ endpoint }),
    }),
  test: () => api<PushTestResult>("/api/push/test", { method: "POST" }),
};

/**
 * Can THIS browser get okuro's notifications?
 *
 *   needs-home-screen  an iPhone/iPad Safari tab: Apple allows web push only in
 *                      a web app added to the Home Screen (iOS 16.4+), and a
 *                      tab has no `Notification` at all
 *   unsupported        no service worker / Push API / Notification here
 *   ready              it can subscribe
 *
 * iPadOS reports itself as a Mac; touch points tell them apart.
 */
export type PushSupport = "unsupported" | "needs-home-screen" | "ready";

interface NavLike {
  userAgent?: string;
  platform?: string;
  maxTouchPoints?: number;
  standalone?: boolean;
  serviceWorker?: unknown;
}

interface WinLike {
  matchMedia?: (q: string) => { matches: boolean };
  PushManager?: unknown;
  Notification?: unknown;
}

export function isAppleMobile(nav: NavLike): boolean {
  const ua = nav.userAgent ?? "";
  return /iPhone|iPad|iPod/.test(ua) || (nav.platform === "MacIntel" && (nav.maxTouchPoints ?? 0) > 1);
}

export function isInstalledApp(nav: NavLike, win: WinLike): boolean {
  if (nav.standalone === true) return true;
  const mq = (q: string) => (win.matchMedia ? win.matchMedia(q).matches : false);
  // WebKit reports a standalone manifest app as fullscreen (bug 264218).
  return mq("(display-mode: standalone)") || mq("(display-mode: fullscreen)");
}

export function pushSupport(
  nav: NavLike = navigator as unknown as NavLike,
  win: WinLike = window as unknown as WinLike,
): PushSupport {
  if (isAppleMobile(nav) && !isInstalledApp(nav, win)) return "needs-home-screen";
  if (!("serviceWorker" in nav) || !nav.serviceWorker || !win.PushManager || !win.Notification) {
    return "unsupported";
  }
  return "ready";
}

/** What the device list calls this device. */
export function deviceLabel(nav: NavLike = navigator as unknown as NavLike): string {
  const ua = nav.userAgent ?? "";
  if (/iPhone|iPod/.test(ua)) return "iPhone";
  if (/iPad/.test(ua) || (nav.platform === "MacIntel" && (nav.maxTouchPoints ?? 0) > 1)) return "iPad";
  if (/Android/.test(ua)) return "Android phone";
  if (/Macintosh|Mac OS X/.test(ua)) return "Mac";
  if (/Windows/.test(ua)) return "Windows PC";
  if (/Linux/.test(ua)) return "Linux PC";
  return "This device";
}

/** base64url -> the bytes `pushManager.subscribe` takes as applicationServerKey. */
export function keyBytes(b64url: string): Uint8Array<ArrayBuffer> {
  const b64 = (b64url + "=".repeat((4 - (b64url.length % 4)) % 4))
    .replace(/-/g, "+")
    .replace(/_/g, "/");
  const raw = atob(b64);
  const out = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

function sameKey(sub: PushSubscription, publicKey: string): boolean {
  const k = sub.options?.applicationServerKey;
  if (!k) return true;
  const a = new Uint8Array(k);
  const b = keyBytes(publicKey);
  return a.length === b.length && a.every((x, i) => x === b[i]);
}

/**
 * The browser half of the switch — injectable, so the page is testable without
 * a real service worker, Push API or permission prompt.
 */
export interface PushDevice {
  support(): PushSupport;
  permission(): NotificationPermission;
  /** MUST be the first thing a tap handler awaits: iOS only prompts inside the tap. */
  requestPermission(): Promise<NotificationPermission>;
  /** This browser's current subscription's endpoint, or null. */
  currentEndpoint(): Promise<string | null>;
  /** Subscribe (reusing a subscription made with this key) and return its JSON. */
  subscribe(publicKey: string): Promise<PushSubscriptionJSON>;
  /** Drop this browser's subscription; returns the endpoint it had, or null. */
  unsubscribe(): Promise<string | null>;
  label(): string;
}

async function registration(): Promise<ServiceWorkerRegistration | undefined> {
  return navigator.serviceWorker.getRegistration();
}

export const browserPushDevice: PushDevice = {
  support: () => pushSupport(),
  permission: () => (typeof Notification === "undefined" ? "denied" : Notification.permission),
  requestPermission: () => Notification.requestPermission(),
  currentEndpoint: async () => {
    if (pushSupport() !== "ready") return null;
    const reg = await registration();
    const sub = reg ? await reg.pushManager.getSubscription() : null;
    return sub?.endpoint ?? null;
  },
  subscribe: async (publicKey) => {
    // `ready` waits for an ACTIVE worker — subscribing without one is refused.
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (sub && !sameKey(sub, publicKey)) {
      // made with an older okuro key: the push service would refuse it
      await sub.unsubscribe();
      sub = null;
    }
    sub ??= await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: keyBytes(publicKey),
    });
    return sub.toJSON();
  },
  unsubscribe: async () => {
    const reg = await registration();
    const sub = reg ? await reg.pushManager.getSubscription() : null;
    if (!sub) return null;
    const endpoint = sub.endpoint;
    await sub.unsubscribe();
    return endpoint;
  },
  label: () => deviceLabel(),
};
