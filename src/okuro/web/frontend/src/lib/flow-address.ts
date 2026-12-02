// SPDX-License-Identifier: Apache-2.0
/**
 * The address of a flow document under the shell: `/work/flow/{id}`, the
 * query kept for every OTHER key (`?embed=1` above all, which PRISM sets
 * cross-leaf).
 *
 * The "which document" spellings are dropped, because one document must not
 * carry two of them: `?id=` and `?new=1` (legacy), and `?view=new` — the
 * blank-canvas request — once there IS a document id. Measured 2026-10-14 on
 * the chat-stream harness: a flow saved from the chat landed on
 * `/work/flow/<id>?view=new`. The router had moved to the clean address; the
 * canvas's `loadFlow` (memoised with no deps) still held the MOUNT-time
 * `syncId`, whose captured query carried `view=new`, and merged it back. The
 * earlier fix removed one such caller; this rule covers every caller.
 */
export function flowAddress(next: string | null, params: URLSearchParams): string {
  const merged = new URLSearchParams(params);
  merged.delete("id");
  merged.delete("new");
  if (next && merged.get("view") === "new") merged.delete("view");
  const q = merged.toString();
  return (next ? `/work/flow/${encodeURIComponent(next)}` : "/work/flow") + (q ? `?${q}` : "");
}
