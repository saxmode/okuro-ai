// <!-- AGENT_HEADER
// role: code
// purpose: THE MEDIA NODE — okuro Studio's one node pattern (design v2, owner
//   answers 2026-11-24), as a node type on the shared graph canvas (Q9 A).
//   The medium is the hero; inputs sit on the left edge, outputs on the right,
//   each in its kind's colour from the engine's media set (--media-<kind>,
//   Q8 A) with its name beside it; title full width to the close icon; the
//   model as secondary information on the glass bar; no action icons of its own.
//   A SOURCE holds a Library item (outputs only, no Run, no model — Q15 A); a
//   MAKER makes its item with a model. Everything it shows arrives as data; the
//   node holds no graph state of its own. A property output opens what okuro
//   read in it (owner Q7 C); "+ Property" adds his own word (Q10 B) — both as a
//   task that takes the whole node: the choices, a few lines, or a text to write.
//   Dots sit where their words are: on an empty maker beside its explanation
//   rows, otherwise evenly between the glass bars (never under one) — measured
//   from the node's own layout, so any kit's type size lines up; the node grows
//   when its dots need more room. Every dot is a keyboard stop: Enter on an
//   output, then Enter on an input connects (React Flow's click-connect); Esc
//   cancels; a click on a filled input disconnects it. A task (Replace, the
//   versions, the model list) takes the whole node and pages, never scrolls.
//   THREE LAYERS (owner 2026-11-19 "the medium is the hero. everything else only
//   on demand, or if no medium is there"; 11-21 "the cross … close the backside
//   of the node not remove it"; 11-23 "a task takes the node"; his Media Node
//   Canvas, Anatomy): REST = the medium only (a wired dot is its wire's end; a
//   node that needs him shows one signal dot); FOCUS (one click) = the glass bars
//   grow in — title + ✕ and the model; its functions (Run · Replace · Duplicate ·
//   Download · Delete) are the page's Dock, flown to it (component.dock, owner
//   2026-11-26 2A) — and the ports show their words beside the edge, outside
//   the node; BACK (one task) = the title bar and the task, no ports, no words.
//   ✕ and Esc step one layer back and never remove; Delete removes.
//   A CHOICE beside the model (Studio's quality, owner 2026-11-25 look 0A: "Cobijada
//   H3 · Quick ▾"): in focus it names what the node runs at; pressed, it opens a menu
//   of its options and one line under them (what Best changes for that model).
// AGENT_HEADER_END -->
import { Handle, Position, useStore, useStoreApi, useUpdateNodeInternals, type NodeProps } from "@xyflow/react";
import { ChevronDown, ChevronLeft, ChevronRight, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** The kinds the media set colours (engine `--media-<kind>`). Mask and depth
 *  are pictures to a wire and take the image colour (owner, Q8 A). */
export type MediaKind = "image" | "film" | "sound" | "text" | "3d"
  | "character" | "clothing" | "lighting" | "scene" | "angle" | "motion";

/** What a file IS on the server (Made's `media`) → the kind it is painted as. */
export function kindOf(media: string | null | undefined): MediaKind {
  if (media === "video") return "film";
  if (media === "audio") return "sound";
  if (media === "text") return "text";
  if (media === "3d") return "3d";
  return "image";
}

export const mediaColour = (kind: MediaKind) => `var(--media-${kind})`;

export interface MediaPort {
  /** the server's port id (`image`, `text`, `end_image` …); `out` for the item */
  id: string;
  label: string;
  kind: MediaKind;
  required: boolean;
  /** what it means, shown on an empty node beside its port */
  meaning: string;
  connected: boolean;
  /** an output that opens what okuro read in it (a property, owner Q7 C) */
  onOpen?: () => void;
  /** while a connection is being made (§3b Connecting): it takes it ("ok", lit) or not ("off", dimmed) */
  link?: "ok" | "off" | null;
}

export type MediaState = "empty" | "ready" | "queued" | "running" | "failed" | "done" | "unavailable";

/** A choice beside the model on the focus bar, opened as a menu (Studio: the node's quality). */
export interface MediaChoice {
  /** what the menu is about ("Quality") */
  name: string;
  /** what it shows beside the model: the option it runs at ("Quick") */
  label: string;
  /** the option picked in the menu ("flow": it follows the flow) */
  value: string;
  options: { value: string; label: string }[];
  /** one line under the options: what Best changes for this model */
  note?: string | null;
  onChange: (value: string) => void;
}

export interface MediaNodeData extends Record<string, unknown> {
  role: "source" | "maker" | "text";
  title: string;
  /** what shows edge to edge: a picture, a clip, or words */
  medium: { url?: string | null; media: string; text?: string | null } | null;
  /** maker: the model it runs (secondary information); null = none picked */
  model: string | null;
  /** its models; `note` = what one waits for ("waiting for the graphics card"): picked all
   *  the same — the node keeps it and its Run waits */
  models: { id: string; name: string; note?: string }[];
  /** why a maker cannot make now, in the server's readiness words; null = it can */
  says?: string | null;
  inputs: MediaPort[];
  outputs: MediaPort[];
  state: MediaState;
  pct: number | null;
  /** failed / unavailable / missing inputs: the one sentence that says why */
  note: string | null;
  /** a maker's required inputs with nothing connected ("Needs Start frame", Q16.2): Run
   *  stays off and says so in EVERY state — a node with a version (made or picked by
   *  Replace) still needs its inputs to run again */
  needs?: string | null;
  /** the node the current run is on (owner, Q11: "a highlighted node, where the current run stays") */
  highlight: boolean;
  onRun?: () => void;
  /** Delete: the node and its wires go */
  onRemove?: () => void;
  /** ✕ / Esc: one layer back — a task closes (back → focus), else the node returns to rest.
   *  Never removes (owner 2026-11-21). */
  onClose?: () => void;
  onDuplicate?: () => void;
  onDownload?: () => void;
  onModel?: (id: string) => void;
  /** the model list's last row: "Find a model…" (design v2 §3a #7) */
  onFindModel?: () => void;
  /** a maker: the choice beside its model (Studio: its quality, look 0A); null = none */
  quality?: MediaChoice | null;
  /** a filled input clicked: its connection goes (§3c) */
  onDisconnect?: (input: string) => void;
  /** a click or Enter on one of this node's dots while a connection waits for its other
   *  end: the page's one resolver answers (connects, or says why not). True = handled. */
  onLinkEnd?: (port: string) => boolean;
  onText?: (text: string) => void;
  /** a source: swap its item for another from the Library (owner Q5) */
  onReplace?: () => void;
  /** a source okuro reads: "+ Property" — his own word, read from the item (owner Q10 B) */
  onAddProperty?: () => void;
  /** a maker's versions: every run adds one (owner Q12 A) — "3 of 20", flip, Show all */
  versions?: { at: number; total: number; onPrev: () => void; onNext: () => void; onShowAll: () => void } | null;
  /** an open task takes the whole node (owner 2026-11-23); other nodes dim */
  task?: PickerTask | null;
  /** another node's task is open: this one gives the space away */
  dim?: boolean;
  /** a word on the medium: "From normal" (an isolation reads normal items, read-only) */
  mark?: string | null;
}

/** A choice inside the node: the Library to Replace from, or a maker's versions (Show all). */
export interface PickerTask {
  title: string;
  search?: { value: string; placeholder: string; onChange: (q: string) => void } | null;
  choices: { id: string; url: string; media: string; name: string; current: boolean }[];
  /** "Showing 12 of 4,333" — the true total */
  count: string;
  /** buttons beside Done: Keep this version, Compare two … */
  actions?: { label: string; on: () => void; pressed?: boolean }[];
  /** comparing: the (up to) two picked choices shown large, side by side */
  compared?: { id: string; url: string; media: string; name: string }[];
  /** the list comes a page at a time from the server (`count` says which); absent =
   *  every choice is here and the node pages them itself */
  paging?: { onPrev: (() => void) | null; onNext: (() => void) | null } | null;
  /** a few lines to read first: what okuro read */
  lines?: string[];
  /** a text written in place: a property's words that move on, a new property's word */
  write?: { value: string; label: string; placeholder: string; multiline: boolean; maxLength?: number;
    onChange: (v: string) => void } | null;
  onChoose: (id: string) => void;
  onDone: () => void;
}

/** Choices a task shows at once (four rows of three on a 560 px task). */
export const TASK_PAGE = 12;

/** Previous / Next inside a task: a long list pages, a node never scrolls (§3c). */
function Pages({ onPrev, onNext }: { onPrev: (() => void) | null; onNext: (() => void) | null }) {
  if (!onPrev && !onNext) return null;
  return (
    <span className="media-node-pages">
      <button type="button" className="media-node-done type-small text-fg" disabled={!onPrev} aria-label="Previous page"
        data-okuro-member="ui:studio.media-picker" data-okuro-value="Previous page"
        onClick={(e) => { e.stopPropagation(); onPrev?.(); }}><ChevronLeft /></button>
      <button type="button" className="media-node-done type-small text-fg" disabled={!onNext} aria-label="Next page"
        data-okuro-member="ui:studio.media-picker" data-okuro-value="Next page"
        onClick={(e) => { e.stopPropagation(); onNext?.(); }}><ChevronRight /></button>
    </span>
  );
}

function Picker({ t }: { t: PickerTask }) {
  const { ref: coPickRef } = useCopresenceTarget("ui:studio.media-picker", "Choose an item");
  const { ref: coSearchRef } = useCopresenceTarget("ui:studio.media-picker-search", "Search in the node");
  // a list that came whole (the versions) pages here; a server list pages itself (t.paging)
  const [page, setPage] = useState(0);
  const local = !t.paging && t.choices.length > TASK_PAGE;
  const pages = Math.ceil(t.choices.length / TASK_PAGE);
  const at = Math.min(page, Math.max(0, pages - 1));
  const shown = local ? t.choices.slice(at * TASK_PAGE, (at + 1) * TASK_PAGE) : t.choices;
  const count = local ? `${at * TASK_PAGE + 1}–${at * TASK_PAGE + shown.length} of ${t.count}` : t.count;
  const nav = t.paging ?? (local ? { onPrev: at > 0 ? () => setPage(at - 1) : null, onNext: at < pages - 1 ? () => setPage(at + 1) : null } : null);
  const { ref: coWriteRef } = useCopresenceTarget("ui:studio.media-write", "Write in the node");
  const w = t.write;
  return (
    <div className="media-node-task nodrag nowheel">
      <span className="media-node-task-name type-label text-fg-muted">{t.title}</span>
      {(t.lines ?? []).map((line) => <p key={line} className="media-node-line type-small text-fg-muted">{line}</p>)}
      {w && (w.multiline ? (
        <textarea ref={coWriteRef as React.Ref<HTMLTextAreaElement>} className="media-node-write type-body text-fg" value={w.value}
          placeholder={w.placeholder} aria-label={w.label} maxLength={w.maxLength} autoFocus
          onChange={(e) => w.onChange(e.target.value)} />
      ) : (
        <input ref={coWriteRef as React.Ref<HTMLInputElement>} className="media-node-search type-body text-fg" value={w.value}
          placeholder={w.placeholder} aria-label={w.label} maxLength={w.maxLength} autoFocus
          onChange={(e) => w.onChange(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") t.onDone(); }} />
      ))}
      {t.search && (
        <input ref={coSearchRef as React.Ref<HTMLInputElement>} className="media-node-search type-body text-fg" value={t.search.value} placeholder={t.search.placeholder}
          aria-label={t.search.placeholder} onChange={(e) => t.search?.onChange(e.target.value)} />
      )}
      {t.compared && t.compared.length > 0 && (
        <div className="media-node-compare">
          {t.compared.map((c) => (
            <figure key={c.id}>
              {c.media === "video" ? <video src={c.url} autoPlay loop muted playsInline /> : <img src={c.url} alt={c.name} draggable={false} />}
              <figcaption className="type-small text-fg-muted">{c.name}</figcaption>
            </figure>
          ))}
        </div>
      )}
      <ul ref={coPickRef as React.Ref<HTMLUListElement>} data-okuro-members="button" className="media-node-choices">
        {shown.map((c) => (
          <li key={c.id}>
            <button type="button" className="media-node-choice" aria-pressed={c.current} title={c.name}
              data-okuro-member="ui:studio.media-picker" data-okuro-value={c.name}
              onClick={(e) => { e.stopPropagation(); t.onChoose(c.id); }}>
              {c.media === "video" ? <video src={c.url} muted playsInline preload="metadata" /> : <img src={c.url} alt={c.name} draggable={false} />}
            </button>
          </li>
        ))}
      </ul>
      <span className="media-node-task-foot">
        <span className="type-small text-fg-muted">{count}</span>
        {nav && <Pages onPrev={nav.onPrev} onNext={nav.onNext} />}
        {(t.actions ?? []).map((a) => (
          <button key={a.label} type="button" className="media-node-done type-small text-fg" aria-pressed={a.pressed}
            data-okuro-member="ui:studio.media-picker" data-okuro-value={a.label}
            onClick={(e) => { e.stopPropagation(); a.on(); }}>{a.label}</button>
        ))}
        <button type="button" className="media-node-done type-small text-fg" data-okuro-member="ui:studio.media-picker" data-okuro-value="Done"
          onClick={(e) => { e.stopPropagation(); t.onDone(); }}>Done</button>
      </span>
    </div>
  );
}

const STATE_WORD: Partial<Record<MediaState, string>> = {
  queued: "Waiting for graphics card",
  running: "Running",
  failed: "Failed",
  unavailable: "No model for this yet",
};

/** An icon action. `member` = the registered group it belongs to (okuro can point at it). */
function IconAction({ label, member, onClick, disabled, children }: {
  label: string; member: string; onClick?: () => void; disabled?: boolean; children: React.ReactNode;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button type="button" variant="ghost" size="icon-sm" aria-label={label} disabled={disabled}
          data-okuro-member={member} data-okuro-value={label}
          className="nodrag" onClick={(e) => { e.stopPropagation(); onClick?.(); }}>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/** The choice beside the model: "Quick ▾" — a menu of its options and the one line under them. */
function ChoiceMenu({ c }: { c: MediaChoice }) {
  const { ref: coChoiceRef } = useCopresenceTarget("ui:studio.media-quality", "Quality");
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button ref={coChoiceRef as React.Ref<HTMLButtonElement>} type="button" className="media-node-quality nodrag type-label text-fg"
          aria-label={`${c.name}: ${c.label}`} title={c.note ?? undefined} onClick={(e) => e.stopPropagation()}>
          {c.label}
          <ChevronDown className="media-node-model-chev" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      {/* the menu is portalled: a click in it never reaches the node or the canvas under it, and its
          Esc closes the menu only — one layer back, the node stays in focus (owner 2026-11-21) */}
      <DropdownMenuContent align="start" onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => { if (e.key === "Escape") e.stopPropagation(); }}>
        <DropdownMenuLabel>{c.name}</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={c.value} onValueChange={c.onChange}>
          {c.options.map((o) => <DropdownMenuRadioItem key={o.value} value={o.value}>{o.label}</DropdownMenuRadioItem>)}
        </DropdownMenuRadioGroup>
        {c.note && (
          <>
            <DropdownMenuSeparator />
            <p className="media-node-quality-note type-small text-fg-muted">{c.note}</p>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** One dot and its words. Every dot is a keyboard stop (Enter = React Flow's
 *  click-connect: an output, then an input); a FILLED input clicked disconnects —
 *  unless a click-connect is on its way here, which then replaces it (§3c). Only
 *  an input says "optional": an output is never optional. */
function Port({ p, side, top, words, wired, onDisconnect, onLinkEnd }: { p: MediaPort; side: "in" | "out"; top: number;
  /** a wire ends here (any wire on the canvas, in or out): at rest the dot is that wire's end */
  wired: boolean;
  /** its words show: in focus, or while a connection it takes is being made (Connecting) */
  words: boolean;
  onDisconnect?: (id: string) => void; onLinkEnd?: (id: string) => boolean }) {
  const store = useStoreApi();
  const colour = mediaColour(p.kind);
  const filled = side === "in" && p.connected && !!onDisconnect;
  const said = side === "in" ? `${p.label}${p.required ? "" : ", optional"}${filled ? ", connected — press to disconnect" : ""}` : `${p.label}, output`;
  const word = `${p.label}${side === "in" && !p.required ? " · optional" : ""}`;
  return (
    <>
      <Handle id={p.id} type={side === "in" ? "target" : "source"}
        position={side === "in" ? Position.Left : Position.Right}
        className={`media-node-dot${wired ? " is-wired" : ""}${p.link ? ` is-${p.link}` : ""}`} tabIndex={0} role="button" aria-label={said}
        data-okuro-member="ui:studio.media-ports" data-okuro-value={p.label}
        style={{ top, borderColor: colour, background: p.connected ? colour : "var(--color-surface)" }}
        onClickCapture={(e) => {
          // the other end of a connection started by a click or Enter: the page resolves it (O1)
          if (store.getState().connectionClickStartHandle) {
            if (onLinkEnd?.(p.id)) e.stopPropagation();
            return;
          }
          if (filled) { e.stopPropagation(); onDisconnect?.(p.id); }
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault(); e.stopPropagation();
            (e.currentTarget as HTMLElement).click();
          } else if (e.key === "Escape" && store.getState().connectionClickStartHandle) {
            e.stopPropagation();
            store.setState({ connectionClickStartHandle: null });
          }
        }} />
      {/* the words sit BESIDE the edge, outside the node (his canvas, Anatomy 2–4): never over the medium */}
      {words && (p.onOpen ? (
        <button type="button" className={`media-node-port media-node-port-${side} media-node-port-open nodrag type-label text-fg${p.link ? ` is-${p.link}` : ""}`}
          style={{ top, "--port": colour } as React.CSSProperties} title={`${word} — open what okuro read`}
          data-okuro-member="ui:studio.media-property" data-okuro-value={p.label}
          onClick={(e) => { e.stopPropagation(); p.onOpen?.(); }}>{word}</button>
      ) : (
        <span className={`media-node-port media-node-port-${side} type-label text-fg${p.link ? ` is-${p.link}` : ""}`}
          style={{ top, "--port": colour } as React.CSSProperties} title={word}>{word}</span>
      ))}
    </>
  );
}

/** A textarea as tall as its words: it grows while you type, never scrolls (F11). */
function grow(el: HTMLTextAreaElement | null) {
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${el.scrollHeight}px`;
}

/** Where in the words a press landed (the view holds them as one text node), or null: not on them. */
function caretOffset(x: number, y: number, root: HTMLElement): number | null {
  const doc = document as Document & {
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
    caretRangeFromPoint?: (x: number, y: number) => Range | null;
  };
  const pos = doc.caretPositionFromPoint?.(x, y);
  const range = pos ? null : doc.caretRangeFromPoint?.(x, y);
  const node = pos?.offsetNode ?? range?.startContainer;
  const at = pos?.offset ?? range?.startOffset;
  return node && at != null && node.nodeType === Node.TEXT_NODE && root.contains(node) ? at : null;
}

function Medium({ d }: { d: MediaNodeData }) {
  const [editing, setEditing] = useState(false);
  // a press on the words puts the caret where it landed, as any text field does (a press past them: the end)
  const caret = useRef<number | null>(null);
  const { ref: coTextRef } = useCopresenceTarget("ui:studio.media-text", "Text");
  const area = useRef<HTMLTextAreaElement | null>(null);
  const coAreaRef = useCallback((el: HTMLTextAreaElement | null) => {
    area.current = el;
    const off = coTextRef(el);
    return () => { area.current = null; off(); };
  }, [coTextRef]);
  useLayoutEffect(() => {
    const el = area.current;
    if (!editing || !el) return;
    grow(el);
    const at = Math.min(caret.current ?? el.value.length, el.value.length);
    el.setSelectionRange(at, at);
  }, [editing]);
  const m = d.medium;
  if (d.role === "text") {
    return editing ? (
      <textarea ref={coAreaRef} className="media-node-text nodrag nowheel type-body text-fg" autoFocus
        aria-label="Text" defaultValue={m?.text ?? ""} onInput={(e) => grow(e.currentTarget)}
        onBlur={(e) => { setEditing(false); d.onText?.(e.target.value); }} />
    ) : (
      // NOT nodrag (owner D1, 2026-11-22: "A lot of nodes aren't draggable"): the view covers the whole
      // node, so a drag on it moves the node (React Flow eats the click after a drag) and a press opens
      // the words; only the words being edited keep the press (the textarea above is nodrag)
      <button ref={coTextRef as React.Ref<HTMLButtonElement>} type="button" className="media-node-text media-node-text-view type-body text-fg"
        onClick={(e) => { caret.current = caretOffset(e.clientX, e.clientY, e.currentTarget); setEditing(true); }}>
        {/* at rest: his line breaks kept, whole lines, then "…" (the clamp is on the words, not the padded button) */}
        {m?.text?.trim() ? <span className="media-node-text-clamp">{m.text}</span> : <span className="text-fg-muted">Write here…</span>}
      </button>
    );
  }
  if (m?.url && m.media === "audio") {
    return (
      // the card moves the node (owner D1); only the player's own controls keep the press
      <div className="media-node-audio">
        <audio className="nodrag" src={m.url} controls preload="metadata" aria-label={d.title} />
      </div>
    );
  }
  // a maker's words (Text with a rewrite model, Describe): read-only, in the Text node's own view
  if (m?.media === "text") {
    return m.text?.trim()
      ? <div className="media-node-text media-node-text-view type-body text-fg"><span className="media-node-text-clamp">{m.text}</span></div>
      : null;
  }
  if (m?.url && m.media === "video") {
    return <video className="media-node-medium" src={m.url} autoPlay loop muted playsInline />;
  }
  if (m?.url) return <img className="media-node-medium" src={m.url} alt={d.title} draggable={false} />;
  return null;
}

interface Layout { ins: number[]; outs: number[]; min: number | null }
const same = (a: Layout | null, b: Layout) => !!a && a.min === b.min
  && a.ins.join() === b.ins.join() && a.outs.join() === b.outs.join();

/** One dot's share of the edge: a label's line plus air (labels sit outside, so this
 *  is only how close two dots may come). */
const PORT_PITCH = 26;

/** Where the dots go, read from the node's own layout (offset*, so the canvas zoom
 *  never enters). On an empty maker each input sits on its explanation row's first
 *  line. Otherwise the dots share the node's whole edge evenly — the SAME places at
 *  rest, in focus and under a task, so a wire never moves when the node changes
 *  layer — and the node asks for more height when its dots need it. */
function measure(body: HTMLElement, nIn: number, nOut: number): Layout {
  const top0 = body.offsetTop;
  const h = body.offsetHeight;
  const even = (n: number) => Array.from({ length: n }, (_, i) => Math.round(top0 + (h * (i + 0.5)) / n));
  const rows = Array.from(body.querySelectorAll<HTMLElement>(":scope > .media-node-face .media-node-explain > li"));
  const ins = rows.length && rows.length === nIn
    ? rows.map((li) => {
      const lh = parseFloat(getComputedStyle(li).lineHeight);
      // the row's top inside the body, through any positioned box between them
      let y = 0;
      for (let el: HTMLElement | null = li; el && el !== body; el = el.offsetParent as HTMLElement | null) y += el.offsetTop;
      return Math.round(top0 + y + (Number.isFinite(lh) ? lh / 2 : li.offsetHeight / 2));
    })
    : even(nIn);
  const n = Math.max(rows.length === nIn ? 0 : nIn, nOut);
  const need = n * PORT_PITCH + 16;
  return { ins, outs: even(nOut), min: need > 180 ? need : null };
}

/** The node's layer (owner 2026-11-19 / 11-21 / 11-23, his canvas): rest = the medium
 *  only; focus = the rest grows out of it; back = one task takes the node. */
export type MediaLayer = "rest" | "focus" | "back";

/** One node, every medium. React Flow node type `media`. */
export function MediaNode({ id, data, selected }: NodeProps) {
  const d = data as MediaNodeData;
  const [picking, setPicking] = useState(false);
  // the ports are this node's handles and they come and go (properties once okuro has
  // read the item, Last frame once a film is made, the inputs of another model): React
  // Flow learns of them only when told (xyflow: updateNodeInternals after adding or
  // removing handles) — else a new port can neither start nor take a connection
  const updateInternals = useUpdateNodeInternals();
  const handleSet = `${d.inputs.map((p) => p.id).join("|")}#${d.outputs.map((p) => p.id).join("|")}#${d.onAddProperty ? 1 : 0}`;
  useEffect(() => { updateInternals(id); }, [handleSet, updateInternals, id]);
  const { ref: coRemoveRef } = useCopresenceTarget("ui:studio.media-remove", "Back");
  const { ref: coVersionsRef } = useCopresenceTarget("ui:studio.media-versions", "Versions");
  const { ref: coModelRef } = useCopresenceTarget("ui:studio.media-model", "Model");
  const { ref: coModelsRef } = useCopresenceTarget("ui:studio.media-models", "Models");
  const { ref: coPortsRef } = useCopresenceTarget("ui:studio.media-ports", "Inputs and outputs");
  const { ref: coPropsRef } = useCopresenceTarget("ui:studio.media-property", "Properties");
  const hasMedium = !!(d.medium?.url || d.role === "text");
  // which of this node's dots a wire ends on, read from the canvas itself (a string, so a move re-renders nothing)
  const wiredKey = useStore((s) => s.edges.filter((e) => e.source === id || e.target === id)
    .map((e) => (e.source === id ? `out:${e.sourceHandle ?? ""}` : `in:${e.targetHandle ?? ""}`)).sort().join("|"));
  const wired = new Set(wiredKey.split("|"));
  // BACK: one task takes the node (Replace, versions, a property, the model list)
  const back = !!d.task || picking;
  const layer: MediaLayer = back ? "back" : selected ? "focus" : "rest";
  // a maker with nothing made yet: its face explains each input in a row (the rows ARE the dots' words)
  const empty = !hasMedium && d.role === "maker";
  const rows = empty && !back;
  // a picked model list closes when the node leaves focus (a click on the canvas)
  useEffect(() => { if (!selected && !d.task) setPicking(false); }, [selected, d.task]);
  // a maker that cannot make says why in the server's words (waiting for the card ≠ no model)
  const word = (d.state === "unavailable" && d.says) || STATE_WORD[d.state];
  const attention = d.state === "failed" || d.state === "unavailable";
  const bodyRef = useRef<HTMLDivElement>(null);
  const [layout, setLayout] = useState<Layout | null>(null);
  const nIn = d.inputs.length;
  // "+ Property" is one more row on the output side
  const nOut = d.outputs.length + (d.onAddProperty ? 1 : 0);
  const relayout = useCallback(() => {
    const body = bodyRef.current;
    if (!body) return;
    const next = measure(body, nIn, nOut);
    setLayout((prev) => (same(prev, next) ? prev : next));
  }, [nIn, nOut]);
  // after every render (a row wraps, a task opens, the words grow): cheap, and a no-op when nothing moved
  useLayoutEffect(relayout);
  useEffect(() => {
    const body = bodyRef.current;
    if (!body || typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(() => relayout());
    ro.observe(body);
    return () => ro.disconnect();
  }, [relayout]);
  // React Flow reads handle bounds once per measure: tell it the dots moved
  useEffect(() => { if (layout) updateInternals(id); }, [layout, id, updateInternals]);
  const at = (side: "ins" | "outs", i: number, n: number) => layout?.[side][i] ?? Math.round(((i + 0.5) * 180) / Math.max(1, n));
  const vars = (layout?.min ? { "--media-node-min": `${layout.min}px` } : {}) as React.CSSProperties;
  // a dot's words: in focus (not on an empty face, whose rows say them), or while it takes a connection
  const words = (p: MediaPort) => (layer === "focus" && !rows) || p.link === "ok";
  const close = () => d.onClose?.();
  // the model: a label at rest, the way to the model list in focus (in the foot; on an empty face, under its title)
  const modelButton = (
    <button ref={coModelRef as React.Ref<HTMLButtonElement>} type="button" className="media-node-model nodrag type-label text-fg"
      title={d.model ?? undefined} aria-expanded={picking} onClick={(e) => { e.stopPropagation(); setPicking(true); }}>
      {/* the node's state is said ONCE, by its note: this button names its model, or the way to one */}
      {d.model ?? (d.models.length ? "Pick a model" : d.onFindModel ? "Find a model…" : "Models")}
      <ChevronRight className="media-node-model-chev" aria-hidden="true" />
    </button>
  );
  // the model and, beside it, what it runs at (look 0A: "Cobijada H3 · Quick ▾")
  const modelLine = d.quality ? (
    <span className="media-node-model-line">
      {modelButton}
      <span className="type-label text-fg-muted" aria-hidden="true">·</span>
      <ChoiceMenu c={d.quality} />
    </span>
  ) : modelButton;

  const titleBar = (
    <div className="media-node-bar ds-blur-background">
      <span className="media-node-title type-body text-fg">{d.title}</span>
      <span ref={coRemoveRef as React.Ref<HTMLSpanElement>} data-okuro-members="button">
        <IconAction member="ui:studio.media-remove" label={back ? "Close" : "Back to the medium"}
          onClick={() => { if (picking && !d.task) setPicking(false); else close(); }}><X /></IconAction>
      </span>
    </div>
  );

  return (
    <TooltipProvider delayDuration={300}>
      <div className={`media-node is-${layer}${layer === "back" ? " is-focus" : ""}${d.highlight ? " is-running" : ""}${d.task ? " has-task" : ""}${d.dim ? " is-dim" : ""}${rows ? " has-rows" : ""}${empty ? " is-empty" : ""}`}
        data-role={d.role} data-state={d.state} data-layer={layer} style={vars}>
        <span ref={coPortsRef as React.Ref<HTMLSpanElement>} data-okuro-members=".react-flow__handle" className="media-node-ports">
          {d.inputs.map((p, i) => <Port key={p.id} p={p} side="in" top={at("ins", i, nIn)} words={words(p)} wired={p.connected || wired.has(`in:${p.id}`)} onDisconnect={d.onDisconnect} onLinkEnd={d.onLinkEnd} />)}
        </span>
        <div ref={bodyRef} className="media-node-body">
          {back ? (
            <>
              {titleBar}
              {d.task ? <Picker t={d.task} /> : (
                <ul ref={coModelsRef as React.Ref<HTMLUListElement>} data-okuro-members="button" className="media-node-models nodrag nowheel" aria-label="Models">
                  <li className="media-node-task-name type-label text-fg-muted">Model</li>
                  {d.models.map((m) => (
                    <li key={m.id}>
                      <button type="button" className="media-node-model-row type-body text-fg" aria-pressed={m.name === d.model}
                        title={m.note ? `${m.name} — ${m.note}: the node keeps it, its Run waits` : undefined}
                        onClick={(e) => { e.stopPropagation(); d.onModel?.(m.id); setPicking(false); }}>
                        {m.name}{m.note && <span className="text-fg-muted"> · {m.note}</span>}
                      </button>
                    </li>
                  ))}
                  {!d.models.length && <li className="type-small text-fg-muted">{d.says ?? "No model for this yet"}</li>}
                  {d.onFindModel && (
                    <li>
                      <button type="button" className="media-node-model-row type-body text-fg-muted"
                        onClick={(e) => { e.stopPropagation(); setPicking(false); d.onFindModel?.(); }}>
                        Find a model…
                      </button>
                    </li>
                  )}
                </ul>
              )}
            </>
          ) : (
            <>
              {empty ? (
                // NO MEDIUM YET: the node explains itself (principle 1, "or if no medium is there")
                <div className="media-node-face">
                  <div className="media-node-head">
                    <span className="media-node-title type-body text-fg">{d.title}</span>
                    {d.role === "maker" && (layer === "focus" ? modelLine
                      : <span className="type-label text-fg-muted">{d.model ?? (d.models.length ? "Pick a model" : (d.says ?? "No model for this yet"))}</span>)}
                  </div>
                  <ul className="media-node-explain" aria-label="What this node takes">
                    {d.inputs.map((p) => (
                      <li key={p.id} className="type-small text-fg-muted">
                        <span className="text-fg">{p.label}</span> · {p.connected ? "connected" : p.meaning}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : <Medium d={d} />}
              {/* RUNNING: progress sits on the medium, at every layer */}
              {(d.state === "running" || d.state === "queued") && (
                <div className="media-node-progress" role="status">
                  <span className="media-node-chip type-label text-fg ds-blur-background">{word}{d.state === "running" && d.pct != null ? ` · ${Math.round(d.pct)}%` : ""}</span>
                  {d.state === "running" && d.pct != null && <span className="media-node-progress-line"><i style={{ width: `${Math.max(0, Math.min(100, d.pct))}%` }} /></span>}
                </div>
              )}
              {/* REST: a node that needs him is one dot in the corner — the reason is in focus */}
              {layer === "rest" && attention && <span className={`media-node-signal is-${d.state}`} role="img" aria-label={word ?? "Needs you"} />}
              {layer === "focus" && (
                <>
                  {!empty && titleBar}
                  {empty && (
                    <span className="media-node-close" ref={coRemoveRef as React.Ref<HTMLSpanElement>} data-okuro-members="button">
                      <IconAction member="ui:studio.media-remove" label="Back to the medium" onClick={close}><X /></IconAction>
                    </span>
                  )}
                  {d.mark && <span className="media-node-mark type-label text-fg ds-blur-background">{d.mark}</span>}
                  {/* VERSIONS live on the medium, not in the icon row: ‹ 3 / 20 › — the number opens all of them */}
                  {d.versions && d.versions.total > 1 && (
                    <span ref={coVersionsRef as React.Ref<HTMLSpanElement>} data-okuro-members="button" className="media-node-takes ds-blur-background">
                      <IconAction member="ui:studio.media-versions" label="Previous version" onClick={d.versions.onPrev}
                        disabled={d.versions.at <= 1}><ChevronLeft /></IconAction>
                      <button type="button" className="media-node-takes-count nodrag type-label text-fg" title="Show all versions"
                        data-okuro-member="ui:studio.media-versions" data-okuro-value="Show all versions"
                        onClick={(e) => { e.stopPropagation(); d.versions?.onShowAll(); }}>{d.versions.at} / {d.versions.total}</button>
                      <IconAction member="ui:studio.media-versions" label="Next version" onClick={d.versions.onNext}
                        disabled={d.versions.at >= d.versions.total}><ChevronRight /></IconAction>
                    </span>
                  )}
                  {/* the node keeps its title and model; its functions are in the Dock (component.dock, owner 2A) */}
                  {((d.role === "maker" && !empty) || d.role === "text") && (
                    <div className="media-node-foot ds-blur-background">
                      {d.role === "maker" && modelLine}
                      {d.role === "text" && (d.onModel && d.models.length ? modelLine
                        : <span className="media-node-model type-label text-fg-muted">Written by you</span>)}
                    </div>
                  )}
                  {(d.note || (d.state === "unavailable" && d.says)) && attention && (
                    <p className="media-node-note type-small text-fg" role="alert">{d.note ? `${word}: ${d.note}` : word}</p>
                  )}
                </>
              )}
            </>
          )}
        </div>
        <span ref={coPropsRef as React.Ref<HTMLSpanElement>} data-okuro-members="button" className="media-node-outs">
          {d.outputs.map((p, i) => <Port key={p.id} p={p} side="out" top={at("outs", i, nOut)} words={words(p)} wired={wired.has(`out:${p.id}`)} onLinkEnd={d.onLinkEnd} />)}
          {d.onAddProperty && layer === "focus" && (
            <button type="button" className="media-node-port media-node-port-out media-node-port-open nodrag type-label text-fg-muted"
              style={{ top: at("outs", d.outputs.length, nOut) }}
              data-okuro-member="ui:studio.media-property" data-okuro-value="+ Property"
              onClick={(e) => { e.stopPropagation(); d.onAddProperty?.(); }}>+ Property</button>
          )}
        </span>
      </div>
    </TooltipProvider>
  );
}
