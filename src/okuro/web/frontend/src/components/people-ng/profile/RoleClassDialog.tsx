/**
 * ROLE CLASS — change the role class of the hat the profile's suggestions
 * come from (PEOPLE-PORT W2a, critique H3).
 *
 *   Pick      a class from the server's one catalog (GET /api/crm/role-classes)
 *   Check     PUT …/affiliations/{aid}?dry_run=1 — nothing is written; the
 *             server answers what the change moves, computed by its own readers
 *   Review    all three effects before saving: the slider suggestions, the
 *             audiences the person joins or leaves, the channel role lines
 *   Save      PUT …/affiliations/{aid} {role_class}; writes no profile value
 *
 * Owner level: the body sits under OwnerGate, so a locked page sends nothing.
 * Every call is an owner write (useOwnerMutation), purged by a lock.
 */

import { useState } from "react";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "@/components/ui/toast";
import { crmApi } from "@/lib/crm-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import type { HatRef } from "@/lib/people-ng-api";
import { OwnerGate } from "../owner/OwnerLock";
import { refusedForLock, useOwnerMutation } from "../owner/session";
import { Choice, Field, errorText, useInvalidateNg } from "../parts";
import { useRoleClassCatalog } from "../queries";
import { hatText } from "../words";
import {
  ROLE_CLASS_WORDS as W,
  audienceEffectLines,
  channelEffectLines,
  roleClassOptions,
  suggestionEffectLines,
} from "./words";

function Effect({ title, lines, empty }: { title: string; lines: string[]; empty: string }) {
  return (
    <section className="flex flex-col gap-1" aria-label={title}>
      <h4 className="text-2xs font-semibold text-fg">{title}</h4>
      {lines.length === 0 ? (
        <p className="text-2xs text-fg-muted">{empty}</p>
      ) : (
        <ul className="flex flex-col gap-0.5 text-2xs text-fg">
          {lines.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

function RoleClassBody({
  personId,
  hat,
  labelOf,
  onDone,
}: {
  personId: string;
  hat: HatRef;
  labelOf: (key: string) => string;
  onDone: () => void;
}) {
  const invalidate = useInvalidateNg();
  const catalog = useRoleClassCatalog();
  const current = hat.role_class ?? "";
  const [picked, setPicked] = useState(current);

  const preview = useOwnerMutation({
    mutationFn: (rc: string) => crmApi.previewRoleClass(personId, hat.id, rc || null),
  });
  const save = useOwnerMutation({
    mutationFn: (rc: string) => crmApi.setRoleClass(personId, hat.id, rc || null),
    onSuccess: () => {
      toast.success(W.saved);
      void invalidate();
      onDone();
    },
    onError: (e) => void refusedForLock(e, W.notSaved),
  });

  const pick = (rc: string) => {
    setPicked(rc);
    save.reset();
    if (rc === current) preview.reset();
    else preview.mutate(rc);
  };

  const options = roleClassOptions(catalog.data?.role_classes ?? [], current);
  // CO-PRESENCE: the dialog's two ways out (after ui:people.role-class).
  const { ref: coSaveRef } = useCopresenceTarget("ui:people.role-class-save", "Save role class");
  const { ref: coCancelRef } = useCopresenceTarget("ui:people.role-class-cancel", "Cancel");
  // Only the preview of what is picked now may be saved.
  const effects = preview.isSuccess && preview.variables === picked ? preview.data.effects : null;

  return (
    <div className="flex flex-col gap-3" data-testid="role-class-body">
      <Field label={W.field}>
        <Choice value={picked} onChange={pick} options={options} noneLabel={W.none} ariaLabel={W.field} />
      </Field>

      {picked === current ? (
        <p className="text-2xs text-fg-muted">{W.pick}</p>
      ) : preview.isError ? (
        <p role="alert" className="rounded border border-error/40 bg-error-subtle px-2.5 py-2 text-2xs text-fg">
          {W.notChecked} — {errorText(preview.error)}
        </p>
      ) : !effects ? (
        <p role="status" className="flex items-center gap-2 text-2xs text-fg-muted">
          <Loader2 className="h-3 w-3 animate-spin" />
          {W.checking}
        </p>
      ) : (
        <div className="flex flex-col gap-2" data-testid="role-class-effects">
          <Effect title={W.suggestions} lines={suggestionEffectLines(effects, labelOf)} empty={W.noSuggestions} />
          <Effect title={W.audiences} lines={audienceEffectLines(effects)} empty={W.noAudiences} />
          <Effect title={W.channels} lines={channelEffectLines(effects)} empty={W.noChannels} />
        </div>
      )}

      {save.isError && (
        <p role="alert" className="rounded border border-error/40 bg-error-subtle px-2.5 py-2 text-2xs text-fg">
          {W.notSaved} — {errorText(save.error)}
        </p>
      )}

      <DialogFooter>
        <Button ref={coCancelRef} size="xs" variant="ghost" onClick={onDone}>
          {W.cancel}
        </Button>
        <Button ref={coSaveRef} size="xs" disabled={!effects || save.isPending} onClick={() => save.mutate(picked)}>
          {save.isPending && <Loader2 className="h-3 w-3 animate-spin" />}
          {W.save}
        </Button>
      </DialogFooter>
    </div>
  );
}

export function RoleClassDialog({
  open,
  onOpenChange,
  personId,
  hat,
  labelOf,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  personId: string;
  hat: HatRef;
  /** A slider key in the registry's words (the profile meta). */
  labelOf: (key: string) => string;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg" data-testid="role-class-dialog">
        <DialogHeader>
          <DialogTitle>
            {W.title} — {hatText(hat)}
          </DialogTitle>
          <DialogDescription>{W.intro}</DialogDescription>
        </DialogHeader>
        {/* Keyed by the hat and its class: every opening starts from what is stored. */}
        <OwnerGate what={W.locked}>
          {open && (
            <RoleClassBody
              key={`${hat.id}|${hat.role_class ?? ""}`}
              personId={personId}
              hat={hat}
              labelOf={labelOf}
              onDone={() => onOpenChange(false)}
            />
          )}
        </OwnerGate>
      </DialogContent>
    </Dialog>
  );
}
