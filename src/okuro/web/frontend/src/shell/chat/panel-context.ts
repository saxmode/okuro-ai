// SPDX-License-Identifier: Apache-2.0
/** The chat side panel's open state, shared with the corner glyph (Corner.tsx). */
import { createContext, useContext } from "react";

export interface ChatPanelState {
  open: boolean;
  toggle(): void;
  setOpen(open: boolean): void;
  /** A PAGE ASKS OKURO (owner 2026-11-05, GPU page "Investigate"): opens the
   *  panel and hands it a request. A running session gets it at once, as the
   *  next message; with none it waits behind the cost line (D2 — the first
   *  message never spends without a confirm) and is shown there. */
  ask(text: string, opts?: AskOptions): void;
}

/** How a page's request runs. */
export interface AskOptions {
  /** okuro should SHOW its work on the page (co-presence) for this request.
   *  When "okuro on the page" is off, the panel asks first — Allow turns it on
   *  for this request's turn only, never silently and never for good. */
  copresence?: boolean;
  /** a short line the consent card shows above the request ("Bring the
   *  report in step with the flow") */
  title?: string;
}

export const ChatPanelContext = createContext<ChatPanelState | null>(null);

/** The panel's open state, or null outside a frame that hosts it. */
export function useChatPanel(): ChatPanelState | null {
  return useContext(ChatPanelContext);
}
