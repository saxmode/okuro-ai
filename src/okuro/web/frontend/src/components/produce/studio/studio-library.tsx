// <!-- AGENT_HEADER
// role: code
// purpose: STUDIO'S LIBRARY CONTENT (slice S4, 2026-11-22) — what the Library
//   panel's tabs hold (studio-desk StudioLibrary draws the panel).
//   MadeLibrary — the WHOLE of Made (lib/made-library, the one data source every
//     Studio place that offers Made reads): search, a chip per kind with its count
//     (picture · clip · sound · words · 3D · mask · depth), a Made folder, and the
//     list cut by day — every item laid out before it is read (the day runs), only
//     the rows on screen drawn (a few dozen tiles of 5,600+), a page read as it
//     scrolls into view. A tile is drag-to-use (made-drag: pointer events) and a
//     click; a picker (a picture input, a shot) uses the same list as options.
//   StepCatalogue — every live Module (GET /api/make, the palette) grouped by
//     what it MAKES: its inputs → its output, its models, its measured time and
//     whether it is ready — a Module or a model onboarding adds shows with no code.
//     Drag one onto the canvas, or click to add it at the free spot.
//   Type roles (owner brief): an item's name small, a group's head label, a
//   count label dim; at most one short line of help per tab.
//   Interaction is gated by a real mouse (tests/web/test_studio_interactions_live.py).
// index: LibraryPick | MadeLibrary | StepCatalogue | stepGroups
// AGENT_HEADER_END -->
import "./studio-library.css";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { DEEP_FOLDER, madeFoldersApi, type MadeItem } from "@/lib/make-api";
import {
  LIBRARY_KINDS, libraryRows, rowsIn, useLibraryHead, useLibraryPages, type LibraryHead, type LibraryKind, type LibraryView,
} from "@/lib/made-library";
import { dayLabel } from "@/lib/made-days";
import { folderLevels, folderOrder, folderTitle } from "@/lib/made-view";
import { aboutTime } from "@/lib/make-words";
import { MEDIA_WORD, fileMedia, type PaletteEntry } from "@/lib/studio-graph";
import { moduleWords } from "@/lib/studio-goals";
import { MadeThumb } from "../made-thumb";
import { pressToDrag } from "../made-drag";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const MEMBERS = "button, input, select";

/** A chip's short name (labels ≤ 3 words, owner rule 8). */
const KIND_WORD: Record<LibraryKind, string> = {
  image: "picture", video: "clip", audio: "sound", text: "words", "3d": "3D", mask: "mask", depth: "depth",
};

/** How a list's tiles act: drag-to-use buttons (the Library) or options to pick (a picker). */
export interface LibraryPick {
  /** what a click (or Enter) does with an item */
  onPick: (it: MadeItem) => void;
  /** the tile's accessible name ("Use red coat") */
  label: (it: MadeItem) => string;
  /** Library tiles drag onto the canvas or a step's slot; a picker's never do */
  drag?: boolean;
  /** the item chosen (a picker's option is selected) */
  chosen?: string | null;
  /** an item about to be used (pressed, clicked): the canvas knows it by id */
  onSeen?: (it: MadeItem) => void;
}

/** The days' labels: "Today", "Yesterday", "Sat 31 Oct" (made-days). */
function dayWords(day: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  return m ? dayLabel(new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))) : "Undated";
}

/** What a list needs from its box: its tiles' columns and its rows' heights (px),
 *  from the engine's own sizes — measured on probes, never typed here. */
function useGrid(list: React.RefObject<HTMLDivElement | null>, probe: React.RefObject<HTMLDivElement | null>) {
  const [g, setG] = useState({ w: 0, h: 0, cols: 3, tile: 96, head: 32, row: 132 });
  useLayoutEffect(() => {
    const el = list.current;
    const pr = probe.current;
    if (!el || !pr) return undefined;
    const measure = () => {
      const w = el.clientWidth;
      const h = el.clientHeight;
      const min = (pr.querySelector(".slib-probe-tile") as HTMLElement | null)?.offsetWidth || 88;
      const gap = (pr.querySelector(".slib-probe-gap") as HTMLElement | null)?.offsetWidth || 4;
      const name = (pr.querySelector(".slib-name") as HTMLElement | null)?.offsetHeight || 20;
      const head = (pr.querySelector(".slib-head") as HTMLElement | null)?.offsetHeight || 32;
      const cols = w ? Math.max(2, Math.floor((w + gap) / (min + gap))) : 3;
      const tile = w ? (w - gap * (cols - 1)) / cols : 96;
      const next = { w, h, cols, tile, head, row: Math.ceil(tile + gap + name + gap) };
      setG((cur) => (Object.entries(next).every(([k, v]) => cur[k as keyof typeof cur] === v) ? cur : next));
    };
    measure();
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    ro?.observe(el);
    return () => ro?.disconnect();
  }, [list, probe]);
  return g;
}

/** ONE TILE — memoised: a scroll frame re-lays the rows, and a tile already drawn (same
 *  item, same size) is not drawn again; only the rows that come into view are new work. */
const Tile = memo(function Tile({ it, px, pick, listbox }: { it: MadeItem; px: number; pick: LibraryPick; listbox: boolean }) {
  const name = it.name || "without a name";
  const title = it.read_only ? `${name} · from normal okuro` : name;
  const body = (
    <>
      <MadeThumb item={it} px={px} />
      <span className="slib-name type-small">{name}</span>
    </>
  );
  const use = () => {
    pick.onSeen?.(it);
    pick.onPick(it);
  };
  if (listbox) {
    return (
      <button type="button" role="option" aria-selected={pick.chosen === it.id} aria-label={pick.label(it)}
        title={title} className="slib-tile" data-item={it.id}
        data-okuro-member="ui:studio.library-items" data-okuro-value={name} onClick={use}>
        {body}
      </button>
    );
  }
  return (
    <button type="button" aria-label={pick.label(it)} title={title}
      className="slib-tile" data-drag={pick.drag ? "" : undefined} data-item={it.id} data-media={fileMedia(it) ?? undefined}
      data-okuro-member="ui:studio.library-items" data-okuro-value={name}
      onPointerDown={pick.drag ? (e) => {
        pick.onSeen?.(it);
        pressToDrag(e, () => ({ what: { items: [{ id: it.id }] }, label: name, media: fileMedia(it) ?? undefined }));
      } : undefined}
      onClick={use}>
      {body}
    </button>
  );
});

/** Rows drawn beyond the screen's edge on each side (a fast flick never shows a gap). */
const OVERSCAN = 4;
/** A box jsdom (no layout) gives no height: lay out as if it were this tall. */
const NO_LAYOUT_H = 800;

/** The list: every row laid out from the day runs; the rows on screen drawn. */
function LibraryList({ head, viewKey, pick, label, listbox, compact }: {
  /** the view's first page and index (useLibraryHead): the layout of every row */
  head: LibraryHead;
  /** which view it shows: a new one starts at its top */
  viewKey: string;
  pick: LibraryPick;
  label: string;
  listbox: boolean;
  compact: boolean;
}) {
  const list = useRef<HTMLDivElement>(null);
  const probe = useRef<HTMLDivElement>(null);
  const g = useGrid(list, probe);
  // CO-PRESENCE: the list is one target; each tile is a member, by its name. ONE ref for
  // the list's life: an inline ref callback is a new ref on every render, and a scroll
  // frame renders — the target would be dropped and registered again each frame
  const { ref: coListRef } = useCopresenceTarget("ui:studio.library-items", "Made items");
  const listRef = useCallback((el: HTMLDivElement | null) => {
    list.current = el;
    return coListRef(el);
  }, [coListRef]);
  const [top, setTop] = useState(0);
  const frame = useRef<number | null>(null);
  // the pages it shows are read here: a scroll re-renders this list, never the bar above it
  const { itemAt, show } = useLibraryPages(head);
  const layout = useMemo(() => libraryRows(head.days, g.cols, g.head, g.row), [head.days, g.cols, g.head, g.row]);
  const viewH = g.h || NO_LAYOUT_H;
  const [from, to] = rowsIn(layout.rows, top, top + viewH);
  const a = Math.max(0, from - OVERSCAN);
  const z = Math.min(layout.rows.length, to + OVERSCAN);
  const shown = layout.rows.slice(a, z);
  const firstItem = shown.find((r) => !r.head)?.first ?? 0;
  const lastRow = [...shown].reverse().find((r) => !r.head);
  const lastItem = lastRow ? lastRow.first + lastRow.count - 1 : firstItem;
  useEffect(() => {
    show(firstItem, lastItem);
  }, [show, firstItem, lastItem]);
  // a new view starts at its top
  useEffect(() => {
    if (list.current) list.current.scrollTop = 0;
    setTop(0);
  }, [viewKey]);
  useEffect(() => () => {
    if (frame.current !== null) cancelAnimationFrame(frame.current);
  }, []);
  const onScroll = () => {
    if (frame.current !== null) return;
    frame.current = requestAnimationFrame(() => {
      frame.current = null;
      setTop(list.current?.scrollTop ?? 0);
    });
  };
  return (
    <div ref={listRef} className={`slib-list nowheel${compact ? " slib-compact" : ""}`} onScroll={onScroll}
      role={listbox ? "listbox" : "group"} aria-label={label} aria-busy={head.loading || undefined}
      data-okuro-members={MEMBERS}>
      <div ref={probe} className="slib-probe" aria-hidden="true">
        <span className="slib-probe-tile" />
        <span className="slib-probe-gap" />
        <span className="slib-name type-small">probe</span>
        <span className="slib-head"><span className="type-label">probe</span></span>
      </div>
      <div className="slib-sizer" style={{ height: layout.height }}>
        {shown.map((r) => (r.head ? (
          <div key={`h${r.first}-${r.day}`} className="slib-head slib-row" style={{ top: r.top, height: r.height }}>
            <span className="type-label text-fg">{dayWords(head.days[r.day]?.day ?? "")}</span>
            <span className="type-label text-fg-subtle">{r.count}</span>
          </div>
        ) : (
          <div key={`r${r.first}`} className="slib-row slib-tiles" role="presentation"
            style={{ top: r.top, height: r.height, ["--slib-cols" as string]: g.cols }}>
            {Array.from({ length: r.count }, (_, k) => {
              const it = itemAt(r.first + k);
              return it
                ? <Tile key={r.first + k} it={it} px={g.tile} pick={pick} listbox={listbox} />
                : <span key={r.first + k} className="slib-tile slib-wait" aria-hidden="true"><span className="slib-wait-box" /></span>;
            })}
          </div>
        )))}
      </div>
      {head.ready && !head.total && <p className="slib-empty type-small text-fg-subtle">Nothing here yet.</p>}
      {head.loading && !head.ready && <p className="slib-empty type-small text-fg-subtle">Loading…</p>}
      {head.error && <p className="slib-empty type-small text-warning" role="alert">{head.error}</p>}
    </div>
  );
}

/** THE MADE LIBRARY: search, kind chips with counts, a folder, the list by day.
 *  `kinds` = the chips offered (a picture input takes no words); `fixed` = one kind
 *  only, no chips (a shot starts from a picture). */
export const MadeLibrary = memo(function MadeLibrary({ scope, pick, label, kinds, fixed, compact = false, hint, actions, active = true }: {
  scope: string;
  pick: LibraryPick;
  /** the list's accessible name ("From Made", "Your results") */
  label: string;
  kinds?: readonly LibraryKind[];
  fixed?: LibraryKind;
  /** a picker inside a node or a card: a shorter list */
  compact?: boolean;
  /** the tab's one short line */
  hint?: string;
  /** beside the search: the tab's own few buttons (Read a file, Read words) */
  actions?: ReactNode;
  /** false while its panel is closed: nothing is read or drawn (the panel stays mounted) */
  active?: boolean;
}) {
  const offered = useMemo(() => LIBRARY_KINDS.filter((k) => !kinds || kinds.includes(k.id)), [kinds]);
  const [kind, setKind] = useState<LibraryKind | null>(fixed ?? null);
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [folder, setFolder] = useState<string | null>(null);
  // the words are asked for once typing pauses
  useEffect(() => {
    const t = window.setTimeout(() => setQ(typed), 250);
    return () => window.clearTimeout(t);
  }, [typed]);
  const view: LibraryView = { kind: fixed ?? kind, q, folder };
  const lib = useLibraryHead(view, scope, active);
  const tree = useQuery({
    queryKey: ["made", "folders", "studio", scope], queryFn: () => madeFoldersApi.tree(), staleTime: 60_000, enabled: active,
  });
  // an answer of another shape (an older server) has no folders
  const folderList = useMemo(() => (Array.isArray(tree.data?.folders) ? tree.data.folders : []), [tree.data]);
  const folders = useMemo(() => folderOrder(folderLevels(folderList, "newest")), [folderList]);
  const folderOptions = useMemo(() => folders.map(({ f, depth }) => (
    <option key={f.id} value={`${DEEP_FOLDER}${f.id}`}>{`${"· ".repeat(depth)}${folderTitle(f).title}`}</option>
  )), [folders]);
  // the chips' counts from the view's index; "every kind" is the sum the list lays out
  // when no kind is chosen — so it never jumps once a kind is
  const [allN, setAllN] = useState<number | null>(null);
  useEffect(() => {
    if (lib.ready && !view.kind) setAllN(lib.total);
  }, [lib.ready, lib.total, view.kind]);
  return (
    <div className={`slib${compact ? " slib-is-compact" : ""}`} data-fill={compact ? undefined : ""} role="group" aria-label={label}
      data-okuro-members={MEMBERS}>
      {hint && <p className="slib-hint type-label text-fg-subtle">{hint}</p>}
      <div className="slib-bar">
        <div className="slib-find">
          <label className="slib-search">
            <Search aria-hidden="true" className="slib-search-icon" />
            <input type="search" value={typed} onChange={(e) => setTyped(e.currentTarget.value)}
              placeholder="Search Made" aria-label="Search Made" className="sws-field type-small" />
          </label>
          {actions}
        </div>
        <div className="slib-filters">
        {!fixed && (
          <div className="slib-kinds" role="group" aria-label="Kinds">
            <Button type="button" size="sm" variant={kind === null ? "secondary" : "ghost"} aria-pressed={kind === null}
              className="slib-kind type-label" onClick={() => setKind(null)}>
              All <span className="slib-n text-fg-subtle">{allN ?? ""}</span>
            </Button>
            {offered.map((k) => {
              const n = lib.media?.[k.id];
              return (
                <Button key={k.id} type="button" size="sm" variant={kind === k.id ? "secondary" : "ghost"} aria-pressed={kind === k.id}
                  aria-label={n != null ? `${KIND_WORD[k.id]}, ${n}` : KIND_WORD[k.id]}
                  className="slib-kind type-label" onClick={() => setKind(kind === k.id ? null : k.id)}>
                  {KIND_WORD[k.id]} <span className="slib-n text-fg-subtle">{n ?? ""}</span>
                </Button>
              );
            })}
          </div>
        )}
        {/* drawn from the start (its folders arrive into it): a late select would push the list down */}
        {!compact && (
          <select aria-label="Made folder" className="sws-field slib-folder type-small" value={folder ?? ""}
            onChange={(e) => setFolder(e.currentTarget.value || null)}>
            <option value="">All of Made</option>
            <option value="none">In no folder</option>
            {folderOptions}
          </select>
        )}
        </div>
      </div>
      <LibraryList head={lib} viewKey={`${view.kind ?? ""}|${q}|${folder ?? ""}`} pick={pick}
        label={pick.drag ? "Made, by day" : label} listbox={!pick.drag} compact={compact} />
    </div>
  );
});

/** The catalogue's groups: every step that makes something, by what it makes, in
 *  the library's kind order (a medium it does not know goes last, by its own word). */
export function stepGroups(palette: readonly PaletteEntry[]): { media: string; word: string; steps: PaletteEntry[] }[] {
  const order: string[] = LIBRARY_KINDS.map((k) => k.id);
  const by = new Map<string, PaletteEntry[]>();
  for (const p of palette) {
    if (!p.output) continue;
    (by.get(p.output) ?? by.set(p.output, []).get(p.output)!).push(p);
  }
  const rank = (m: string) => (order.includes(m) ? order.indexOf(m) : order.length);
  return [...by.entries()]
    .sort(([x], [y]) => rank(x) - rank(y) || x.localeCompare(y))
    .map(([media, steps]) => ({ media, word: MEDIA_WORD[media] ?? media, steps }));
}

/** What a step takes and makes: "words + picture → clip". */
function flowWords(p: PaletteEntry): string {
  const ins = [...new Set(p.inputs.map((i) => MEDIA_WORD[i.media] ?? i.media))];
  return `${ins.length ? ins.join(" + ") : "nothing"} → ${p.output ? MEDIA_WORD[p.output] ?? p.output : "nothing"}`;
}

/** Its measured time here, Quick (else Best) — never a guess. */
function timeWords(p: PaletteEntry): string {
  const s = p.seconds?.quick ?? p.seconds?.best ?? null;
  return s != null ? aboutTime(s) : "not timed yet";
}

/** Its models by name: two, then how many more. */
function modelWords(p: PaletteEntry): string {
  const m = p.models ?? [];
  if (!m.length) return "no model yet";
  return m.length <= 2 ? m.join(", ") : `${m.slice(0, 2).join(", ")} +${m.length - 2}`;
}

/** THE STEP CATALOGUE: every live Module, grouped by what it makes. */
export const StepCatalogue = memo(function StepCatalogue({ palette, onAdd, stepsRef }: {
  palette: readonly PaletteEntry[];
  /** a click adds the step at the free spot (the toolbar's "Add a step" does the same) */
  onAdd: (module: string) => void;
  /** co-presence: the catalogue is ui:studio.add-step, its steps its members */
  stepsRef?: (el: HTMLElement | null) => void;
}) {
  const groups = useMemo(() => stepGroups(palette), [palette]);
  return (
    <div ref={stepsRef} className="slib-steps" role="group" aria-label="Steps you can add" data-okuro-members="button">
      <p className="type-label text-fg-subtle">Drag onto the canvas, or click to add.</p>
      {groups.map((g) => (
        <section key={g.media} className="slib-step-group" aria-label={`Makes ${g.word}`}>
          <h3 className="slib-group-head type-label text-fg">
            Makes {g.word} <span className="text-fg-subtle">{g.steps.length}</span>
          </h3>
          {g.steps.map((p) => {
            const says = p.runnable ? p.readiness.news?.says ?? "Ready" : p.readiness.says;
            return (
              <button key={p.module} type="button" className="slib-step" data-step={p.module}
                data-okuro-member="ui:studio.add-step" data-okuro-value={p.name}
                aria-label={`${p.name}: ${moduleWords(p)}`} title={moduleWords(p)} data-ready={p.runnable ? "" : undefined}
                onPointerDown={(e) => pressToDrag(e, () => ({ what: { step: p.module }, label: p.name }))}
                onClick={() => onAdd(p.module)}>
                <span className="slib-step-top">
                  <span className="type-small text-fg">{p.name}</span>
                  <span className={`type-label ${p.runnable ? "text-fg-subtle" : "text-warning"}`} title={says}>{says}</span>
                </span>
                <span className="type-label text-fg-secondary">{flowWords(p)}</span>
                <span className="slib-step-facts type-label text-fg-subtle">
                  <span className="slib-step-models">{modelWords(p)}</span>
                  <span>{timeWords(p)}</span>
                </span>
              </button>
            );
          })}
        </section>
      ))}
    </div>
  );
});
