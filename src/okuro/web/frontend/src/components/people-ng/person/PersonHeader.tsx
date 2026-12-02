/**
 * The person header (r1 FINAL §5): who · how you know them · how to reach
 * them · last touch, and one primary action.
 *
 *   agent level   initials · name · current hats "+N" · relation word · scope
 *   owner level   + "N to confirm" · how you know them (relation_to_user,
 *                 unsourced) and the first channel · last touch
 *
 * Actions: Write to (COMPOSE, open at both levels — the text is the owner's)
 * · Add note · ⋯ (Survey about them, Interview about them, Edit). The owner
 * actions ask for the unlock first when the page is locked. The interview
 * (plan c5cd5218 U2) asks only what is missing and re-checks old answers.
 */

import { useNavigate } from "react-router";
import { MoreHorizontal, NotebookPen, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { AgentPerson, AgentChannel } from "@/lib/people-ng-api";
import type { Owner360 } from "@/lib/people-ng-owner-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { modeTitle } from "../capture/words";
import { useOwnerSession } from "../owner/session";
import { UNSOURCED } from "./badges";
import { SCOPE_WORD, hatLine, initials, lastTouchSentence, relationWord, toConfirmText, writeToPath } from "./model";

export type HeaderActions = {
  onAddNote: () => void;
  onSurvey: () => void;
  onInterview: () => void;
  onEdit: () => void;
};

export function PersonHeader({
  person,
  channels,
  owner,
  actions,
}: {
  person: AgentPerson;
  channels: readonly AgentChannel[];
  owner: Owner360 | undefined;
  actions: HeaderActions;
}) {
  const navigate = useNavigate();
  const { unlocked, requestUnlock } = useOwnerSession();
  const hats = hatLine(person.hats);
  const confirm = owner ? toConfirmText(owner.to_confirm) : null;
  const channel = channels.find((c) => c.status === "active") ?? null;
  const knowsAs = owner?.person.relation_to_user?.trim() || null;
  const relation = relationWord(person.relation_type);
  const ownerOnly = (fn: () => void) => () => (unlocked ? fn() : requestUnlock());
  // CO-PRESENCE: the person page (and the peek) is where okuro's blob finds `person:<id>`
  // after CO_ROUTES.person opens it.
  const { ref: coRef } = useCopresenceTarget(`person:${person.id}`);

  return (
    <header ref={coRef} className="flex flex-col gap-3 border-b border-border px-4 py-4" data-testid="person-header">
      <div className="flex items-start gap-3">
        <span
          aria-hidden
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-border bg-surface-elevated text-sm font-semibold text-fg"
        >
          {initials(person.display_name)}
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <h2 className="truncate text-lg font-semibold text-fg">{person.display_name}</h2>
            {confirm && <span className="text-xs text-fg-muted">{confirm}</span>}
          </div>
          <p className="text-sm text-fg">
            {hats ? (
              <>
                {hats.first}
                {hats.more > 0 && <span className="text-fg-muted"> +{hats.more} {hats.more === 1 ? "hat" : "hats"}</span>}
              </>
            ) : (
              <span className="text-fg-muted">No hat recorded</span>
            )}
          </p>
          <p className="mt-0.5 flex flex-wrap gap-x-1.5 text-xs text-fg-muted" data-testid="person-knows">
            {knowsAs && (
              <span>
                <span className="text-fg">{knowsAs}</span>{" "}
                <span className="text-fg-muted italic" title={UNSOURCED}>
                  (unsourced)
                </span>
              </span>
            )}
            {knowsAs && <span aria-hidden>·</span>}
            {channel && <span>you speak as {channel.label}</span>}
            {channel && <span aria-hidden>·</span>}
            {relation && <span>{relation}</span>}
            {relation && <span aria-hidden>·</span>}
            <span>{SCOPE_WORD[person.scope]}</span>
          </p>
          {owner && (
            <p className="mt-0.5 text-xs text-fg-muted" data-testid="person-last-touch">
              Last touch {lastTouchSentence(owner.last_touch)}
            </p>
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={() => navigate(writeToPath(person.id, channels))}>
          <Send className="h-3.5 w-3.5" />
          Write to
        </Button>
        <Button size="sm" variant="outline" onClick={ownerOnly(actions.onAddNote)}>
          <NotebookPen className="h-3.5 w-3.5" />
          Add note
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="icon-sm" variant="ghost" aria-label="More actions">
              <MoreHorizontal />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuItem onSelect={ownerOnly(actions.onSurvey)}>{modeTitle("survey", person.display_name)}</DropdownMenuItem>
            <DropdownMenuItem onSelect={ownerOnly(actions.onInterview)}>{modeTitle("interview", person.display_name)}</DropdownMenuItem>
            <DropdownMenuItem onSelect={ownerOnly(actions.onEdit)}>Edit</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  );
}
