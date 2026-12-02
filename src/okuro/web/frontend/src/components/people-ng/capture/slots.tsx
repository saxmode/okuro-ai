/**
 * CAPTURE → the person page's slots (B3 `person/capture-slots.tsx`, frozen
 * shapes §6). The page passes the id and the name (`SlotPerson`); the capture
 * copy needs the name ("What happened when you met <name>?", the N1 line, the
 * dialog title).
 */

import type { SlotPerson } from "../person/capture-slots";
import { ActivityPanel } from "./ActivityPanel";
import { ProposalReviewCard } from "./ProposalReviewCard";
import { SurveyDialog } from "./SurveyDialog";

export function ActivitySlot({ personId, personName, focusKey }: SlotPerson & { focusKey: number }) {
  // focusKey 0 = the page just opened: no focus grab until "Add note" asks.
  return <ActivityPanel personId={personId} personName={personName} focusKey={focusKey || undefined} />;
}

export function ProposalSlot({ personId }: SlotPerson) {
  return <ProposalReviewCard personId={personId} />;
}

export function SurveySlot({
  personId,
  personName,
  open,
  onOpenChange,
  mode = "survey",
}: SlotPerson & { open: boolean; onOpenChange: (open: boolean) => void; mode?: "survey" | "interview" }) {
  // keyed by mode: switching between Survey and Interview starts that one afresh
  return <SurveyDialog key={mode} open={open} onOpenChange={onOpenChange} personId={personId} personName={personName} mode={mode} />;
}
