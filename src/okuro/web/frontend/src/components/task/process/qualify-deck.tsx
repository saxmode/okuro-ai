// SPDX-License-Identifier: Apache-2.0
// <!-- AGENT_HEADER
// role: code
// purpose: The owner rates okuro's test ONE COMPARISON AT A TIME (owner,
//   2026-10-25: "I need to be able to give input for every pair, straight
//   underneath the comparison … use left and right arrow to move between
//   the images to qualify"). A comparison = one test input (its picture and
//   every other file it brought, a mask included, and its words) beside
//   every result okuro's test made of it. Under it: the ratings (keys 1-3)
//   and a comment, saved as the owner rates and types. ←/→ move (not while
//   typing; Esc leaves the comment). Clicking a picture opens the lightbox
//   over the comparison's pictures (owner rule 0299d57f). FULL SCREEN (owner,
//   2026-10-25: "only the images with the feedback, fullscreen … including
//   answering"): the pictures fill the screen, the rating, comment and the
//   card's own answer beside them; F or the button opens it, Esc closes.
//   A clip or a sound plays in its cell with Made's player (owner, 2026-10-27:
//   "i need it also to work with audio") — each file carries its media kind.
// index: RATING_TONE | qualifiedCount | portLabel | resultName | madeKind | Playable | Picture | QualifyDeck |
//   FullScreen (the same state, the pictures as large as the screen allows)
// AGENT_HEADER_END -->
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { AudioLines, ChevronLeft, ChevronRight, Maximize2, XIcon } from "lucide-react";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import type { RecipeComparison } from "@/types/projection";
import type { MadeItem } from "@/lib/make-api";
import { useQualifyGate } from "@/hooks/use-gates";
import { useDraft } from "@/components/task/question-draft";
import { PictureSetLightbox, pictureItem } from "@/components/produce/compare-lightbox";
import { MadePreview, fillsArea } from "@/components/produce/made-thumb";
import { tokenizeApiSrc } from "@/lib/slides-api";
import { Dock, dockRow, type DockSelection } from "@/components/ui/dock";
import { InSurface, useListSelection } from "@/components/ui/dock-surface";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { cn } from "@/lib/utils";

type Marks = Record<string, { rating: string; comment: string }>;

/** A rating's colour on its button and its progress dot. */
const RATING_TONE: Record<string, string> = {
  good: "border-success bg-success/15 text-success",
  wrong: "border-warning bg-warning/15 text-warning",
  unusable: "border-destructive bg-destructive/15 text-destructive",
};
const DOT_TONE: Record<string, string> = {
  good: "bg-success",
  wrong: "bg-warning",
  unusable: "bg-destructive",
};

/** Comparisons the owner rated (a comment alone does not count as rated). */
export function qualifiedCount(marks: Marks | undefined): number {
  return Object.values(marks ?? {}).filter((m) => !!m.rating).length;
}

/** A port's name as the owner reads it under the picture. */
function portLabel(port: string): string {
  return port === "image" ? "input" : `input · ${port}`;
}

/** A result's name under its picture: "best · 9 seconds · 3 hops · seed 2" — what the
 *  run was asked for (`format_label`, the server's words; absent = the Recipe's own
 *  default) between its quality and its seed. */
export function resultName(r: RecipeComparison["results"][number]): string {
  return [r.quality || "result", r.format_label, `seed ${r.seed ?? "?"}`].filter(Boolean).join(" · ");
}

/** A comparison file's media kind as Made plays it (owner, 2026-10-27: "i need
 *  it also to work with audio"); absent or unknown = a picture, as before. */
export function madeKind(kind: string | undefined): MadeItem["kind"] {
  if (kind === "video") return "clip";
  if (kind === "audio") return "voice";
  if (kind === "3d" || kind === "text") return kind;
  return "picture";
}

/** A clip or a sound in a comparison cell: Made's own player (it keeps its clicks). The cell is an
 *  element of the cells' Dock (element mode, owner 2026-11-27): a click picks it and the Dock holds
 *  Open full size — the corner button it carried is gone. */
function Playable({ src, label, kind, dockKey, className = "" }: {
  src: string; label: string; kind: MadeItem["kind"]; dockKey: string; className?: string;
}) {
  return (
    // a named group: the player inside keeps its own controls, which a widget role would swallow
    <div {...dockRow(dockKey, { shape: "group", label })}
      className={`relative flex flex-col items-center justify-center gap-2 overflow-hidden rounded border border-border bg-black/40 p-2 ${className}`}
      data-testid={`qualify-${kind}`}>
      {kind === "voice" ? <AudioLines className="size-8 text-tertiary" aria-hidden="true" /> : null}
      {fillsArea(kind) ? (
        // A clip or a 3D object takes the whole cell (owner, 2026-10-29).
        <div className="min-h-0 w-full min-w-0 flex-1"><MadePreview item={pictureItem(src, label, kind)} fill /></div>
      ) : (
        <div className="w-full min-w-0"><MadePreview item={pictureItem(src, label, kind)} /></div>
      )}
    </div>
  );
}

/** The comparison cells with their Dock: a picked clip or sound cell = Open full size (`opens` maps a
 *  cell's Dock key to what opens it). On the run page the page is the surface; full screen, the grid. */
function CellsDock({ opens, className, style, testId, children }: {
  opens: Map<string, () => void>; className?: string; style?: CSSProperties; testId?: string; children: ReactNode;
}) {
  const ownRef = useRef<HTMLDivElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const { ref: coCell } = useCopresenceTarget("ui:task.cell-actions", "Comparison cell functions");
  const open = sel.selected ? opens.get(sel.selected.key) : undefined;
  const selection: DockSelection | null = sel.selected && open ? {
    key: sel.selected.key, element: sel.selected.element, onClear: (how) => sel.clear(how),
    items: [{ id: "el:open", icon: Maximize2, primary: true, label: "Open full size", member: "ui:task.cell-actions",
      onSelect: () => { sel.clear("Open"); open(); } }],
  } : null;
  return (
    <div ref={ownRef} className={cn("relative", className)} style={style} data-testid={testId}>
      {children}
      <InSurface surface={surface}>
          <Dock id="qualify-cells" label="Comparison cell functions" containerRef={surface} groups={[]}
            selection={selection} rootRef={coCell} />
        </InSurface>
    </div>
  );
}

function Picture({ src, label, kind, onOpen, dockKey }: { src: string; label: string; kind?: string; onOpen: () => void; dockKey: string }) {
  const k = madeKind(kind);
  if (k !== "picture") {
    return (
      <figure className="min-w-0">
        <Playable src={src} label={label} kind={k} dockKey={dockKey} className="aspect-square w-full" />
        <figcaption className="mt-0.5 truncate text-3xs tracking-wider text-tertiary">{label}</figcaption>
      </figure>
    );
  }
  return (
    <figure className="min-w-0">
      <button
        type="button"
        onClick={onOpen}
        className="block w-full overflow-hidden rounded border border-border bg-black/40 hover:border-border-hover"
        aria-label={`Open ${label} full size`}
      >
        <img src={tokenizeApiSrc(src)} alt={label} loading="lazy"
          className="aspect-square w-full object-contain" />
      </button>
      <figcaption className="mt-0.5 truncate text-3xs tracking-wider text-tertiary">{label}</figcaption>
    </figure>
  );
}

export function QualifyDeck({
  taskId,
  gateId,
  recipeId,
  version,
  comparisons,
  saved,
  ratings,
  onMarks,
  answer,
}: {
  taskId: string;
  gateId: string;
  recipeId: string;
  version: number;
  comparisons: RecipeComparison[];
  saved: Marks;
  ratings: string[];
  /** The owner's marks as they stand (the card reads them for its answer). */
  onMarks?: (marks: Marks) => void;
  /** The card's answer (live / improve it / drop, the note, Lock decision),
   *  shown beside the pictures in full screen. */
  answer?: ReactNode;
}) {
  const [index, setIndex] = useDraft("gate.qualifyIndex", 0);
  const [marks, setMarks] = useState<Marks>(() => ({ ...saved }));
  const [zoom, setZoom] = useState<number | null>(null);
  const [full, setFull] = useState(false);
  const [bigZoom, setBigZoom] = useState<number | null>(null);
  const [showAnswer, setShowAnswer] = useState(false);
  const qualify = useQualifyGate();
  const rootRef = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const at = Math.min(Math.max(index, 0), comparisons.length - 1);
  // The card shows the deck only with at least one comparison.
  const c = comparisons[at] as RecipeComparison;
  const mark = marks[c.key] ?? { rating: "", comment: "" };

  useEffect(() => onMarks?.(marks), [marks, onMarks]);

  const save = useCallback(
    (key: string, m: { rating: string; comment: string }) =>
      qualify.mutate({ taskId, gateId, recipeId, version, key, rating: m.rating,
        comment: m.comment }),
    [qualify, taskId, gateId, recipeId, version],
  );
  const setMark = (m: { rating: string; comment: string }, now: boolean) => {
    setMarks((all) => ({ ...all, [c.key]: m }));
    if (timer.current) clearTimeout(timer.current);
    if (now) save(c.key, m);
    else timer.current = setTimeout(() => save(c.key, m), 700);
  };
  const flush = () => {
    if (timer.current) {
      clearTimeout(timer.current);
      timer.current = null;
      save(c.key, mark);
    }
  };
  const clamp = (n: number) => Math.min(Math.max(n, 0), comparisons.length - 1);
  const go = (to: number) => {
    flush();
    setIndex(clamp(to));
  };
  // Keys repeat faster than a render: step from the index as it stands.
  const step = (by: number) => {
    flush();
    setIndex((i: number) => clamp(clamp(i) + by));
  };

  const pictures = useMemo(
    () => [
      ...c.inputs.map((i) => ({ src: tokenizeApiSrc(i.url) ?? i.url, name: portLabel(i.port),
        kind: madeKind(i.kind) })),
      ...c.results.map((r) => ({ src: tokenizeApiSrc(r.url) ?? r.url,
        name: resultName(r), kind: madeKind(r.kind) })),
    ],
    [c],
  );
  const modelWords = Array.from(new Set(c.results.map((r) => r.model_words).filter(Boolean)));
  // Results by quality, in the order okuro's test made them (quick, best …).
  const rows = useMemo(() => {
    const out: { quality: string; items: { r: RecipeComparison["results"][number]; i: number }[] }[] = [];
    c.results.forEach((r, i) => {
      const q = r.quality || "result";
      const row = out.find((x) => x.quality === q) ?? out[out.push({ quality: q, items: [] }) - 1]!;
      row.items.push({ r, i });
    });
    return out;
  }, [c]);
  const cols = 1 + Math.max(1, ...rows.map((x) => x.items.length));
  const rated = qualifiedCount(marks);
  // what opens each cell large, by its Dock key: on the page the lightbox, full screen the big view
  const [opens, fullOpens] = useMemo(() => {
    const page = new Map<string, () => void>();
    const big = new Map<string, () => void>();
    [...c.inputs.map((x) => x.asset_id), ...c.results.map((x) => x.asset_id)].forEach((id, n) => {
      page.set(`cell:${id}`, () => setZoom(n));
      big.set(`fcell:${id}`, () => setBigZoom(n));
    });
    return [page, big];
  }, [c]);

  const onKeyDown = (e: React.KeyboardEvent) => {
    const typing = /^(TEXTAREA|INPUT|SELECT)$/.test((e.target as HTMLElement).tagName);
    if (!typing && (e.key === "f" || e.key === "F")) {
      e.preventDefault();
      e.stopPropagation();
      setFull((v) => !v);
      return;
    }
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      // The question deck under the card turns its card on the same keys.
      e.stopPropagation();
      if (typing) return;
      e.preventDefault();
      setBigZoom(null);
      step(e.key === "ArrowRight" ? 1 : -1);
      return;
    }
    if (typing) {
      if (e.key === "Escape" && !full) {
        e.stopPropagation();
        rootRef.current?.focus();
      }
      return;
    }
    const k = Number(e.key);
    if (Number.isInteger(k) && k >= 1 && k <= ratings.length) {
      e.preventDefault();
      e.stopPropagation();
      const r = ratings[k - 1] ?? "";
      setMark({ ...mark, rating: mark.rating === r ? "" : r }, true);
    }
  };

  // The full-screen view is the root's sibling: its keys never bubble into
  // the inline deck's handler (a portal's events follow the React tree).
  return (
    <>
    <div
      ref={rootRef}
      tabIndex={0}
      onKeyDown={onKeyDown}
      className="mt-2 rounded-md border border-border bg-surface p-3 outline-none focus-visible:ring-1 focus-visible:ring-accent"
      data-testid="qualify-deck"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-2xs case-label tracking-wider text-tertiary" data-testid="qualify-position">
          Comparison {at + 1} of {comparisons.length}
        </span>
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => setFull(true)}
            className="mr-1 inline-flex items-center gap-1 rounded border border-border px-2 py-0.5 text-2xs text-fg-muted hover:border-border-hover hover:text-fg"
            aria-label="Rate full screen" data-testid="qualify-fullscreen-open">
            <Maximize2 className="size-3" /> Full screen <span className="text-3xs text-tertiary">F</span>
          </button>
          <button type="button" onClick={() => go(at - 1)} disabled={at === 0}
            className="rounded p-1 text-fg-muted hover:text-fg disabled:opacity-30" aria-label="Previous comparison">
            <ChevronLeft className="size-4" />
          </button>
          <button type="button" onClick={() => go(at + 1)} disabled={at === comparisons.length - 1}
            className="rounded p-1 text-fg-muted hover:text-fg disabled:opacity-30" aria-label="Next comparison">
            <ChevronRight className="size-4" />
          </button>
        </div>
      </div>

      {/* One row per quality: the input's files down the first column, the
          results of that quality beside them — every picture the same size. */}
      <CellsDock opens={opens} className="mt-2 grid gap-2" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}
        testId="qualify-grid">
        {rows.map((row, ri) => (
          <div key={row.quality} className="contents">
            {c.inputs[ri] ? (
              <div data-testid="qualify-input">
                <Picture src={c.inputs[ri]!.url} label={portLabel(c.inputs[ri]!.port)}
                  kind={c.inputs[ri]!.kind} onOpen={() => setZoom(ri)} dockKey={`cell:${c.inputs[ri]!.asset_id}`} />
              </div>
            ) : <div />}
            {row.items.map(({ r, i }) => (
              <div key={r.asset_id} data-testid="qualify-result">
                <Picture src={r.url} label={resultName(r)}
                  kind={r.kind} onOpen={() => setZoom(c.inputs.length + i)} dockKey={`cell:${r.asset_id}`} />
              </div>
            ))}
            {Array.from({ length: cols - 1 - row.items.length }, (_, k) => <div key={`pad-${k}`} />)}
          </div>
        ))}
        {c.inputs.slice(rows.length).map((inp, k) => (
          <div key={inp.asset_id} data-testid="qualify-input">
            <Picture src={inp.url} label={portLabel(inp.port)} kind={inp.kind}
              onOpen={() => setZoom(rows.length + k)} dockKey={`cell:${inp.asset_id}`} />
          </div>
        ))}
      </CellsDock>

      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <div className="min-w-0">
          <div className="text-3xs case-label tracking-wider text-tertiary">Your words</div>
          <p className="whitespace-pre-wrap break-words text-xs text-fg">{c.words}</p>
        </div>
        <div className="min-w-0">
          <div className="text-3xs case-label tracking-wider text-tertiary">What the model got</div>
          {modelWords.length ? modelWords.map((w) => (
            <p key={w} className="whitespace-pre-wrap break-words text-xs text-fg">{w}</p>
          )) : <p className="text-xs text-tertiary">Not recorded for these results.</p>}
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-1.5" role="radiogroup" aria-label="Your rating">
        {ratings.map((r, i) => {
          const on = mark.rating === r;
          return (
            <button
              key={r}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => setMark({ ...mark, rating: on ? "" : r }, true)}
              className={`rounded border px-2.5 py-1 text-xs ${on ? RATING_TONE[r] ?? "border-accent" : "border-border text-fg-muted hover:border-border-hover"}`}
              data-testid={`qualify-rate-${r}`}
            >
              <span className="mr-1 text-3xs text-tertiary">{i + 1}</span>{r}
            </button>
          );
        })}
        <span className="ml-auto text-3xs text-tertiary">← → move · {ratings.map((_, i) => i + 1).join(" ")} rate · Esc leaves the comment</span>
      </div>
      <textarea
        value={mark.comment}
        onChange={(e) => setMark({ ...mark, comment: e.target.value }, false)}
        onBlur={flush}
        rows={2}
        placeholder="What is right or wrong here — name a result if it is only one (e.g. best seed 2)"
        className="mt-2 w-full rounded border border-border bg-transparent px-2 py-1.5 text-xs text-fg placeholder:text-tertiary"
        aria-label="Your comment on this comparison"
        data-testid="qualify-comment"
      />

      <div className="mt-2 flex flex-wrap items-center gap-1" data-testid="qualify-progress">
        {comparisons.map((x, i) => (
          <button
            key={x.key}
            type="button"
            onClick={() => go(i)}
            className={`h-2.5 w-2.5 rounded-full ${DOT_TONE[marks[x.key]?.rating ?? ""] ?? "bg-border"} ${i === at ? "ring-1 ring-fg ring-offset-1 ring-offset-surface" : ""}`}
            aria-label={`Comparison ${i + 1}${marks[x.key]?.rating ? `, ${marks[x.key]?.rating}` : ""}`}
          />
        ))}
        <span className="ml-2 text-3xs text-tertiary" data-testid="qualify-count">
          {rated} of {comparisons.length} rated
          {qualify.isError ? " · not saved — try again" : ""}
        </span>
      </div>

      {zoom !== null && (
        <PictureSetLightbox pictures={pictures} start={zoom} onClose={() => setZoom(null)}
          title={`Comparison ${at + 1} — ${c.words}`} />
      )}

    </div>
        <Dialog open={full} onOpenChange={(o) => { if (!o) { flush(); setBigZoom(null); } setFull(o); }}>
          <DialogContent
            showCloseButton={false}
            aria-describedby={undefined}
            onKeyDown={onKeyDown}
            onEscapeKeyDown={(e) => {
              const t = document.activeElement as HTMLElement | null;
              // Esc leaves the comment first, then the full-size picture, then full screen.
              if (t && /^(TEXTAREA|INPUT)$/.test(t.tagName)) {
                e.preventDefault();
                t.blur();
              } else if (bigZoom !== null) {
                e.preventDefault();
                setBigZoom(null);
              }
            }}
            className="flex h-dvh max-h-none w-screen max-w-none flex-col gap-2 rounded-none p-2 sm:max-w-none"
            data-testid="qualify-full"
          >
            <div className="flex items-center gap-2">
              <DialogTitle className="shrink-0 text-xs font-semibold text-fg" data-testid="qualify-full-position">
                Comparison {at + 1} of {comparisons.length}
              </DialogTitle>
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1">
                {comparisons.map((x, i) => (
                  <button key={x.key} type="button" onClick={() => { setBigZoom(null); go(i); }}
                    className={`h-2.5 w-2.5 rounded-full ${DOT_TONE[marks[x.key]?.rating ?? ""] ?? "bg-border"} ${i === at ? "ring-1 ring-fg ring-offset-1 ring-offset-surface" : ""}`}
                    aria-label={`Comparison ${i + 1}`} />
                ))}
                <span className="ml-2 text-3xs text-tertiary">{rated} of {comparisons.length} rated
                  {qualify.isError ? " · not saved — try again" : ""}</span>
              </div>
              <button type="button" onClick={() => { setBigZoom(null); go(at - 1); }} disabled={at === 0}
                className="rounded p-1 text-fg-muted hover:text-fg disabled:opacity-30" aria-label="Previous comparison">
                <ChevronLeft className="size-5" />
              </button>
              <button type="button" onClick={() => { setBigZoom(null); go(at + 1); }}
                disabled={at === comparisons.length - 1}
                className="rounded p-1 text-fg-muted hover:text-fg disabled:opacity-30" aria-label="Next comparison">
                <ChevronRight className="size-5" />
              </button>
              {answer ? (
                <button type="button" onClick={() => setShowAnswer((v) => !v)}
                  className={`rounded border px-2 py-0.5 text-xs ${showAnswer ? "border-accent text-fg" : "border-border text-fg-muted hover:text-fg"}`}
                  aria-pressed={showAnswer} data-testid="qualify-full-answer-toggle">
                  Answer
                </button>
              ) : null}
              <button type="button" onClick={() => setFull(false)} className="rounded p-1 text-fg-muted hover:text-fg"
                aria-label="Leave full screen">
                <XIcon className="size-5" />
              </button>
            </div>

            <div className="flex min-h-0 flex-1 gap-2">
              {bigZoom !== null && pictures[bigZoom] && pictures[bigZoom]!.kind !== "picture" ? (
                // A clip or a sound large: its player keeps the clicks, a button goes back.
                <div className="flex min-h-0 min-w-0 flex-1 flex-col items-center justify-center gap-3"
                  data-testid="qualify-full-playing">
                  <div className={fillsArea(pictures[bigZoom]!.kind) ? "min-h-0 w-full flex-1" : "w-full max-w-4xl"}>
                    <MadePreview item={pictureItem(pictures[bigZoom]!.src, pictures[bigZoom]!.name,
                      pictures[bigZoom]!.kind)} fill={fillsArea(pictures[bigZoom]!.kind)} />
                  </div>
                  <span className="text-3xs tracking-wider text-tertiary">{pictures[bigZoom]!.name}</span>
                  <button type="button" onClick={() => setBigZoom(null)}
                    className="rounded border border-border px-2 py-0.5 text-xs text-fg-muted hover:text-fg">
                    Back to the comparison
                  </button>
                </div>
              ) : bigZoom !== null && pictures[bigZoom] ? (
                <button type="button" onClick={() => setBigZoom(null)} className="flex min-h-0 min-w-0 flex-1 flex-col"
                  aria-label="Back to the comparison">
                  <img src={pictures[bigZoom]!.src} alt={pictures[bigZoom]!.name}
                    className="min-h-0 w-full flex-1 object-contain" />
                  <span className="mt-0.5 text-3xs tracking-wider text-tertiary">{pictures[bigZoom]!.name}</span>
                </button>
              ) : (
                <CellsDock opens={fullOpens} className="grid min-h-0 min-w-0 flex-1 gap-2"
                  style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`,
                    gridTemplateRows: `repeat(${Math.max(rows.length, c.inputs.length)}, minmax(0, 1fr))` }}
                  testId="qualify-full-grid">
                  {Array.from({ length: Math.max(rows.length, c.inputs.length) }, (_, ri) => {
                    const row = rows[ri];
                    const inp = c.inputs[ri];
                    const cell = (src: string, label: string, open: number, key: string, kind?: string) =>
                      madeKind(kind) !== "picture" ? (
                        <div key={key} className="flex min-h-0 min-w-0 flex-col">
                          <Playable src={src} label={label} kind={madeKind(kind)} dockKey={`fcell:${key}`}
                            className="min-h-0 flex-1" />
                          <span className="truncate text-3xs tracking-wider text-tertiary">{label}</span>
                        </div>
                      ) : (
                      <button key={key} type="button" onClick={() => setBigZoom(open)}
                        className="flex min-h-0 min-w-0 flex-col rounded border border-border bg-black/40 p-0.5 hover:border-border-hover"
                        aria-label={`${label} full size`}>
                        <img src={tokenizeApiSrc(src)} alt={label} className="min-h-0 w-full flex-1 object-contain" />
                        <span className="truncate text-3xs tracking-wider text-tertiary">{label}</span>
                      </button>
                    );
                    return (
                      <div key={ri} className="contents">
                        {inp ? cell(inp.url, portLabel(inp.port), ri, inp.asset_id, inp.kind) : <div />}
                        {(row?.items ?? []).map(({ r, i }) =>
                          cell(r.url, resultName(r),
                            c.inputs.length + i, r.asset_id, r.kind))}
                        {Array.from({ length: cols - 1 - (row?.items.length ?? 0) }, (_, k) => <div key={`pad-${k}`} />)}
                      </div>
                    );
                  })}
                </CellsDock>
              )}
              {showAnswer && answer ? (
                <aside className="w-[min(380px,40vw)] shrink-0 overflow-y-auto rounded border border-border p-3"
                  data-testid="qualify-full-answer">
                  {answer}
                </aside>
              ) : null}
            </div>

            <div className="flex shrink-0 flex-col gap-1.5 border-t border-border pt-2">
              <p className="truncate text-xs text-fg" title={`${c.words} → ${modelWords.join(" | ")}`}>
                <span className="text-tertiary">Your words: </span>{c.words}
                {modelWords.length ? <><span className="text-tertiary"> · the model got: </span>{modelWords.join(" | ")}</> : null}
              </p>
              <div className="flex items-start gap-2">
                <div className="flex shrink-0 gap-1.5" role="radiogroup" aria-label="Your rating">
                  {ratings.map((r, i) => {
                    const on = mark.rating === r;
                    return (
                      <button key={r} type="button" role="radio" aria-checked={on}
                        onClick={() => setMark({ ...mark, rating: on ? "" : r }, true)}
                        className={`rounded border px-3 py-1.5 text-sm ${on ? RATING_TONE[r] ?? "border-accent" : "border-border text-fg-muted hover:border-border-hover"}`}
                        data-testid={`qualify-full-rate-${r}`}>
                        <span className="mr-1 text-3xs text-tertiary">{i + 1}</span>{r}
                      </button>
                    );
                  })}
                </div>
                <textarea value={mark.comment}
                  onChange={(e) => setMark({ ...mark, comment: e.target.value }, false)}
                  onBlur={flush} rows={2}
                  placeholder="What is right or wrong here — name a result if it is only one (e.g. best seed 2)"
                  className="min-w-0 flex-1 rounded border border-border bg-transparent px-2 py-1.5 text-sm text-fg placeholder:text-tertiary"
                  aria-label="Your comment on this comparison" data-testid="qualify-full-comment" />
              </div>
              <span className="text-3xs text-tertiary">
                ← → move · {ratings.map((_, i) => i + 1).join(" ")} rate · click a picture for full size ·
                Esc leaves the comment, then full screen
              </span>
            </div>
          </DialogContent>
        </Dialog>
    </>
  );
}
