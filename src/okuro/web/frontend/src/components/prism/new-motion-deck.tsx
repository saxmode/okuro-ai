// <!-- AGENT_HEADER
// role: code
// purpose: "New deck" on the /prism page — the owner says WHAT the deck should carry and TO
//   WHOM (people or channels from okuro-people) and nothing else. One unattended run does the
//   research, the language, the editorial work, the design (the reader's brand) and the build
//   (POST /api/prism-stage/decks → the prism-motion workflow).
// AGENT_HEADER_END -->
import { Film, Loader2 } from "lucide-react";
import { useState } from "react";

import { RecipientPicker } from "@/components/people-ng/compose/RecipientPicker";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { prismStageApi } from "@/lib/prism-api";
import type { Recipient } from "@/lib/profile-v2-api";
import { errorParts } from "@/lib/error-toast";

/** Why the start button is off, or null when it can start. */
export function newDeckBlocker(brief: string, recipients: Recipient[]): string | null {
  if (!brief.trim()) return "Say what the deck should carry.";
  if (recipients.length === 0) return "Pick who it is for.";
  return null;
}

export function NewMotionDeck({
  open,
  onOpenChange,
  onStarted,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onStarted: () => void;
}) {
  // CO-PRESENCE: the brief, the recipients and Make are steps of okuro's guide. Make starts one
  // unattended run (research, writing, design, build) — the user's press, never okuro's.
  const { ref: coBriefRef } = useCopresenceTarget("ui:prism.deck-brief", "What the deck should carry");
  const { ref: coWhoRef } = useCopresenceTarget("ui:prism.deck-recipients", "Who is it for?");
  const { ref: coMakeRef } = useCopresenceTarget("ui:prism.deck-make", "Make the deck");
  const [brief, setBrief] = useState("");
  const [recipients, setRecipients] = useState<Recipient[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const blocker = newDeckBlocker(brief, recipients);

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      await prismStageApi.create({ brief: brief.trim(), recipients });
      setBrief("");
      setRecipients([]);
      onOpenChange(false);
      onStarted();
    } catch (e) {
      setError(errorParts(e).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Film size={16} /> New motion deck
          </DialogTitle>
          <DialogDescription>
            Say what it should carry and who it is for. Prism researches the topic, picks the language and the
            reader&apos;s brand, writes, builds and checks the deck — one run, nothing to do by hand.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <label className="flex flex-col gap-1.5">
            <span className="text-xs font-semibold text-fg-muted">What should the deck carry?</span>
            <Textarea
              ref={coBriefRef}
              rows={5}
              value={brief}
              onChange={(e) => setBrief(e.target.value)}
              placeholder="e.g. What it would take to bring our system to the cloud and have it support the whole organisation."
              aria-label="What the deck should carry"
            />
          </label>
          <div className="flex flex-col gap-1.5">
            <span className="text-xs font-semibold text-fg-muted">Who is it for?</span>
            <div ref={coWhoRef} data-okuro-members="button[aria-pressed]">
              <RecipientPicker value={recipients} onChange={setRecipients} />
            </div>
            <span className="text-2xs text-fg-subtle">
              A channel brings its brand, register and language. One deck per recipient.
            </span>
          </div>
          {error && <p className="text-xs text-error">{error}</p>}
          <div className="flex items-center justify-end gap-2">
            {blocker && <span className="text-2xs text-fg-subtle">{blocker}</span>}
            <Button ref={coMakeRef} size="sm" disabled={blocker != null || busy} onClick={start}>
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Film className="h-3.5 w-3.5" />}
              {busy ? "Starting…" : `Make ${recipients.length > 1 ? `${recipients.length} decks` : "the deck"}`}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
