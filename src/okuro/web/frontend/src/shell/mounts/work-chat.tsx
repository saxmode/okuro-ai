// SPDX-License-Identifier: Apache-2.0
/**
 * WORK/CHAT — one page, two addresses.
 *
 *   /work/chat               the conversation list, nothing open
 *   /work/chat/{sessionId}   the list, with that conversation beside it
 *
 * WHY A MOUNT AND NOT A REGISTRY LINE. `pages/chat.tsx` reads its session id
 * with `useParams<{ sessionId?: string }>()`, and under the shell the router
 * has already consumed the whole path — the detail segment arrives as the
 * `id` PROP, and `useParams` inside the leaf would see nothing. A descendant
 * `<Routes>` re-declares the address the shell resolved so the page's own
 * contract still holds, which is exactly what `mounts/know-repos.tsx` does for
 * `repo-detail.tsx`.
 *
 * ONE COMPONENT ON BOTH BRANCHES, DELIBERATELY. The list stays mounted while a
 * conversation opens beside it, so switching conversations never remounts it
 * and never restarts a stream. Rendering `<ChatPage />` directly on the bare
 * branch and through `<Routes>` on the detail branch would be two different
 * element positions and would remount on the first open — so the descendant
 * router carries both, with an index route for the bare address.
 */

import { lazy } from "react";
import { Route, Routes } from "react-router";
import { retryOnce } from "@/lib/lazy-with-retry";
import type { LeafViewProps } from "../views/registry";

const ChatPage = lazy(
  retryOnce(() => import("@/pages/chat").then((m) => ({ default: m.ChatPage }))),
);

/**
 * THE SLOT, NOT THE DOCUMENT — and this box is the whole reason chat can live
 * in the frame at all.
 *
 * A CHAT DOES NOT SCROLL THE PAGE, IT SCROLLS ITSELF: the transcript scrolls
 * and the composer stays pinned to the bottom. That needs a definite height,
 * and `.c-panes` has none to give — it is `flex:1 0 auto`, so its basis is its
 * CONTENT and a long conversation list simply makes it taller. Measured at
 * 800x513 with the page merely `h-full`: the pane grew to 3221px inside a
 * 513px frame, the chat to 2779px, and the composer went off the bottom of a
 * page that now scrolled in the shell's own scroller instead.
 *
 * `position:absolute; inset:0` INVERTS THAT, using the escape hatch `.pane`
 * documents: it is `position:relative` expressly so "a page's
 * `position:absolute; inset:0` still means this pane" (`shell.css`). Out of
 * flow, this box contributes nothing to the pane's height, so `.c-panes`
 * resolves its `flex:1` against the free space in `.content` — which IS
 * definite — and the pane stretches to that row. `inset:0` then reads the
 * frame's real slot, and `h-full` inside the page finally resolves to it.
 *
 * IT IS THIS LEAF'S BOX AND NOT A SHELL RULE. Every other leaf is a document
 * that is as tall as it is and scrolls in the container, which is R2 and is
 * correct for all 31 of them. Only a self-scrolling page needs the slot's
 * height, so the exception lives with the exception.
 */
/**
 * THE CORNER PLATE IS THE SHELL'S TO CLEAR NOW, NOT THIS LEAF'S.
 *
 * This box used to stop 64px short of the pane's bottom (the plate's own
 * tokens) because a chat's composer is PINNED to the bottom and cannot pass
 * under the corner actions — measured at 1366x900, `elementFromPoint` at the
 * Send button's centre returned the plate. Since 2026-09-28 the shell reserves
 * that room for EVERY leaf (`--sh-page-foot` on `.content`, shell.css), and
 * the pane already ends above the plate, so a second reservation here would
 * leave a 144px hole under the composer. `inset:0` = the pane = clear.
 */
export default function WorkChat(_props: LeafViewProps) {
  return (
    <div className="absolute inset-0">
      <Routes>
        <Route path=":topic/:leaf" element={<ChatPage />} />
        <Route path=":topic/:leaf/:sessionId" element={<ChatPage />} />
      </Routes>
    </div>
  );
}
