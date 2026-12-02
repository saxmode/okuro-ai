// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · the lightbox every "look at these together" opens: side by
//   side (current vs new), Compare (top 2–3 engines) and a Make run with 2 or 4
//   pictures. It sits OVER the page where the user clicked — the results used
//   to render inline under the picture list, out of sight (owner, 2026-10-03).
//   Columns side by side at the largest size that fits (2 or 3 across, 2x2 for
//   4), each with its label, its measured time and its actions; stacked on a
//   phone. Esc / close button / click outside close it; ← → move between the
//   pictures; a click on one shows it full size inside the lightbox, Esc goes
//   back to all of them. Built on the app's Dialog (Radix: focus trap, aria).
//   THE ONE LIGHTBOX for every visual meant for comparing (owner rule
//   0299d57f): a `pager` adds a second axis — ←/→ move between ROWS (inputs,
//   words, Made items) while the full-size view moves between the cells of the
//   row (V1/V2/V3 of the same input); a swipe does the same on a phone.
//   An `outer` pager is a third, coarser axis — ↑/↓ (or its buttons) jump a
//   whole group at a time: Made's lightbox walks every result with ←/→ and
//   jumps run to run with ↑/↓ (owner 2026-11-04).
//   PictureSetLightbox (all images of one document / tool result) and
//   CompareRowsLightbox (inputs × variants by asset id) are thin adapters.
//   `dock`: the lightbox hosts its own instance of the one Dock (element mode, Q4:
//   an opened item's functions are a Dock's line, never a strip of buttons) — its
//   content box is the surface; the opened item's line and its cells' functions
//   come from inside (produce-dock useDockOpened / useDockElement).
// index: CompareLightbox | LightboxCell | pictureItem | PictureSetLightbox |
//   CompareRowsLightbox | AssetCell
// AGENT_HEADER_END -->
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type TouchEvent,
} from "react";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, Loader2, Maximize, Minimize, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { madeApi, makeApi, type MadeItem } from "@/lib/make-api";
import { MadePreview, fillsArea } from "./made-thumb";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { DOCK, type DockRef } from "@/components/ui/dock";
import { DockSurface } from "./produce-dock";

interface Cell {
  label: string;
  item: MadeItem;
}

interface LightboxCtx {
  /** a cell says which picture it shows (or that it has none yet) */
  register: (index: number, cell: Cell | null) => void;
  /** show this cell's picture full size */
  zoom: (index: number) => void;
  /** cells in the lightbox — one alone is already full size */
  count: number;
  fullscreen: boolean;
}

const Ctx = createContext<LightboxCtx | null>(null);

function useLightbox(): LightboxCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("LightboxCell must sit inside a CompareLightbox");
  return c;
}

/** Columns for N results: 2 or 3 across, a 2x2 grid for 4; one column on a
 *  phone. More than 4 (a document's images): 3 across, rows scroll. */
function gridFor(count: number, columns?: number): string {
  if (columns) return COLS[Math.min(columns, 5)] ?? "";
  if (count > 4) return "md:grid-cols-3 md:auto-rows-[minmax(16rem,1fr)] md:overflow-y-auto";
  if (count === 4) return "md:grid-cols-2 md:grid-rows-2";
  if (count === 3) return "md:grid-cols-3";
  if (count === 2) return "md:grid-cols-2";
  return "";
}

/** All cells in one row, side by side (a review aid: input + V1..Vn). */
const COLS: Record<number, string> = {
  1: "", 2: "md:grid-cols-2", 3: "md:grid-cols-3", 4: "md:grid-cols-4", 5: "md:grid-cols-5",
};

const FORM_FIELD = /^(INPUT|TEXTAREA|SELECT)$/;
/** A horizontal swipe at least this long steps, like ← / →. */
const SWIPE_PX = 48;

/** A second axis: rows of cells (inputs, words, Made items). ←/→ in the
 *  overview move between rows; the full-size view moves inside a row. */
export interface LightboxPager {
  index: number;
  count: number;
  /** "Input" → "Input 2 of 5" */
  noun: string;
  onStep: (dir: 1 | -1) => void;
  /** more about the place, after "Run 3 of 9": "item 2 of 8 in it" */
  detail?: string;
}

export function CompareLightbox({
  open,
  onOpenChange,
  title,
  description,
  count,
  top,
  footer,
  children,
  initialZoom = null,
  pager,
  outer,
  columns,
  dock,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: ReactNode;
  /** how many cells `children` holds — sets the grid */
  count: number;
  /** above the pictures: what to run (past prompts, own words) */
  top?: ReactNode;
  /** under the pictures: the decision (Keep current / Keep new) */
  footer?: ReactNode;
  /** the cells, each a <LightboxCell index={i} … /> */
  children?: ReactNode;
  /** open straight on this cell full size (a click on one image of a set) */
  initialZoom?: number | null;
  /** rows to move through with ←/→ — see LightboxPager */
  pager?: LightboxPager;
  /** groups of rows to jump through with ↑/↓ (Made: run to run) */
  outer?: LightboxPager;
  /** force N columns side by side (from md up) instead of the default grid */
  columns?: number;
  /** the lightbox's own Dock: what the opened item does is its line */
  dock?: { id: string; label: string; rootRef?: DockRef };
}) {
  const contentRef = useRef<HTMLDivElement | null>(null);
  const [cells, setCells] = useState<Record<number, Cell>>({});
  const [zoomed, setZoomed] = useState<number | null>(initialZoom);
  const [fullscreen, setFullscreen] = useState(false);
  const gridRef = useRef<HTMLDivElement | null>(null);
  const touch = useRef<{ x: number; y: number } | null>(null);
  useEffect(() => {
    if (open) setZoomed(initialZoom);
    if (!open) setFullscreen(false);
  }, [open, initialZoom]);

  const register = useCallback((index: number, cell: Cell | null) => {
    setCells((prev) => {
      const had = prev[index];
      if (!cell) {
        if (!had) return prev;
        const next = { ...prev };
        delete next[index];
        return next;
      }
      if (had && had.item === cell.item && had.label === cell.label) return prev;
      return { ...prev, [index]: cell };
    });
  }, []);
  const ctx = useMemo<LightboxCtx>(() => ({ register, zoom: setZoomed, count, fullscreen }), [register, count, fullscreen]);

  // Only pictures open full size; the order is the cells' order.
  const pictures = Object.keys(cells)
    .map(Number)
    .sort((a, b) => a - b)
    .filter((i) => cells[i]?.item.kind === "picture");
  // Only a picture opens full size (a clip plays in its cell).
  const zoomCell = zoomed != null && cells[zoomed]?.item.kind === "picture" ? cells[zoomed] : undefined;
  const zoomPos = zoomed != null ? pictures.indexOf(zoomed) : -1;

  function step(dir: 1 | -1) {
    if (zoomCell && pictures.length > 0) {
      const at = zoomPos < 0 ? 0 : zoomPos;
      setZoomed(pictures[(at + dir + pictures.length) % pictures.length] ?? null);
      return;
    }
    if (pager) {
      if (pager.count > 1) pager.onStep(dir);
      return;
    }
    // Overview: move focus between the pictures.
    const picks = Array.from(
      gridRef.current?.querySelectorAll<HTMLElement>("[data-lightbox-pick]") ?? [],
    );
    if (picks.length === 0) return;
    const at = picks.indexOf(document.activeElement as HTMLElement);
    const next = at < 0 ? (dir === 1 ? 0 : picks.length - 1) : (at + dir + picks.length) % picks.length;
    picks[next]?.focus();
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const across = e.key === "ArrowUp" || e.key === "ArrowDown";
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && !(across && outer && outer.count > 1)) return;
    // The arrows belong to a text box while the user is typing in it.
    if (FORM_FIELD.test((e.target as HTMLElement).tagName)) return;
    e.preventDefault();
    // The lightbox is portalled, but React events still bubble to the page
    // that opened it — a question deck there would turn its card too.
    e.stopPropagation();
    if (across) outer?.onStep(e.key === "ArrowDown" ? 1 : -1);
    else step(e.key === "ArrowRight" ? 1 : -1);
  }

  function onTouchStart(e: TouchEvent<HTMLDivElement>) {
    const t = e.touches[0];
    touch.current = t ? { x: t.clientX, y: t.clientY } : null;
    e.stopPropagation();
  }

  function onTouchEnd(e: TouchEvent<HTMLDivElement>) {
    const start = touch.current;
    touch.current = null;
    e.stopPropagation();
    const t = e.changedTouches[0];
    if (!start || !t) return;
    const dx = t.clientX - start.x;
    if (Math.abs(dx) < SWIPE_PX || Math.abs(dx) < Math.abs(t.clientY - start.y)) return;
    step(dx < 0 ? 1 : -1);
  }

  // CO-PRESENCE: the full-size viewer and its controls (previous / next,
  // full screen, back to all, close)
  const { ref: coLightboxRef } = useCopresenceTarget("ui:produce.lightbox", "Full-size viewer");
  const setContent = useCallback((el: HTMLDivElement | null) => {
    contentRef.current = el;
    return coLightboxRef(el);
  }, [coLightboxRef]);
  const body = (inner: ReactNode) => (dock
    ? <DockSurface boxRef={contentRef} id={dock.id} label={dock.label} rootRef={dock.rootRef}>{inner}</DockSurface>
    : inner);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        ref={setContent}
        data-okuro-members="button"
        showCloseButton={false}
        // No description: say so, or Radix warns that one is missing.
        {...(description ? {} : { "aria-describedby": undefined })}
        onKeyDown={onKeyDown}
        onTouchStart={onTouchStart}
        onTouchEnd={onTouchEnd}
        onEscapeKeyDown={(e) => {
          // Esc leaves the full-size picture first, then the lightbox.
          if (fullscreen) {
            e.preventDefault();
            setFullscreen(false);
          } else if (zoomCell) {
            e.preventDefault();
            setZoomed(null);
          }
        }}
        // Nearly the whole viewport: the pictures are the point, so the
        // chrome around them is one line wherever it can be.
        className={cn("flex h-[calc(100dvh-1rem)] max-h-none w-[calc(100vw-1rem)] max-w-none flex-col gap-2 p-3 md:overflow-hidden",
          fullscreen && "h-dvh w-screen overflow-hidden rounded-none p-2")}
        // the end of the lightbox stops above its Dock
        style={dock && !fullscreen ? { paddingBottom: DOCK.BAR + DOCK.EDGE } : undefined}
      >
        {body(<>
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 flex-col gap-0.5 md:flex-row md:items-baseline md:gap-3">
            {/* On a phone the pictures need the room: two lines at most. */}
            <DialogTitle className="line-clamp-2 text-sm font-semibold text-fg md:truncate">{title}</DialogTitle>
            {description ? (
              <DialogDescription className={cn("line-clamp-1 shrink-0 text-xs text-fg-muted", fullscreen && "sr-only")}>{description}</DialogDescription>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            {pictures.length > 0 && (
              <Button variant="ghost" size="icon-sm" aria-label={fullscreen ? "Exit fullscreen" : "Fullscreen"}
                title={fullscreen ? "Show details (Esc)" : "Fullscreen · hide details"}
                aria-pressed={fullscreen} onClick={() => setFullscreen((v) => !v)}>
                {fullscreen ? <Minimize aria-hidden="true" /> : <Maximize aria-hidden="true" />}
              </Button>
            )}
            {outer && outer.count > 1 ? (
              <div role="group" aria-label={`${outer.noun}s`} className="mr-2 flex items-center gap-1">
                <Button variant="ghost" size="icon-sm" aria-label={`Previous ${outer.noun.toLowerCase()}`}
                  title="↑" onClick={() => outer.onStep(-1)}>
                  <ChevronsLeft aria-hidden="true" />
                </Button>
                <span className="px-1 text-xs tabular-nums text-fg-muted" aria-live="polite">
                  {outer.noun} {outer.index + 1} of {outer.count}
                  {outer.detail ? <span className="hidden text-fg-subtle md:inline"> · {outer.detail}</span> : null}
                </span>
                <Button variant="ghost" size="icon-sm" aria-label={`Next ${outer.noun.toLowerCase()}`}
                  title="↓" onClick={() => outer.onStep(1)}>
                  <ChevronsRight aria-hidden="true" />
                </Button>
              </div>
            ) : null}
            {pager && pager.count > 1 ? (
              <>
                <Button variant="outline" size="icon-sm" aria-label={`Previous ${pager.noun.toLowerCase()}`}
                  onClick={() => pager.onStep(-1)}>
                  <ChevronLeft aria-hidden="true" />
                </Button>
                <span className="px-1 text-xs tabular-nums text-fg-muted" aria-live="polite">
                  {pager.noun} {pager.index + 1} of {pager.count}
                </span>
                <Button variant="outline" size="icon-sm" aria-label={`Next ${pager.noun.toLowerCase()}`}
                  onClick={() => pager.onStep(1)}>
                  <ChevronRight aria-hidden="true" />
                </Button>
              </>
            ) : null}
            <Button variant="ghost" size="icon-sm" aria-label="Close" onClick={() => onOpenChange(false)}>
              <XIcon aria-hidden="true" />
            </Button>
          </div>
        </div>

        {top && !zoomCell ? <div hidden={fullscreen} className={cn("shrink-0", fullscreen && "hidden")}>{top}</div> : null}

        <Ctx.Provider value={ctx}>
          {/* The overview stays mounted under the full-size view so every
              cell keeps its query and its place; it is only hidden. On a
              phone the columns stack at their natural height and the lightbox
              scrolls; from md up they share the height so all fit at once. */}
          <div
            ref={gridRef}
            role="group"
            aria-label="Side by side"
            hidden={zoomCell != null}
            className={cn(
              "grid shrink-0 grid-cols-1 gap-2 md:min-h-0 md:flex-1 md:shrink",
              gridFor(count, columns),
              count === 0 && "hidden",
              fullscreen && "min-h-0 flex-1 shrink overflow-y-auto",
            )}
          >
            {children}
          </div>
        </Ctx.Provider>

        {zoomCell ? (
          <div className="flex min-h-0 flex-1 flex-col gap-1" role="group"
            aria-label={`${zoomCell.label}, full size`}>
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs font-medium text-fg">
                {zoomCell.label}
                {pictures.length > 1 ? (
                  <span className="text-fg-subtle"> · {zoomPos + 1} of {pictures.length}</span>
                ) : null}
              </p>
              <Button variant="outline" size="xs" onClick={() => setZoomed(null)}>
                All of them
              </Button>
            </div>
            <div className="relative flex min-h-0 flex-1 items-center justify-center">
              <button type="button" className="absolute inset-0"
                aria-label="Back to all of them" onClick={() => setZoomed(null)}>
                <img src={madeApi.fileUrl(zoomCell.item)} alt={zoomCell.item.name}
                  className="h-full w-full rounded-md object-contain" />
              </button>
              {pictures.length > 1 && (
                <>
                  <Button variant="outline" size="icon" aria-label="Previous picture"
                    className="absolute top-1/2 left-2 -translate-y-1/2" onClick={() => step(-1)}>
                    <ChevronLeft aria-hidden="true" />
                  </Button>
                  <Button variant="outline" size="icon" aria-label="Next picture"
                    className="absolute top-1/2 right-2 -translate-y-1/2" onClick={() => step(1)}>
                    <ChevronRight aria-hidden="true" />
                  </Button>
                </>
              )}
            </div>
          </div>
        ) : null}

        {footer && !zoomCell ? <div hidden={fullscreen} className={cn("shrink-0 space-y-1", fullscreen && "hidden")}>{footer}</div> : null}
        </>)}
      </DialogContent>
    </Dialog>
  );
}

/**
 * One column: its label (current / new / engine N / picture N, with the
 * measured time), the result at the largest size the column allows, its
 * actions. `item` absent = still waiting; `waiting` says what for.
 */
export function LightboxCell({
  index,
  label,
  item,
  waiting,
  failed,
  actions,
  element,
}: {
  index: number;
  label: string;
  item?: MadeItem | null;
  waiting?: string;
  failed?: string;
  actions?: ReactNode;
  /** the cell is an element of the lightbox's Dock (useDockElement's props) */
  element?: Record<string, unknown>;
}) {
  const { register, zoom, count, fullscreen } = useLightbox();
  useEffect(() => {
    register(index, item ? { label, item } : null);
    return () => register(index, null);
  }, [register, index, label, item]);

  // One line of chrome (label left, actions right) so the picture gets the
  // rest of the cell. From md up the picture fills its area absolutely —
  // object-contain to the cell's full width and the height left over.
  const fill = cn("h-auto w-full rounded-md object-contain md:h-full", fullscreen && "h-full");
  return (
    <div {...element} className={cn("flex min-w-0 flex-col gap-1 rounded-md md:min-h-0", fullscreen && "min-h-0")} aria-label={label} role="group">
      {/* One cell alone: the lightbox's title already names it, so without
          actions it has no line of its own. */}
      {count > 1 || actions ? (
        <div className="flex min-h-6 items-center justify-between gap-2">
          {count > 1 ? <p className="min-w-0 truncate text-xs font-medium text-fg">{label}</p> : <span />}
          {actions ? <div className="flex shrink-0 flex-wrap items-center gap-1">{actions}</div> : null}
        </div>
      ) : null}
      <div className={cn("relative flex items-center justify-center md:min-h-0 md:flex-1", fullscreen && "min-h-0 flex-1")}>
        {failed ? (
          <p className="text-sm text-fg-muted">{failed}</p>
        ) : !item ? (
          <div className="flex aspect-square w-full items-center justify-center rounded-md bg-surface-elevated text-xs text-fg-muted md:absolute md:inset-0 md:aspect-auto">
            <Loader2 className="mr-2 size-4 animate-spin" aria-hidden="true" />
            {waiting ?? "Waits in line"}
          </div>
        ) : item.kind === "picture" && count === 1 ? (
          <img src={madeApi.fileUrl(item)} alt={item.name}
            className={cn(fill, "md:absolute md:inset-0", fullscreen && "absolute inset-0")} />
        ) : item.kind === "picture" ? (
          <button type="button" data-lightbox-pick data-okuro-member="ui:produce.lightbox"
            aria-label={`See ${label} full size`}
            onClick={() => zoom(index)}
            className="w-full rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent md:absolute md:inset-0">
            <img src={madeApi.fileUrl(item)} alt={item.name} className={fill} />
          </button>
        ) : fillsArea(item.kind) ? (
          // A clip or a 3D object fills the cell like a picture does.
          <div className="w-full md:absolute md:inset-0">
            <MadePreview item={item} fill />
          </div>
        ) : (
          <div className="w-full md:max-h-full md:overflow-y-auto">
            <MadePreview item={item} />
          </div>
        )}
      </div>
    </div>
  );
}

/** A plain picture (an artifact image, a tool's output) as a cell item. */
export function pictureItem(url: string, name: string, kind: MadeItem["kind"] = "picture"): MadeItem {
  return {
    id: url, kind, mime: null, name, words: null, ability: null, ability_name: null,
    duration_s: null, made_at: null, wall_s: null, quality: null, has_recipe: false,
    can_again: false, can_longer: false, url,
  };
}

/**
 * ALL the pictures of one document (or one tool result) as the set: opens on
 * the one clicked, full size; ←/→ walk the set, "All of them" shows the grid.
 */
export function PictureSetLightbox({
  pictures,
  start,
  onClose,
  title,
}: {
  /** `kind` absent = a picture; a clip or a sound plays in its cell. */
  pictures: { src: string; name: string; kind?: MadeItem["kind"] }[];
  start: number;
  onClose: () => void;
  title?: string;
}) {
  const items = useMemo(() => pictures.map((p) => pictureItem(p.src, p.name, p.kind)), [pictures]);
  const one = items.length === 1;
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()}
      title={title ?? (one ? items[0]?.name || "Picture" : `${items.length} pictures`)}
      count={items.length} initialZoom={one ? null : start}>
      {items.map((it, i) => (
        <LightboxCell key={`${i}-${it.url}`} index={i} label={it.name || `Picture ${i + 1}`} item={it} />
      ))}
    </CompareLightbox>
  );
}

/** One cell of a compare row: a Made asset by id, or a job's first result. */
export interface CompareRowCell {
  label: string;
  assetId?: string | null;
  /** a Make job whose first result is the cell (Recipe compare) */
  jobId?: string;
  failed?: string | null;
}

export interface CompareRow {
  label: string;
  cells: CompareRowCell[];
}

/**
 * Rows of cells side by side — a review aid's inputs × variants, a Recipe
 * compare's words × versions. One row at a time: the input (or words) with
 * its variants next to it; ←/→ (or a swipe) go to the next row, a click on a
 * picture shows it full size and ←/→ then walk that row's variants.
 */
export function CompareRowsLightbox({
  rows,
  start = 0,
  onClose,
  title,
  description,
  noun = "Input",
  footer,
}: {
  rows: CompareRow[];
  start?: number;
  onClose: () => void;
  title: string;
  description?: ReactNode;
  noun?: string;
  footer?: ReactNode;
}) {
  const [at, setAt] = useState(Math.min(Math.max(0, start), Math.max(0, rows.length - 1)));
  const row = rows[at];
  const cells = row?.cells ?? [];
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()}
      title={row ? `${title} · ${row.label}` : title} description={description}
      count={cells.length} columns={cells.length}
      pager={{
        index: at, count: rows.length, noun,
        onStep: (d) => setAt((i) => (i + d + rows.length) % rows.length),
      }}
      footer={footer}>
      {cells.map((c, i) => (
        <AssetCell key={`${at}-${i}`} index={i} cell={c} />
      ))}
    </CompareLightbox>
  );
}

/** Resolves a cell's asset (or its job's first result) and shows it. */
export function AssetCell({ index, cell }: { index: number; cell: CompareRowCell }) {
  const jobQ = useQuery({
    queryKey: ["make", "job", cell.jobId],
    queryFn: () => makeApi.job(cell.jobId as string),
    enabled: !!cell.jobId && !cell.assetId,
  });
  const assetId = cell.assetId ?? jobQ.data?.asset_ids?.[0] ?? null;
  const itemQ = useQuery({
    queryKey: ["made", "item", assetId],
    queryFn: () => madeApi.get(assetId as string),
    enabled: !!assetId && !cell.failed,
  });
  const failed = cell.failed
    ? `Failed: ${cell.failed}`
    : jobQ.data?.state === "failed"
      ? "Could not finish this one"
      : itemQ.isError || (!cell.jobId && !assetId)
        ? "Could not load this one"
        : undefined;
  return (
    <LightboxCell index={index} label={cell.label} item={itemQ.data ?? null}
      waiting="Loading…" failed={failed} />
  );
}
