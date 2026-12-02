/**
 * THE SEAM between the read page (B3) and the capture UI (B4), frozen shapes
 * v1 §6. The page owns the tabs and the header; B4's components mount here:
 *
 *   activityTop   top of the Activity tab — B4 `ActivityPanel({personId})`;
 *                 `focusKey` changes when the header's "Add note" asks for
 *                 the composer
 *   readTop       Read tab, under the header — B4 `ProposalReviewCard({personId})`
 *   survey        the "Survey about them" dialog — B4 `SurveyDialog`; `mode`
 *                 "interview" for "Interview about them" (plan c5cd5218 U2)
 *
 * B4 fills `CAPTURE_SLOTS` with its imports (the one edit B4 makes in this
 * file); nothing else in the page names a capture component. A slot left
 * empty renders nothing. Every slot gets the person's display name for its
 * copy ("What happened when you met <name>?").
 */

import type { ReactNode } from "react";
import { ActivitySlot, ProposalSlot, SurveySlot } from "../capture/slots";

export type SlotPerson = { personId: string; personName: string };

export type CaptureSlots = {
  activityTop?: (p: SlotPerson & { focusKey: number }) => ReactNode;
  readTop?: (p: SlotPerson) => ReactNode;
  survey?: (
    p: SlotPerson & { open: boolean; onOpenChange: (open: boolean) => void; mode?: "survey" | "interview" },
  ) => ReactNode;
};

export const CAPTURE_SLOTS: CaptureSlots = {
  activityTop: (p) => <ActivitySlot {...p} />,
  readTop: (p) => <ProposalSlot {...p} />,
  survey: (p) => <SurveySlot {...p} />,
};
