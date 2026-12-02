// <!-- AGENT_HEADER
// role: code
// purpose: MAKE VIEWS (lib/make-views-api, server media/views): one button that
//   opens a small panel and makes a SET of views of one picture — front,
//   half-right, right, back, left, half-left ticked by default — of the same
//   person with the same model. Two places, one component:
//   - Studio, on a kept person (the cast editor): "Make views…" — the kept
//     thing's main picture; the finished views join it with their labels.
//   - Made, on a picture: "Make views of this person…" — asks a name, KEEPS the
//     picture first (Keep for every shot…), then makes the views into it.
//   Before anything runs the panel says which model makes the views and why
//   (the server's plan: the picture's own model, else Edit's quick choice), how
//   (each view from this picture, or each view also seeing the front and the
//   view before), what a side's name means (the person's own right), and the
//   words every view keeps (editable). Started, it shows one row per view: in
//   line, making, done (its picture), could not make it — and, for a chain, the
//   views still to come; under each finished view of a kept person, okuro's
//   same-person answer (Character I, studio-identity ViewSamePerson). Each place
//   is ONE co-presence target; its controls are members.
// index: MakeViews | ViewProgress | ViewThumb | STATE_WORDS
// AGENT_HEADER_END -->
import { useEffect, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2, Rotate3d, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { madeApi, type MadeItem } from "@/lib/make-api";
import { castKey } from "@/lib/studio-cast-api";
import { scopedRead } from "@/lib/studio-flows-api";
import { whyNot } from "@/lib/studio-reader-api";
import {
  VIEW_DONE, viewsApi, viewsKey, type ViewRow, type ViewsStart,
} from "@/lib/make-views-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { MadeThumb } from "./made-thumb";
import { ViewSamePerson } from "./studio/studio-identity";

/** What a view's state says, in plain words. */
export const STATE_WORDS: Record<ViewRow["state"], string> = {
  waiting: "In line",
  running: "Making…",
  done: "Done",
  failed: "Could not make it",
  cancelled: "Cancelled",
  next: "Waits for the view before",
  stopped: "Not made — a view before it did not finish",
};

function ViewThumb({ asset, label }: { asset: string; label: string }) {
  const item = useQuery({ queryKey: ["made", "item", asset], queryFn: () => madeApi.get(asset), retry: false });
  if (!item.data) {
    return <div aria-label={label} className="aspect-square w-full rounded-md border border-border-subtle bg-surface-subtle" />;
  }
  return <MadeThumb item={item.data as MadeItem} px={96} />;
}

/** One row per view of a started set, followed until every view ended. */
function ViewProgress({ started, scope, kept }: { started: ViewsStart; scope: string; kept: string | null }) {
  const qc = useQueryClient();
  const { set, since, total } = started.views;
  const status = useQuery({
    queryKey: viewsKey.status(scope, set),
    queryFn: () => scopedRead(() => viewsApi.status(set, since), "the views"),
    refetchInterval: (q) => {
      const rows = q.state.data?.views;
      return rows && rows.every((r) => VIEW_DONE.has(r.state)) ? false : 1500;
    },
  });
  const rows = status.data?.views ?? [];
  const ended = rows.length > 0 && rows.every((r) => VIEW_DONE.has(r.state));
  const made = rows.filter((r) => r.state === "done").length;
  useEffect(() => {
    if (!ended) return;
    // the kept thing has new views; Made has new pictures
    void qc.invalidateQueries({ queryKey: castKey.list(scope) });
    void qc.invalidateQueries({ queryKey: ["made"] });
  }, [ended, qc, scope]);
  return (
    <div className="space-y-1" role="status" aria-label="Views being made">
      {status.isError && <p className="text-warning" role="alert">{whyNot(status.error, "okuro could not read the views.")}</p>}
      <ul className="nowheel flex gap-1 overflow-x-auto" aria-label="Views">
        {(rows.length ? rows : started.jobs.map((j, i) => ({
          index: i, side: 0, label: j.views?.label ?? "", state: "waiting" as const,
          job: j.id, asset: null, pct: null, message: null, error: null,
        }))).map((r) => (
          <li key={r.index} className="w-16 shrink-0" aria-label={`${r.label}: ${STATE_WORDS[r.state]}`}>
            {r.asset ? <ViewThumb asset={r.asset} label={r.label} /> : (
              <div className="flex aspect-square w-full items-center justify-center rounded-md border border-border-subtle bg-surface-subtle text-fg-subtle">
                {r.state === "running" ? <Loader2 className="size-4 animate-spin" /> : null}
              </div>
            )}
            <span className="block truncate text-fg">{r.label}</span>
            <span className="block truncate text-fg-muted" title={r.error ?? r.message ?? undefined}>
              {r.state === "running" && r.pct != null ? `${r.pct}%` : STATE_WORDS[r.state]}
            </span>
            {kept && r.state === "done" && r.asset && <ViewSamePerson castId={kept} asset={r.asset} />}
          </li>
        ))}
      </ul>
      {ended && (
        <p className="text-fg-muted">
          {made} of {total} view{total === 1 ? "" : "s"} made — they are in Made
          {kept ? ", and in the kept person's views. Drop the ones you do not want there." : "."}
        </p>
      )}
    </div>
  );
}

/** "Make views…": a set of views of one picture, with one model. ``cast`` = a
 *  kept thing (its main picture); ``asset`` = a Made picture (kept first, by
 *  the name asked here). ``scope`` = the page's isolation scope. */
export function MakeViews({ place, asset, cast, name, scope, open: held, onOpenChange }: {
  place: "studio" | "made";
  asset?: string;
  cast?: string;
  name?: string;
  scope: string;
  /** held by a host whose opener is the Dock's (the Made lightbox): closed = nothing drawn */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}) {
  // CO-PRESENCE: one target per place; its buttons, ticks and fields are its members
  const { ref: coStudioRef } = useCopresenceTarget("ui:studio.make-views", "Make views");
  const { ref: coMadeRef } = useCopresenceTarget("ui:produce.make-views", "Make views of this person");
  const coRef = place === "studio" ? coStudioRef : coMadeRef;
  const opener = place === "studio" ? "Make views…" : "Make views of this person…";
  const [own, setOwn] = useState(false);
  const open = held ?? own;
  const setOpen = (o: boolean) => (onOpenChange ? onOpenChange(o) : setOwn(o));
  const plan = useQuery({
    queryKey: viewsKey.plan(scope, asset ?? null, cast ?? null),
    queryFn: () => scopedRead(() => viewsApi.plan({ asset, cast }), "the plan"),
    enabled: open,
    retry: false,
  });
  const [ticked, setTicked] = useState<number[] | null>(null);
  const [words, setWords] = useState<string | null>(null);
  const [keepName, setKeepName] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [started, setStarted] = useState<ViewsStart | null>(null);
  const p = plan.data;
  const sides = useMemo(() => ticked ?? p?.angles.filter((a) => a.ticked).map((a) => a.side) ?? [], [ticked, p]);
  const text = words ?? p?.words ?? "";
  const keeps = place === "made" || !!cast;
  const tooMany = !!p && keeps && sides.length > p.room;
  const ready = !!p && sides.length > 0 && !tooMany && !!text.trim() && (place !== "made" || !!keepName.trim());

  async function start() {
    setBusy(true);
    setProblem(null);
    try {
      const got = await viewsApi.start({
        ...(cast ? { cast } : { asset }),
        ...(place === "made" ? { keep: { name: keepName.trim() } } : {}),
        sides, words: text.trim(),
      });
      setStarted(got);
    } catch (e) {
      setProblem(whyNot(e, "okuro could not start the views."));
    } finally {
      setBusy(false);
    }
  }

  const toggle = (side: number) =>
    setTicked(sides.includes(side) ? sides.filter((s) => s !== side) : [...sides, side].sort((a, b) => a - b));

  if (held === false) return null;
  return (
    <div ref={coRef} data-okuro-members="button, input, textarea" className="w-full space-y-2 text-base"
      role="group" aria-label={place === "studio" ? "Make views" : "Make views of this person"}>
      {!open ? (
        <Button type="button" size="sm" variant="outline" className="text-base" onClick={() => setOpen(true)}>
          <Rotate3d /> {opener}
        </Button>
      ) : (
        <div className="space-y-2 rounded-sm border border-border-subtle p-2">
          <div className="flex items-center gap-2">
            <p className="flex-1 text-fg">
              {name ? `Views of ${name}` : "Views of this person"}: the same person from other sides, one picture per side.
            </p>
            <Button type="button" size="sm" variant="ghost" aria-label="Close" onClick={() => setOpen(false)}><X /></Button>
          </div>
          {plan.isLoading && <p className="text-fg-muted">Loading…</p>}
          {plan.isError && <p className="text-warning" role="alert">{whyNot(plan.error, "okuro cannot make views of this.")}</p>}
          {p && !started && (
            <>
              <p className="text-fg-muted" data-slot="model">
                {p.engine_name ?? p.engine ?? p.module_label} — {p.says} {p.mechanism_says}
              </p>
              <div className="flex flex-wrap gap-1" role="group" aria-label="Angles">
                {p.angles.map((a) => (
                  <button key={a.side} type="button" role="checkbox" aria-checked={sides.includes(a.side)}
                    onClick={() => toggle(a.side)}
                    className={`rounded-sm border px-2 py-0.5 ${sides.includes(a.side)
                      ? "border-border bg-surface-subtle text-fg" : "border-border-subtle text-fg-muted"}`}>
                    {sides.includes(a.side) && <Check className="mr-1 inline size-3" />}{a.label}
                  </button>
                ))}
              </div>
              <p className="text-fg-muted">{p.frame}</p>
              {place === "made" && (
                <Input aria-label="Name" placeholder="Name — e.g. Mia" className="h-8 md:text-base"
                  value={keepName} onChange={(e) => setKeepName(e.currentTarget.value)} />
              )}
              <textarea aria-label="What every view keeps" rows={3} value={text}
                onChange={(e) => setWords(e.currentTarget.value)}
                className="nowheel w-full resize-y rounded-sm border border-border-subtle bg-surface p-2 text-base text-fg" />
              {tooMany && (
                <p className="text-warning" role="status">
                  The kept person has room for {p.room} more picture{p.room === 1 ? "" : "s"} — tick fewer angles or drop a view.
                </p>
              )}
              {place === "made" && (
                <p className="text-fg-muted">The picture is kept for every shot first, under this name; the views join it.</p>
              )}
              {problem && <p className="text-warning" role="alert">{problem}</p>}
              <div className="flex gap-1">
                <Button type="button" size="sm" variant="outline" className="text-base" disabled={!ready || busy}
                  onClick={() => void start()}>
                  {busy ? <Loader2 className="animate-spin" /> : <Rotate3d />} Make {sides.length} view{sides.length === 1 ? "" : "s"}
                </Button>
                <Button type="button" size="sm" variant="ghost" className="text-base" onClick={() => setOpen(false)}>Cancel</Button>
              </div>
            </>
          )}
          {started && <ViewProgress started={started} scope={scope} kept={started.views.cast} />}
        </div>
      )}
    </div>
  );
}
