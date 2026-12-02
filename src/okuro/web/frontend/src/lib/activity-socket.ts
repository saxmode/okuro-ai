// SPDX-License-Identifier: Apache-2.0
/**
 * ONE `/ws/activity` SOCKET PER TAB, shared by every consumer.
 *
 * Each hook that wanted live activity used to open its own socket: the shell's
 * pulse provider, the Now page (which called `usePulseData` itself) and the
 * orchestrator status chip. Measured 2026-09-23: three sockets on one page, and
 * the server broadcasts every event to every socket, so each event was sent,
 * received and parsed three times — and the sidepanel and the Now page each
 * counted from their own mount. The counts were right; the work was tripled.
 *
 * Refcounted: the socket opens with the first subscriber and closes with the
 * last, so a test that unmounts gets a fresh socket next time. Frames are
 * parsed ONCE here and handed out as objects. A subscriber that joins while the
 * socket is already open is told so immediately.
 */

import ReconnectingWebSocket from "reconnecting-websocket";
import { getToken } from "@/lib/api";

export interface ActivitySubscriber {
  /** Every parsed frame. Filtering by type is the subscriber's business. */
  onMessage?: (msg: unknown) => void;
  onStatus?: (connected: boolean) => void;
}

let socket: ReconnectingWebSocket | null = null;
let connected = false;
const subscribers = new Set<ActivitySubscriber>();

function open(): ReconnectingWebSocket {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const urlProvider = async () => {
    const token = await getToken();
    return `${proto}//${location.host}/ws/activity?token=${encodeURIComponent(token)}`;
  };
  const ws = new ReconnectingWebSocket(urlProvider, [], {
    connectionTimeout: 3000,
    maxReconnectionDelay: 10_000,
  });
  // A socket closed on the last unsubscribe can still fire `onclose` after
  // its successor opened; only the current socket may speak.
  const setStatus = (next: boolean) => {
    if (socket !== ws) return;
    connected = next;
    for (const s of [...subscribers]) s.onStatus?.(next);
  };
  ws.onopen = () => setStatus(true);
  ws.onclose = () => setStatus(false);
  ws.onmessage = (ev: { data: unknown }) => {
    if (socket !== ws) return;
    let msg: unknown;
    try {
      msg = JSON.parse(ev.data as string);
    } catch {
      return;
    }
    for (const s of [...subscribers]) s.onMessage?.(msg);
  };
  return ws;
}

/** Subscribe to the shared socket. Returns the unsubscribe function. */
export function subscribeActivity(sub: ActivitySubscriber): () => void {
  subscribers.add(sub);
  if (!socket) socket = open();
  else if (connected) sub.onStatus?.(true);
  return () => {
    subscribers.delete(sub);
    if (subscribers.size === 0 && socket) {
      socket.close();
      socket = null;
      connected = false;
    }
  };
}
