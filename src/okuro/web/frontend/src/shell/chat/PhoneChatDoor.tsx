// SPDX-License-Identifier: Apache-2.0
/**
 * THE PHONE'S CHAT DOOR (owner ruling 6, 2026-10-13) — the desktop corner
 * glyph's twin, in the phone panel sheet's toolbar (PhoneShell).
 *
 * NOT A FIXED CONTROL OF ITS OWN. The phone's footer lane and the config opener
 * (`#sh-fab`) own the bottom edge (CONFIG OPENER lane rules); a chat glyph
 * there would be one more thing parked over a leaf's corner controls. Inside
 * the sheet it costs no lane. The chat opens as a full-screen sheet once the
 * panel sheet has gone (`closeThen`), for the same modality reason as feedback.
 */
import { MessageSquare } from "lucide-react";
import { useChatPanel } from "./panel-context";

export function PhoneChatDoor({ closeThen }: { closeThen(next: () => void): void }) {
  const chat = useChatPanel();
  if (!chat) return null;
  return (
    <button
      type="button"
      className="hit sh-ctl"
      aria-label="Chat with okuro"
      data-testid="ph-chat-open"
      onClick={() => closeThen(() => chat.setOpen(true))}
    >
      <MessageSquare aria-hidden="true" />
    </button>
  );
}
