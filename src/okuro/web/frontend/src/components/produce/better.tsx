// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · "<Ability> can get better" and "Which is best for X?"
//   (flows 3 + 5, wireframes 5.4 + 5.5). The upgrade card in an ability's
//   detail ("Can get better" · plain reason · size · tested speed · Try side by
//   side · Later); side by side ('Same words, two engines: "<prompt>"', current
//   and new with their measured times, Keep current / Keep new · frees N GB,
//   the user's own past prompts); Compare (the same words on the top two or
//   three engines); thumbs up / down on a result; the "best for X" answer.
//   Engines are "current" / "new" / "engine 1" here — model names stay in the
//   folded Details. Side by side and Compare open in the lightbox
//   (compare-lightbox), over the page where the user clicked.
//   A note (free text) beside the thumbs: the owner's verdict in his own words
//   (R5) — read with the rating by a Recipe's verdicts. In a lightbox with its own
//   Dock (the Made card's Before · After) a cell's thumbs are the Dock's at the cell
//   (element mode); elsewhere they stay on the cell.
// index: UpgradeCard | SideBySide | CompareRuns | RunCell | useThumbs | thumbItems | Thumbs | NoteBox |
//   BestForCard | bestForQuestion
// AGENT_HEADER_END -->
import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, ThumbsDown, ThumbsUp } from "lucide-react";
import { Button } from "@/components/ui/button";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import {
  abilitiesApi,
  gbText,
  type BestForAnswer,
  type BetterOffer,
  type CompareRun,
} from "@/lib/abilities-api";
import { madeApi, makeApi, type AbilityId, type MadeItem } from "@/lib/make-api";
import { CompareLightbox, LightboxCell } from "./compare-lightbox";
import type { DockItem } from "@/components/ui/dock";
import { useDockElement } from "./produce-dock";

/** Wireframe 5.4 — the upgrade card in an ability's detail. */
export function UpgradeCard({
  ability,
  abilityName,
  offer,
}: {
  ability: AbilityId;
  abilityName: string;
  offer: BetterOffer;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const later = useMutation({
    mutationFn: () => abilitiesApi.betterLater(offer.id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["abilities"] }),
  });
  // Side by side opens over the page, not under the card (owner, 2026-10-03).
  const sideBySide = open ? (
    <SideBySide ability={ability} abilityName={abilityName} offer={offer}
      onDone={() => setOpen(false)} />
  ) : null;
  if (offer.later) {
    return (
      <p className="text-sm text-fg-muted">
        {abilityName} can get better.{" "}
        <button type="button" className="text-accent underline-offset-2 hover:underline"
          onClick={() => setOpen(true)}>
          Try side by side
        </button>
        {sideBySide}
      </p>
    );
  }
  return (
    <section className="space-y-3 rounded-md border border-accent bg-surface-elevated p-4"
      aria-label="Can get better">
      <p className="text-sm font-semibold text-fg">Can get better</p>
      <p className="text-sm text-fg-muted">{offer.text}</p>
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => setOpen(true)}>Try side by side</Button>
        <Button variant="outline" disabled={later.isPending} onClick={() => later.mutate()}>
          Later
        </Button>
      </div>
      {sideBySide}
    </section>
  );
}

/** Wireframe 5.5 — same words, two engines; keep one, the other is removed. */
export function SideBySide({
  ability,
  abilityName,
  offer,
  onDone,
}: {
  ability: AbilityId;
  abilityName: string;
  offer: BetterOffer;
  onDone: () => void;
}) {
  const qc = useQueryClient();
  const pastQ = useQuery({
    queryKey: ["abilities", "better", ability],
    queryFn: () => abilitiesApi.better(ability),
  });
  const past = pastQ.data?.past_prompts ?? [];
  const [words, setWords] = useState("");
  const [runs, setRuns] = useState<CompareRun | null>(null);
  const run = useMutation({
    mutationFn: (w: string) => abilitiesApi.compareBetter(ability, w),
    onSuccess: (r) => setRuns(r),
    onError: (e: unknown) => toastError("Could not start this", e),
  });
  const decide = useMutation({
    mutationFn: (keep: "current" | "new") => abilitiesApi.decide(offer.id, keep),
    onSuccess: (r) => {
      toast.success(
        r.keep === "new" ? `The new engine is ${abilityName}'s engine now` : "Kept the current engine",
        { description: r.frees_gb ? `The other one is removed · frees ${gbText(r.frees_gb)}` : "The other one is removed." },
      );
      void qc.invalidateQueries({ queryKey: ["abilities"] });
      void qc.invalidateQueries({ queryKey: ["make", "state"] });
      onDone();
    },
    onError: (e: unknown) => toastError("Nothing changed", e),
  });
  const start = (w: string) => {
    if (!w.trim()) return;
    setWords(w.trim());
    run.mutate(w.trim());
  };
  const top = (
    <div className="space-y-2">
      <p className="text-sm text-fg">Try three of your own past prompts.</p>
      {past.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {past.map((p) => (
            <Button key={p} variant="outline" size="sm" disabled={run.isPending}
              onClick={() => start(p)} title={p}>
              <span className="max-w-56 truncate">{p}</span>
            </Button>
          ))}
        </div>
      )}
      <PromptBox onRun={start} busy={run.isPending} placeholder="Or your own words…" label="Run both" />
    </div>
  );
  // Compact: the decision and its consequence on as few lines as fit, so
  // the pictures keep the height.
  const footer = runs ? (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Button variant="outline" size="sm" disabled={decide.isPending} onClick={() => decide.mutate("current")}>
        Keep current
      </Button>
      <Button size="sm" disabled={decide.isPending} onClick={() => decide.mutate("new")}>
        {decide.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
        Keep new{offer.frees_gb ? ` · frees ${gbText(offer.frees_gb)}` : ""}
      </Button>
      <p className="text-xs text-fg-muted">
        Try three of your own past prompts. Whichever you keep becomes {abilityName}’s engine;
        the other is removed.
      </p>
      <p className="text-xs text-fg-subtle">
        This is also the answer to “which model is best for X”: run it on your own work and look.
      </p>
    </div>
  ) : null;
  return (
    <CompareRuns
      runs={runs}
      title={runs ? `Same words, two engines: “${words}”` : `${abilityName} · side by side`}
      top={top}
      footer={footer}
      onClose={onDone}
    />
  );
}

function PromptBox({ onRun, busy, placeholder, label }: {
  onRun: (w: string) => void; busy: boolean; placeholder: string; label: string;
}) {
  const [w, setW] = useState("");
  return (
    <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); onRun(w); }}>
      <input value={w} onChange={(e) => setW(e.target.value)} placeholder={placeholder}
        aria-label={placeholder}
        className="min-w-0 flex-1 rounded-md border border-border-subtle bg-surface-elevated px-3 py-1.5 text-sm text-fg placeholder:text-fg-subtle focus:outline-none focus:ring-1 focus:ring-border" />
      <Button type="submit" variant="outline" size="sm" disabled={busy || !w.trim()}>
        {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
        {label}
      </Button>
    </form>
  );
}

/**
 * The runs of one comparison, side by side in the lightbox, each with its
 * measured time. `runs` null = nothing run yet: only `top` (what to run) shows.
 */
export function CompareRuns({
  runs,
  title,
  top,
  footer,
  onClose,
}: {
  runs: CompareRun | null;
  title: string;
  top?: ReactNode;
  footer?: ReactNode;
  onClose: () => void;
}) {
  const jobs = runs?.jobs ?? [];
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()} title={title}
      count={jobs.length} top={top} footer={footer}>
      {jobs.map((j, i) => (
        <RunCell key={j.job_id} index={i} slot={j.slot} jobId={j.job_id} />
      ))}
    </CompareLightbox>
  );
}

function secs(s: number | null | undefined): string {
  if (s == null) return "";
  return s < 90 ? `${Math.round(s)} s` : `${Math.round(s / 60)} min`;
}

/** One engine's run: waits, works, then shows its result with thumbs. Also
 *  the "After" of a Made card's Before · After (change-entry). */
export function RunCell({ index, slot, jobId }: { index: number; slot: string; jobId: string }) {
  const jobQ = useQuery({
    queryKey: ["make", "job", jobId],
    queryFn: () => makeApi.job(jobId),
    refetchInterval: (q) => {
      const st = q.state.data?.state;
      return st === "done" || st === "failed" || st === "cancelled" ? false : 2000;
    },
  });
  const job = jobQ.data;
  const assetId = job?.asset_ids?.[0];
  const itemQ = useQuery({
    queryKey: ["made", "item", assetId],
    queryFn: () => madeApi.get(assetId as string),
    enabled: !!assetId,
  });
  const it = itemQ.data;
  const head = job?.state === "done" ? `${slot} · ${secs(job.wall_s)}` : slot;
  const failed = job?.state === "failed" ? "Could not finish this one"
    : job?.state === "cancelled" ? "Cancelled" : undefined;
  const waiting = job?.state === "running" ? job.message
    : job?.ahead ? `Waits · ${job.ahead} ahead` : "Waits in line";
  const done = job?.state === "done" && it ? it : null;
  const thumbs = useThumbs(done);
  // in a lightbox with its own Dock the thumbs are the Dock's at this cell
  // a named group (LightboxCell's own role): the cell holds a picture or a player with its own controls
  const element = useDockElement(`cell:${jobId}`, thumbs.can ? { items: thumbItems(thumbs) } : null, { shape: "group", label: head });
  const docked = Object.keys(element).length > 0;
  return (
    <LightboxCell index={index} label={head} item={done} element={element}
      waiting={waiting} failed={failed}
      actions={done && !docked ? <Thumbs item={done} /> : undefined} />
  );
}

/** One result's thumbs: its rating now, a press (the same again clears it), whether it may be rated. */
export function useThumbs(item: MadeItem | null | undefined) {
  const qc = useQueryClient();
  const [own, setOwn] = useState<{ id: string; rating: number | null } | null>(null);
  const rating = own && item && own.id === item.id ? own.rating : item?.rating ?? null;
  const rate = useMutation({
    mutationFn: (v: { id: string; value: number }) => madeApi.rate(v.id, v.value),
    onSuccess: (r, v) => {
      setOwn({ id: v.id, rating: r.rating });
      void qc.invalidateQueries({ queryKey: ["made", "item", v.id] });
    },
    onError: (e: unknown) => toastError("Not saved", e),
  });
  const set = (v: number) => { if (item) rate.mutate({ id: item.id, value: rating === v ? 0 : v }); };
  return { can: !!item?.can_rate, rating, set, pending: rate.isPending };
}

/** The thumbs as Dock items: I like this · I do not like this (the chosen one ringed). */
export function thumbItems(t: ReturnType<typeof useThumbs>, member?: string): DockItem[] {
  return [
    { id: "thumb:up", icon: ThumbsUp, member, active: t.rating === 1, disabled: t.pending, label: "I like this", onSelect: () => t.set(1) },
    { id: "thumb:down", icon: ThumbsDown, member, active: t.rating === -1, disabled: t.pending, label: "I do not like this",
      onSelect: () => t.set(-1) },
  ];
}

/** Thumbs up / down on one result — what the user likes teaches Auto (bounded). */
export function Thumbs({ item }: { item: MadeItem }) {
  const { can, rating, set, pending } = useThumbs(item);
  if (!can) return null;
  return (
    <div className="flex items-center gap-1" role="group" aria-label="Do you like it?">
      <Button variant={rating === 1 ? "default" : "ghost"} size="xs" aria-pressed={rating === 1}
        aria-label="I like this" onClick={() => set(1)} disabled={pending}>
        <ThumbsUp aria-hidden="true" />
      </Button>
      <Button variant={rating === -1 ? "default" : "ghost"} size="xs" aria-pressed={rating === -1}
        aria-label="I do not like this" onClick={() => set(-1)} disabled={pending}>
        <ThumbsDown aria-hidden="true" />
      </Button>
    </div>
  );
}

/**
 * A short note on one result, in the owner's words ("halo on the ears").
 * Saved on the result (Enter or Save); empty clears it. With the thumbs it is
 * the verdict a Recipe test reads.
 */
export function NoteBox({ id, initial, compact }: { id: string; initial?: string | null; compact?: boolean }) {
  const qc = useQueryClient();
  const [saved, setSaved] = useState(initial ?? "");
  const [text, setText] = useState(initial ?? "");
  const save = useMutation({
    mutationFn: (t: string) => madeApi.comment(id, t),
    onSuccess: (r) => {
      setSaved(r.comment ?? "");
      setText(r.comment ?? "");
      void qc.invalidateQueries({ queryKey: ["made", "item", id] });
      void qc.invalidateQueries({ queryKey: ["recipes", "verdicts"] });
    },
    onError: (e: unknown) => toastError("Note not saved", e),
  });
  const dirty = text.trim() !== saved.trim();
  return (
    <form className={compact ? "flex min-w-0 flex-1 items-center gap-1" : "flex min-w-0 flex-wrap items-center gap-1"}
      onSubmit={(e) => { e.preventDefault(); if (dirty) save.mutate(text); }}>
      <input value={text} onChange={(e) => setText(e.target.value)} maxLength={2000}
        placeholder="Your note…" aria-label="Your note on this one"
        className="min-w-0 flex-1 rounded-md border border-border-subtle bg-surface-elevated px-2 py-1 text-xs text-fg placeholder:text-fg-subtle focus:outline-none focus:ring-1 focus:ring-border" />
      <Button type="submit" variant="outline" size="xs" disabled={!dirty || save.isPending}>
        {save.isPending ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
        {dirty || !saved ? "Save" : "Saved"}
      </Button>
    </form>
  );
}

/** "What is best for logos?" — a question, not something to make. */
export function bestForQuestion(words: string): boolean {
  return /^\s*(what|which)(['’]s| is| one is| engine is| model is)?\s+(the\s+)?best\b.*\b(for|at)\b/i.test(words);
}

/** Flow 5 — the answer: the engine okuro would use, why, its measured speed; Compare. */
export function BestForCard({ question, onClose }: { question: string; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["abilities", "best-for", question],
    queryFn: () => abilitiesApi.bestFor(question),
  });
  const [runs, setRuns] = useState<CompareRun | null>(null);
  const ans: BestForAnswer | undefined = q.data;
  const pastQ = useQuery({
    queryKey: ["abilities", "better", ans?.ability],
    queryFn: () => abilitiesApi.better(ans!.ability),
    enabled: !!ans?.ability,
  });
  const compare = useMutation({
    mutationFn: (w: string) => abilitiesApi.compare(ans!.ability, w, ans!.compare),
    onSuccess: (r) => setRuns(r),
    onError: (e: unknown) => toastError("Could not start this", e),
  });
  if (!ans) {
    return <div className="h-20 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />;
  }
  const past = pastQ.data?.past_prompts ?? [];
  const n = ans.compare.length;
  return (
    <section className="space-y-3 rounded-md border border-border-subtle bg-surface-elevated p-4"
      aria-label="Best for this">
      <div className="flex items-start justify-between gap-3">
        <p className="text-sm text-fg">{ans.answer}</p>
        <Button variant="ghost" size="xs" onClick={onClose} aria-label="Close">✕</Button>
      </div>
      <p className="text-xs text-fg-subtle">
        From what each engine is made for, okuro’s own test on this computer, and your thumbs on
        past results.
      </p>
      {n >= 2 && !runs && (
        <div className="space-y-2">
          <p className="text-sm text-fg-muted">
            Compare runs the same words on the top {n === 3 ? "three" : "two"} engines.
          </p>
          <div className="flex flex-wrap gap-2">
            {past.slice(0, 3).map((p) => (
              <Button key={p} variant="outline" size="sm" disabled={compare.isPending}
                onClick={() => compare.mutate(p)} title={p}>
                Compare · <span className="max-w-48 truncate">{p}</span>
              </Button>
            ))}
          </div>
          <PromptBox onRun={(w) => compare.mutate(w)} busy={compare.isPending}
            placeholder="Words to compare…" label="Compare" />
        </div>
      )}
      {runs && (
        <CompareRuns
          runs={runs}
          title={`Same words, ${runs.jobs.length === 3 ? "three" : "two"} engines: “${runs.words}”`}
          onClose={() => setRuns(null)}
        />
      )}
    </section>
  );
}
