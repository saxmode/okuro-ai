/**
 * Person 360 · PROFILE — the v2 preference configurator (spec draft r3 §2–§3,
 * contract cc075887 §4.1–4.3, 4.6).
 *
 *   Applies to   the lens: all hats, or one of this person's hats
 *   Suggestions from   the role behind the faint chips, and the hat whose
 *                role class "Change" sets (RoleClassDialog: all three effects
 *                previewed before saving; never a stored value)
 *   Saved as     the source an edit is written with: your view (default) ·
 *                they told me (stated) · observed
 *   Structure 7 · Style 4 · Tone 3 — sliders in the v1 row look, a Clear per group
 *   Practical    length, languages, address form, formats, access needs, presentation, knowledge
 *   Effective    what the translator receives, as the server compiled it
 *   Self-filled  "Ask them to fill it" downloads the offline form for this
 *                person; "Import answers" checks a returned file, then applies
 *   Imported     "Import notes or a file" reads first-person material on the
 *                local model; the owner ticks what goes to To confirm
 *                (ImportSourceDialog, PEOPLE-PORT W2b)
 *
 * Every click is its own PUT, as in v1 — no save button to forget. The server
 * is the source of truth for the rows, their order, labels and instructions
 * (GET /profile/meta); nothing about a slider is spelled on this side.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Eraser, FileInput, FileText, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import type { HatRef, Scope } from "@/lib/people-ng-api";
import {
  EDIT_SOURCES,
  NONE_FOR_HAT,
  routeMissing,
  type AccessNeedsValue,
  type EditSource,
  type PracticalKey,
  type PracticalStored,
  type ProfileWrite,
} from "@/lib/profile-v2-api";
import { ArmButton, Choice, ErrorBox, Field, Loading, errorText } from "../parts";
import { IMPORT_WORDS } from "../capture/words";
import { hatText } from "../words";
import { EffectivePanel } from "./EffectivePanel";
import { ImportAnswersDialog } from "./ImportAnswersDialog";
import { ImportSourceDialog } from "./ImportSourceDialog";
import { PracticalPanel } from "./PracticalPanel";
import { profileKey, useAllowlist, useProfile, useProfileMeta, useProfileWrite } from "./queries";
import { RoleClassDialog } from "./RoleClassDialog";
import { SelfformSend } from "./SelfformSend";
import { SliderRow } from "./SliderRow";
import { keyLabel } from "./selfform-words";
import {
  EDIT_SOURCE_LABEL,
  ROLE_CLASS_WORDS,
  SOURCE_LABEL,
  clearGroup,
  isActive,
  poleStanding,
  replaceLabel,
  setCount,
  sliderState,
  sourceConflicts,
  suggestionsFromText,
  type SourceConflict,
} from "./words";

export function ProfileTab({
  personId,
  personName,
  scope,
  hats,
}: {
  personId: string;
  personName: string;
  /** Decides the self-form's notice pause (a test person is exempt). */
  scope?: Scope;
  hats: HatRef[];
}) {
  const [lens, setLens] = useState("all");
  const [source, setSource] = useState<EditSource>("your_view");
  /** Clicks in flight, by slider key: shown as selected until the server answers. */
  const [pending, setPending] = useState<Record<string, number | null>>({});
  const [asking, setAsking] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importingSource, setImportingSource] = useState(false);
  const [pickingRole, setPickingRole] = useState(false);
  // CO-PRESENCE: the role behind the suggestions (W2a) — "where do I change their role?"
  const { ref: coRoleClassRef } = useCopresenceTarget("ui:people.role-class", "Change the role class");
  // CO-PRESENCE: the import of notes or a file (W2b) — "how do I add what they wrote to me?"
  const { ref: coImportSourceRef } = useCopresenceTarget("ui:people.import-source", IMPORT_WORDS.open);

  const metaQ = useProfileMeta();
  const allowQ = useAllowlist();
  const q = useProfile(personId, lens);
  // A hat lens returns the hat's own rows; the all-hats rows still govern
  // every key the hat leaves unset (same query as the 'all' lens: no extra
  // request when lens is 'all').
  const allQ = useProfile(personId, "all");
  const base = lens === "all" ? undefined : allQ.data;
  const write = useProfileWrite(personId, lens);

  const lensOptions = useMemo(
    () => [
      { value: "all", label: "All hats" },
      ...hats.map((h) => ({ value: h.id, label: `${hatText(h)}${h.status === "past" ? " (past)" : ""}` })),
    ],
    [hats],
  );

  const labelOf = useMemo(() => (key: string) => keyLabel(key, metaQ.data), [metaQ.data]);

  type Body = Omit<ProfileWrite, "lens">;
  /** A write refused by source ranking (409), waiting for the owner's two-step confirm. */
  const [conflict, setConflict] = useState<{ body: Body; message: string; conflicts: SourceConflict[] } | null>(null);
  const conflictRef = useRef<HTMLDivElement>(null);
  useEffect(() => conflictRef.current?.scrollIntoView?.({ block: "nearest" }), [conflict]);

  const failFor = (body: Body) => (e: unknown) => {
    if (e instanceof ApiError && e.status === 409 && !body.override) {
      setConflict({ body, message: errorText(e), conflicts: sourceConflicts(e.details) });
      return;
    }
    toast.error(`Profile not saved — ${errorText(e)}`);
  };

  /* Each PUT answers with the whole profile, and two quick clicks on two rows
     can answer out of order — the older answer would then hide the newer
     value. So once the last click in flight settles, the lens is re-read. */
  const queryClient = useQueryClient();
  const inFlight = useRef(0);
  const setSliders = (sliders: Record<string, number | null>, extra: Partial<Body> = {}) => {
    const body: Body = { source, sliders, ...extra };
    setPending((p) => ({ ...p, ...sliders }));
    inFlight.current += 1;
    // mutateAsync, not mutate's callbacks: those fire for the LAST call only.
    void write
      .mutateAsync(body)
      .catch(failFor(body))
      .finally(() => {
        setPending((p) => {
          const next = { ...p };
          for (const k of Object.keys(sliders)) delete next[k];
          return next;
        });
        inFlight.current -= 1;
        if (inFlight.current === 0) void queryClient.invalidateQueries({ queryKey: profileKey(personId, lens) });
      });
  };

  const send = (body: Body) => void write.mutateAsync(body).catch(failFor(body));

  const setPractical = <K extends PracticalKey>(key: K, value: PracticalStored<K> | null) =>
    send({ source, practical: { [key]: value } });

  // Access needs are self-stated only: always written as `stated`, with consent.
  const setAccess = (value: AccessNeedsValue | null | typeof NONE_FOR_HAT) =>
    send({ source: "stated", practical: { access_needs: value } });

  /** The owner confirmed: resend the refused write with override, the same way it was first sent. */
  const replace = () => {
    if (!conflict) return;
    const { body } = conflict;
    setConflict(null);
    if (body.sliders) setSliders(body.sliders, { ...body, override: true });
    else send({ ...body, override: true });
  };

  if (metaQ.isLoading) return <Loading label="Loading the profile…" />;
  if (metaQ.isError) {
    return routeMissing(metaQ.error) ? (
      <p role="status" className="rounded-md border border-dashed border-border px-3 py-4 text-center text-2xs text-fg-muted">
        Profile v2 is not available on this server yet. The other tabs work without it.
      </p>
    ) : (
      <ErrorBox what="the profile settings" error={metaQ.error} onRetry={() => metaQ.refetch()} />
    );
  }
  const meta = metaQ.data!;
  // Where the role chips come from, as the server read it: the hat whose
  // class decides this lens is the one "Change" sets (review m4).
  const from = q.data?.suggestion_from;
  const suggestionHat = hats.find((h) => h.id === from?.hat_id) ?? null;

  return (
    <div className="flex flex-col gap-4" data-testid="profile-tab">
      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Button size="xs" variant="outline" aria-expanded={asking} onClick={() => setAsking((a) => !a)}>
            <Send className="h-3 w-3" />
            Ask them to fill it
          </Button>
          <Button size="xs" variant="ghost" onClick={() => setImporting(true)}>
            <FileInput className="h-3 w-3" />
            Import answers
          </Button>
          <Button ref={coImportSourceRef} size="xs" variant="ghost" onClick={() => setImportingSource(true)}>
            <FileText className="h-3 w-3" />
            {IMPORT_WORDS.open}
          </Button>
        </div>
        {asking && (
          <SelfformSend
            target={{ kind: "person", personId, personName, scope }}
            onDone={() => setAsking(false)}
          />
        )}
        <ImportAnswersDialog
          open={importing}
          onOpenChange={setImporting}
          personId={personId}
          personName={personName}
        />
        <ImportSourceDialog
          open={importingSource}
          onOpenChange={setImportingSource}
          personId={personId}
          personName={personName}
          lens={lens}
          lensLabel={lensOptions.find((o) => o.value === lens)?.label ?? lens}
        />
      </div>

      <div className="grid gap-2 @lg:grid-cols-2">
        <Field label="Applies to">
          <Choice
            value={lens}
            onChange={(v) => {
              setConflict(null);
              setLens(v || "all");
            }}
            options={lensOptions}
            ariaLabel="Applies to"
          />
        </Field>
        <Field label="Edits saved as">
          <Choice
            value={source}
            onChange={(v) => setSource((v || "your_view") as EditSource)}
            options={EDIT_SOURCES.map((s) => ({ value: s, label: EDIT_SOURCE_LABEL[s] }))}
            ariaLabel="Edits saved as"
          />
        </Field>
      </div>

      {conflict && (
        <div
          ref={conflictRef}
          role="alert"
          className="flex flex-col gap-2 rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-xs"
          data-testid="source-conflict"
        >
          <p className="text-fg">
            <span className="font-medium">Not saved — a value with a stronger source is stored.</span>{" "}
            <span className="text-fg-muted">{conflict.message}</span>
          </p>
          {conflict.conflicts.length > 0 && (
            <ul className="text-2xs text-fg-muted" aria-label="Stored values">
              {conflict.conflicts.map((c) => (
                <li key={`${c.lens}-${c.key}`}>
                  {labelOf(c.key)} — {SOURCE_LABEL[c.existing_source] ?? c.existing_source}
                  {c.existing_writer ? ` (${c.existing_writer})` : ""}
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <Button size="xs" variant="ghost" onClick={() => setConflict(null)}>
              Keep what is stored
            </Button>
            <ArmButton
              label={replaceLabel(conflict.conflicts)}
              armedLabel="Replace it — click again"
              onConfirm={replace}
              resetKey={conflict}
            />
          </div>
        </div>
      )}

      {q.isLoading ? (
        <Loading label="Loading the profile…" />
      ) : q.isError || !q.data ? (
        <ErrorBox what="the profile" error={q.error} onRetry={() => q.refetch()} />
      ) : (
        <>
          {from && (
            <p className="flex flex-wrap items-center gap-1 text-2xs text-fg-muted" data-testid="suggestions-from">
              <span>{suggestionsFromText(from, suggestionHat)}</span>
              {suggestionHat && (
                <>
                  <span aria-hidden>·</span>
                  <Button
                    ref={coRoleClassRef}
                    size="xs"
                    variant="ghost"
                    aria-label={ROLE_CLASS_WORDS.changeLabel}
                    onClick={() => setPickingRole(true)}
                  >
                    {ROLE_CLASS_WORDS.change}
                  </Button>
                </>
              )}
            </p>
          )}
          {suggestionHat && (
            <RoleClassDialog
              open={pickingRole}
              onOpenChange={setPickingRole}
              personId={personId}
              hat={suggestionHat}
              labelOf={labelOf}
            />
          )}
          {meta.groups.map((g) => {
            const n = setCount(q.data, g.sliders);
            return (
              <section key={g.key} className="flex flex-col gap-2" aria-label={g.label}>
                <div className="flex items-center gap-2">
                  <h3 className="text-xs font-semibold text-fg">{g.label}</h3>
                  <span className="text-2xs text-fg-subtle">
                    {n} of {g.sliders.length} set{lens === "all" ? "" : " for this hat"}
                  </span>
                  <span className="flex-1" />
                  {n === 0 ? (
                    <Button size="xs" variant="ghost" disabled aria-label={`Clear ${g.label} — nothing set`}>
                      <Eraser className="h-3 w-3" />
                      Clear
                    </Button>
                  ) : (
                    <ArmButton
                      label="Clear"
                      armedLabel={`Clear all ${g.label} — click again`}
                      title={`Back to unset: the rules for everyone apply to ${g.label}`}
                      icon={<Eraser className="h-3 w-3" />}
                      resetKey={`${personId}|${lens}`}
                      onConfirm={() => setSliders(clearGroup(g.sliders))}
                    />
                  )}
                </div>
                <div className="flex flex-col gap-2">
                  {g.sliders.map((s) => {
                    const state = sliderState(q.data, s.key);
                    const value = s.key in pending ? pending[s.key]! : state.value;
                    const inherited = base ? sliderState(base, s.key).value : null;
                    return (
                      <SliderRow
                        key={s.key}
                        meta={s}
                        state={state}
                        active={isActive(s, allowQ.data, value ?? inherited)}
                        measured={isActive(s, allowQ.data, null)}
                        standing={poleStanding(s.key, allowQ.data, value ?? inherited)}
                        pendingValue={s.key in pending ? pending[s.key] : undefined}
                        saving={s.key in pending}
                        inherited={inherited}
                        onSet={(v) => setSliders({ [s.key]: v })}
                      />
                    );
                  })}
                </div>
              </section>
            );
          })}

          <section className="flex flex-col gap-2" aria-label="Practical">
            <h3 className="text-xs font-semibold text-fg">Practical</h3>
            <PracticalPanel
              practical={q.data.practical}
              inherited={base?.practical}
              hatLens={lens !== "all"}
              knowledge={q.data.knowledge}
              meta={meta}
              source={source}
              saving={write.isPending}
              write={setPractical}
              writeAccess={setAccess}
              personName={personName}
              resetKey={`${personId}|${lens}`}
            />
          </section>

          <section className="flex flex-col gap-2" aria-label="Effective">
            <h3 className="text-xs font-semibold text-fg">Effective</h3>
            <p className="text-2xs text-fg-muted">
              What the translator receives for {lens === "all" ? "every hat" : "this hat"} — ranked, at most 6 slider
              instructions; access, language, address form and length are extra.
            </p>
            <EffectivePanel effective={q.data.effective} labelOf={labelOf} />
          </section>
        </>
      )}
    </div>
  );
}
