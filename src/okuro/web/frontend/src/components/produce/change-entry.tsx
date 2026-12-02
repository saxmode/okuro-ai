// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · the ONE "Change" entry of a Made result (owner decision C,
//   2026-10-18). Closed it is one button; open it asks "What should change?"
//   and offers the ways the result has (`change_ways` from /api/made):
//   "Change it" — the note worked into the words, same seed, close but not
//   identical — and "Edit this" only where an Edit is live for its kind. Each
//   way shows its plain sentence from the server. Started, the request joins
//   Make's line and the caller shows Before · After: the result next to the
//   new one as it waits, works and lands (the one lightbox, 0299d57f).
//   Used by the Made card (made-tab ItemCard) and a result in chat.
//   Model shelf M2 (owner decision 8e360ef3, place 3): where the caller can
//   open a compare group (`onCompared`: the Made card), the entry also offers
//   "Try other models" when the item's Module has another READY model — the
//   model chips over its models WITHOUT the item's own, the chips' ask-first
//   card (POST /api/make/estimate `from_asset`: count, each model's time with
//   its load, the paid routes; nothing is queued before the yes), and the yes
//   POST /api/make/from/{id}?action=compare: one new compare group, the item
//   itself first.
//   Model shelf M4 (owner decision 8e360ef3 (1), server M5): the FORMAT ROW —
//   the result's Module's own formats (GET /api/make/from/{id}/formats), one
//   button per other value, "Re-make as <label>" (the same words and seed, a
//   new result: POST ?action=change {format[, note]}); the label is the
//   server's when it sends one, else the raw value (never built here). "Keep
//   the picture, extend it" shows ONLY while the server says
//   extend_available (POST ?action=extend {format}).
//   Where its opener is a Dock's ("Change…" in the Made lightbox's line, element mode
//   Q4) the host holds `open` and asks useChangeOffered whether the result has a way.
// index: ChangeEntry | useChangeOffered | FormatRow | TryOtherModels | BeforeAfterCells | BeforeAfterLightbox | WAY_LABEL
// AGENT_HEADER_END -->
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import {
  makeApi, type AbilityId, type ChangeAction, type CompareAnswer, type FormatScalar, type FormatsAnswer, type MadeItem,
  type MakeJob, type MakeModel,
} from "@/lib/make-api";
import { activeModels, chipModels, otherModels, toggled, tryCount } from "@/lib/model-chips";
import { extendLabel, formatOptions, remakeLabel } from "@/lib/model-shelf";
import { kindNouns } from "@/lib/make-words";
import { RunCell } from "./better";
import { CompareLightbox, LightboxCell } from "./compare-lightbox";
import { trackMakeJob } from "./make-watch";
import { CompareConfirm, ModelChips } from "./model-chips";

/** What "Try other models" does, in plain words. */
const TRY_SAYS = "The same words, settings and seed on other models, side by side with "
  + "this one.";

export const WAY_LABEL: Record<ChangeAction, string> = {
  change: "Change it",
  edit: "Edit this",
};

/** A change that was started: the job making the new one and the note. */
export interface StartedChange {
  of: string;
  jobId: string;
  note: string;
  action: ChangeAction;
  /** what was started, when it is not the way's own name ("Re-make as portrait") */
  label?: string;
  /** the server's sentence for it */
  says?: string;
}

/** What the Change entry offers this result: its ways, the other READY models (with
 *  `withTry`), its Module's other formats — `offered` when there is any. The queries are
 *  the entry's own (one cache). */
export function useChangeOffered(item: MadeItem | null | undefined, withTry: boolean) {
  const ways = item?.change_ways ?? [];
  // the Module's READY models — the Make page's own read (and cache)
  const canTry = !!item && withTry && item.has_recipe;
  const stateQ = useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, enabled: canTry });
  const others = canTry && item
    ? otherModels(chipModels(stateQ.data?.abilities.find((a) => a.id === item.ability)), item)
    : [];
  // the Module's own formats (model shelf M5): asked once the card shows
  const formatsQ = useQuery({
    queryKey: ["make", "formats", item?.id],
    queryFn: () => makeApi.formats(item!.id),
    enabled: !!item && item.has_recipe && !!item.ability,
    retry: false,
  });
  const hasFormats = (formatsQ.data?.formats ?? []).some((f) => formatOptions(f).length > 0);
  return { ways, others, formatsQ, hasFormats, offered: ways.length > 0 || others.length > 0 || hasFormats };
}

export function ChangeEntry({
  item,
  onStarted,
  onCompared,
  startOpen = false,
  onClose,
  open: held,
  onOpenChange,
}: {
  item: MadeItem;
  onStarted?: (started: StartedChange, job: MakeJob) => void;
  /** "Try other models" started (model shelf M2): its jobs and its new
   *  compare group. Without it the entry offers no try (a result in chat). */
  onCompared?: (answer: CompareAnswer) => void;
  /** Opened by a Dock's Change (a result in chat, element mode 2026-11-27): it starts open, and
   *  `onClose` runs whenever it closes (Not now, or a change started) — the caller then removes it. */
  startOpen?: boolean;
  onClose?: () => void;
  /** held by the host whose opener is the Dock's (Made): closed = nothing drawn here */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  const qc = useQueryClient();
  // both callers, one rule: a held `open` wins; else it is this entry's own, starting at `startOpen`
  const [own, setOwn] = useState(startOpen);
  const open = held ?? own;
  const setOpen = (o: boolean) => {
    if (onOpenChange) onOpenChange(o);
    else setOwn(o);
    if (!o) onClose?.();
  };
  const [trying, setTrying] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<ChangeAction | null>(null);
  const { ways, others, formatsQ, hasFormats, offered } = useChangeOffered(item, !!onCompared);
  if (!offered) return null;

  async function start(action: ChangeAction) {
    const text = note.trim();
    if (!text) return;
    setBusy(action);
    try {
      const job = await makeApi.fromItem(item.id, action, text);
      trackMakeJob(job);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      toast("Added to your requests");
      setOpen(false);
      setNote("");
      onStarted?.({ of: item.id, jobId: job.id, note: text, action }, job);
    } catch (e) {
      toastError("Could not start this", e);
    } finally {
      setBusy(null);
    }
  }

  if (!open) {
    if (held !== undefined) return null;
    return (
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        Change…
      </Button>
    );
  }
  if (trying && onCompared && others.length) {
    return (
      <TryOtherModels item={item} models={others} onNotNow={() => setTrying(false)}
        onStarted={(answer) => {
          setTrying(false);
          setOpen(false);
          onCompared(answer);
        }} />
    );
  }
  return (
    <div className="w-full space-y-2" role="group" aria-label="Change this one">
      {ways.length > 0 && (
        <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} rows={2}
          autoFocus placeholder="What should change?" aria-label="What should change"
          className="w-full resize-y rounded-md border border-border-subtle bg-surface-elevated px-2 py-1 text-xs text-fg placeholder:text-fg-subtle focus:outline-none focus:ring-1 focus:ring-border" />
      )}
      <ul className="space-y-1.5">
        {ways.map((w) => (
          <li key={w.action} className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={!note.trim() || !!busy} onClick={() => void start(w.action)}>
              {busy === w.action ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
              {WAY_LABEL[w.action]}
            </Button>
            <span className="min-w-0 flex-1 text-xs text-fg-muted">{w.says}</span>
          </li>
        ))}
        {others.length > 0 && (
          <li className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="outline" disabled={!!busy} onClick={() => setTrying(true)}>
              Try other models
            </Button>
            <span className="min-w-0 flex-1 text-xs text-fg-muted">{TRY_SAYS}</span>
          </li>
        )}
      </ul>
      {formatsQ.data && hasFormats && (
        <FormatRow item={item} formats={formatsQ.data} note={note.trim()} disabled={!!busy}
          onStarted={(started, job) => {
            setOpen(false);
            setNote("");
            onStarted?.(started, job);
          }} />
      )}
      <Button variant="ghost" size="sm" onClick={() => { setOpen(false); setNote(""); }}>
        Not now
      </Button>
    </div>
  );
}

/**
 * The format row: one button per other value of each of the Module's own
 * formats — "Re-make as <label>" (a new result from the same words and the
 * same seed; its content re-flows). "Keep the picture, extend it" only while
 * the server says a live Module can.
 */
export function FormatRow({
  item,
  formats,
  note,
  disabled,
  onStarted,
}: {
  item: MadeItem;
  formats: FormatsAnswer;
  /** the note in the box, sent with a re-make when there is one */
  note: string;
  disabled: boolean;
  onStarted: (started: StartedChange, job: MakeJob) => void;
}) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const extendable = formats.extend_available && formats.extend ? new Set(formats.extend.formats) : null;

  async function start(key: string, label: string, run: () => Promise<MakeJob>, fallback: string) {
    setBusy(key);
    try {
      const job = await run();
      trackMakeJob(job);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      toast("Added to your requests");
      onStarted({ of: item.id, jobId: job.id, note, action: "change", label, says: job.says ?? fallback }, job);
    } catch (e) {
      toastError("Could not start this", e);
    } finally {
      setBusy(null);
    }
  }

  const rows = formats.formats.map((f) => ({
    f, options: formatOptions(f).filter((o) => String(o.value) !== String(f.current ?? "")),
  })).filter((r) => r.options.length > 0);
  return (
    <div className="space-y-2" role="group" aria-label="Another format" data-slot="format-row">
      {formats.remake ? (
        <p className="text-xs text-fg-muted">{formats.remake.says}</p>
      ) : formats.why ? (
        <p className="text-xs text-fg-subtle">{formats.why}</p>
      ) : null}
      {formats.remake && rows.map(({ f, options }) => (
        <div key={f.param} className="flex flex-wrap items-center gap-1.5" role="group"
          aria-label={`Re-make: ${f.label ?? f.param}`}>
          {options.map((o) => {
            const key = `remake:${f.param}:${String(o.value)}`;
            const label = remakeLabel(o.label);
            return (
              <Button key={key} size="sm" variant="outline" disabled={disabled || !!busy}
                onClick={() => void start(key, label,
                  () => makeApi.remake(item.id, { [f.param]: o.value as FormatScalar }, note || undefined),
                  formats.remake!.says)}>
                {busy === key ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
                {label}
              </Button>
            );
          })}
        </div>
      ))}
      {extendable && formats.extend && (
        <div className="space-y-1.5" role="group" aria-label="Keep the picture, extend it">
          <p className="text-xs text-fg-muted">
            <span className="font-medium text-fg">Keep the picture, extend it.</span> {formats.extend.says}
          </p>
          {rows.filter(({ f }) => extendable.has(f.param)).map(({ f, options }) => (
            <div key={f.param} className="flex flex-wrap items-center gap-1.5">
              {options.map((o) => {
                const key = `extend:${f.param}:${String(o.value)}`;
                const label = extendLabel(o.label);
                return (
                  <Button key={key} size="sm" variant="outline" disabled={disabled || !!busy}
                    onClick={() => void start(key, label,
                      () => makeApi.extend(item.id, { [f.param]: o.value as FormatScalar }),
                      formats.extend!.says)}>
                    {busy === key ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
                    {label}
                  </Button>
                );
              })}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * "Try other models": the chips over the Module's other models (any number
 * on), then the chips' ask-first card for exactly this try — nothing is
 * queued before its yes.
 */
export function TryOtherModels({
  item,
  models,
  onNotNow,
  onStarted,
}: {
  item: MadeItem;
  /** the Module's READY models without the item's own */
  models: readonly MakeModel[];
  onNotNow: () => void;
  onStarted: (answer: CompareAnswer) => void;
}) {
  const qc = useQueryClient();
  const [on, setOn] = useState<string[]>([]);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const picked = activeModels(models, on);
  const ids = picked.map((m) => m.id);
  const estQ = useQuery({
    queryKey: ["make", "estimate-try", item.id, ids],
    queryFn: () => makeApi.estimateMany({
      ability: item.ability as AbilityId, quality: item.quality === "best" ? "best" : "quick",
      from_asset: item.id, engines: ids,
    }),
    enabled: asking && ids.length > 0,
    retry: false,
  });
  const perMake = Number(estQ.data?.settings?.count) || 1;
  const noun = kindNouns(item.kind);
  const n = ids.length;

  async function yes() {
    setBusy(true);
    try {
      const answer = await makeApi.tryModels(item.id, ids);
      answer.jobs.forEach(trackMakeJob);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      toast("Added to your requests");
      onStarted(answer);
    } catch (e) {
      toastError("Could not start this", e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="w-full min-w-0 space-y-2" role="group" aria-label="Try other models">
      <p className="text-xs text-fg-muted">{TRY_SAYS}</p>
      <ModelChips models={models} on={on} onToggle={(id) => {
        setOn((o) => toggled(o, id));
        setAsking(false);
      }} />
      {asking && n > 0 ? (
        <CompareConfirm models={picked} estimate={estQ.data ?? null} loading={estQ.isFetching}
          error={estQ.error?.message ?? null} perMake={perMake} noun={noun} busy={busy}
          title={`Try this with ${n} other ${n === 1 ? "model" : "models"}?`}
          count={tryCount(n, perMake, noun)}
          yes={`Make with ${n} ${n === 1 ? "model" : "models"}`} blockOnError
          onYes={() => void yes()} onNotNow={() => setAsking(false)} />
      ) : (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={!n} onClick={() => setAsking(true)}>
            {n ? `Try ${n} ${n === 1 ? "model" : "models"}` : "Pick models to try"}
          </Button>
          <Button variant="ghost" size="sm" onClick={onNotNow}>Not now</Button>
        </div>
      )}
    </div>
  );
}

/** The two cells of Before · After: the result, and the new one as it comes. */
export function BeforeAfterCells({ item, jobId }: { item: MadeItem | null; jobId: string }) {
  return (
    <>
      <LightboxCell index={0} label="Before" item={item} waiting="Loading…" />
      <RunCell index={1} slot="After" jobId={jobId} />
    </>
  );
}

/** Before · After on its own (a result in chat). */
export function BeforeAfterLightbox({
  item,
  started,
  onClose,
}: {
  item: MadeItem;
  started: StartedChange;
  onClose: () => void;
}) {
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()}
      title={`Before · After · ${started.label ?? WAY_LABEL[started.action]}`}
      description={[started.says, started.note ? `Your note: ${started.note}` : ""].filter(Boolean).join(" ")}
      count={2}>
      <BeforeAfterCells item={item} jobId={started.jobId} />
    </CompareLightbox>
  );
}
