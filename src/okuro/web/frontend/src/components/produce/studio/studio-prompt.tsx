// <!-- AGENT_HEADER
// role: code
// purpose: THE PROMPT SLOT of a step (Studio S3, redesign rule 3 "words have one
//   place"; owner, 2026-11-19: "I have no clue what the word box is … I have no
//   idea how to connect words I write directly as an input"). Every step that
//   takes words has exactly ONE: you TYPE into it, or WIRE a Words node (or a
//   step that makes words) into its words port. A wire WINS and LOCKS it: the
//   slot shows the wired words read-only, with their source named, and one
//   Unwire; unwired, it is typable again with the last typed words (the canvas
//   keeps them aside while a wire holds it — lib/studio-graph slotLocks). Its
//   words are the step's words on both run paths (studio-graph typedWords /
//   makerWords; the server's media/studio_plan.typed_words).
//   "@" offers what is on the canvas — this step's inputs, the other inputs and
//   results (picked: wired into a free port of this step), and every part okuro
//   read (picked: it becomes one of the step's references, studio-maker
//   ReferenceSlot) — and inserts it as a chip: words that name it ("picture 1",
//   "Person"). A chip is the words themselves, marked where they stand (a
//   mirror behind the field), so what the model gets is exactly what is typed.
//   The step's own inputs are chips under the field ("picture 1", "picture 2"):
//   a click puts their words in at the caret.
//   NO TEXT IS CUT (owner rule, F2): the field and its mirror fade their bottom only
//   while the words hold MORE than they show (useMore sets data-more on both); the
//   locked words end in whole lines and "…" when they hold more, full text in a title.
// index: PromptSlot | SlotField | useSlotOptions | OptionThumb | MediaChip | marked
// AGENT_HEADER_END -->
import { Fragment, useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { AtSign, Unlink } from "lucide-react";
import { madeApi } from "@/lib/make-api";
import {
  LINE_SLOT, MEDIA_SLOT, MEDIA_WORD, mediaChips, outputOf, portsOf, slotWire, typedWords, wire, wireRule, wordsPort,
  type PalettePort, type StudioNode,
} from "@/lib/studio-graph";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useStudio } from "./studio-context";
import { partName, useMentions, type Maker } from "./studio-maker";
import { useMore } from "./studio-lens";
import { useNodeMedium } from "./studio-lens-media";

const colour = (media: string | null | undefined) => `var(--${MEDIA_SLOT[media ?? ""] ?? LINE_SLOT})`;

/** One thing "@" offers: the words it puts in, and what picking it does first. */
interface SlotOption {
  key: string;
  label: string;
  /** the words the chip is */
  words: string;
  /** the node it is (its picture tells two of the same name apart) */
  from: string;
  /** an input or a result (drawn with its thumbnail), or a part okuro read */
  media: boolean;
  /** what picking it does besides the words (wire an input, add a reference) */
  act?: () => void;
}

/** What the slot's "@" offers, in that order: this step's own inputs, the other
 *  inputs and results on the canvas that fit a free port of it, every part okuro read. */
function useSlotOptions(node: StudioNode): SlotOption[] {
  const { doc, palette, views, actions } = useStudio();
  const parts = useMentions();
  return useMemo(() => {
    const name = (id: string) => {
      const n = doc.nodes.find((x) => x.id === id);
      if (!n) return "something";
      if (n.kind === "input") return n.asset?.name ?? "a picture or sound";
      if (n.kind === "module") return `the result of ${palette.find((p) => p.module === n.module)?.name ?? "a step"}`;
      return "something";
    };
    const own = mediaChips(doc, palette, node.id).map((c): SlotOption => ({
      key: `own:${c.port.port}`, label: `${c.words} · ${name(c.from)}`, words: c.words, from: c.from, media: true,
    }));
    const fed = new Set(own.map((o) => o.key));
    const free = portsOf(palette, node).filter((p) => p.media !== "text" && !fed.has(`own:${p.port}`));
    const canvas: SlotOption[] = [];
    for (const n of doc.nodes) {
      if (n.id === node.id) continue;
      const has = n.kind === "input" ? !!n.asset : n.kind === "module" ? !!(views[n.id]?.chosen || n.result) : false;
      if (!has || mediaChips(doc, palette, node.id).some((c) => c.from === n.id)) continue;
      const port = free.find((p) => wireRule(doc, palette, { from: n.id, to: node.id, port: p.port }) === null);
      if (!port) continue;
      const w = { from: n.id, to: node.id, port: port.port };
      const chip = mediaChips(wire(doc, w), palette, node.id).find((c) => c.port.port === port.port);
      if (!chip) continue;
      canvas.push({ key: `wire:${n.id}`, label: `${name(n.id)} → ${chip.words}`, words: chip.words, from: n.id, media: true,
        act: () => actions.connect(w) });
    }
    const read = parts.map((o): SlotOption => ({
      key: `part:${o.thing}:${o.handle ?? ""}`, label: o.label, words: o.name, from: o.thing, media: false,
      act: () => actions.wireChip({ node: o.thing, handle: o.handle }, { node: node.id }),
    }));
    return [...own, ...canvas, ...read];
  }, [doc, palette, views, actions, parts, node]);
}

const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** The words with every chip in them marked — the mirror behind the field. */
function marked(text: string, chips: readonly string[]): ReactNode[] {
  const names = [...new Set(chips.filter(Boolean))].sort((a, b) => b.length - a.length);
  // a trailing newline is drawn by the field; the mirror needs a glyph after it to match
  const body = text.endsWith("\n") ? `${text}\u200b` : text;
  if (!names.length) return [body];
  const rx = new RegExp(`(?<![\\p{L}\\p{N}])(${names.map(escape).join("|")})(?![\\p{L}\\p{N}])`, "giu");
  return body.split(rx).map((part, i) => (i % 2 ? <mark key={i} className="lens-slot-chip">{part}</mark> : <Fragment key={i}>{part}</Fragment>));
}

const AT = /(?:^|\s)@([^\s@]*)$/;

/** The typed slot: the field, its chip marks, and what "@" offers. */
function SlotField({ node, name, placeholder, chips, insertRef, onDraft }: {
  node: StudioNode; name: string; placeholder: string; chips: readonly string[];
  /** the words while they are typed (null once they are saved on the step) */
  onDraft?: (draft: string | null) => void;
  /** the slot's inputs put their words in at the caret through this */
  insertRef: React.MutableRefObject<((words: string) => void) | null>;
}) {
  const { actions } = useStudio();
  const [text, setText] = useState(node.text ?? "");
  const [at, setAt] = useState<{ start: number; end: number; query: string } | null>(null);
  const [active, setActive] = useState(0);
  const mirror = useRef<HTMLDivElement>(null);
  // MORE words than the field shows: only then the field and its mirror fade (one sign)
  const box = useMore<HTMLTextAreaElement>(text, (more) => mirror.current?.toggleAttribute("data-more", more));
  const caret = useRef<number | null>(null);
  const list = useId();
  const all = useSlotOptions(node);
  // CO-PRESENCE: "where do I type what this step makes?" points here
  const { ref: coPromptRef } = useCopresenceTarget("ui:studio.step-prompt", "Prompt");
  // the node's words changed from outside (an Undo, a restore): follow them
  const [seen, setSeen] = useState(node.text ?? "");
  if ((node.text ?? "") !== seen) {
    setSeen(node.text ?? "");
    setText(node.text ?? "");
  }
  const shown = at ? all.filter((o) => o.label.toLowerCase().includes(at.query.toLowerCase())).slice(0, 8) : [];
  const look = (value: string, pos: number) => {
    caret.current = pos;
    const m = value.slice(0, pos).match(AT);
    if (!m) return setAt(null);
    setAt({ start: pos - m[1]!.length - 1, end: pos, query: m[1]! });
    setActive(0);
  };
  /** put `words` in place of [start, end), keep them, and the caret after them */
  const put = (words: string, start: number, end: number) => {
    const before = text.slice(0, start);
    const after = text.slice(end);
    const lead = before && !/\s$/.test(before) ? " " : "";
    const tail = after.startsWith(" ") ? "" : " ";
    const next = `${before}${lead}${words}${tail}${after}`;
    const pos = before.length + lead.length + words.length + tail.length;
    setText(next);
    onDraft?.(null);
    setAt(null);
    if (next !== (node.text ?? "")) actions.setText(node.id, next);
    requestAnimationFrame(() => {
      const el = box.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(pos, pos);
      caret.current = pos;
    });
  };
  const pick = (o: SlotOption) => {
    if (!at) return;
    o.act?.();
    put(o.words, at.start, at.end);
  };
  // the field goes (a wire took the slot, the step closed) with words still unsaved: no draft
  const draftOut = useRef(onDraft);
  useEffect(() => {
    draftOut.current = onDraft;
  });
  useEffect(() => () => draftOut.current?.(null), []);
  // the slot's input chips put their words in through this (renewed after each render)
  useEffect(() => {
    insertRef.current = (words: string) => {
      const pos = caret.current ?? text.length;
      put(words, pos, pos);
    };
  });
  return (
    <div className="lens-slot-field">
      {/* THE FIELD KEEPS ITS SIZE WHILE YOU TYPE (workspace review 2026-11-22, defect 5: the
          first letter hid the hint and the field fell from the hint's lines to one, about
          39 px): the hint, never painted, holds the field's cell open at its height */}
      <div className="lens-slot-ghost" aria-hidden="true">{placeholder}</div>
      <div ref={mirror} className="lens-slot-mirror" aria-hidden="true">{marked(text, chips)}</div>
      <textarea
        ref={(el) => {
          box.current = el;
          return coPromptRef(el);
        }}
        aria-label={`Prompt for ${name}`}
        aria-describedby={`${list}-hint`}
        aria-activedescendant={at && shown[active] ? `${list}-${active}` : undefined}
        aria-controls={at ? list : undefined}
        className="nowheel"
        placeholder={placeholder}
        value={text}
        onScroll={(e) => {
          if (mirror.current) mirror.current.scrollTop = e.currentTarget.scrollTop;
        }}
        onChange={(e) => {
          setText(e.currentTarget.value);
          onDraft?.(e.currentTarget.value);
          look(e.currentTarget.value, e.currentTarget.selectionStart ?? e.currentTarget.value.length);
        }}
        onSelect={(e) => {
          caret.current = e.currentTarget.selectionStart;
        }}
        onKeyDown={(e) => {
          // ⌘↵ / Ctrl+Enter is Make (the step's lens takes it, and saves these words first)
          if (!at || e.metaKey || e.ctrlKey) return;
          if (e.key === "Escape") {
            // closes the list only — never the lens around it
            e.stopPropagation();
            setAt(null);
            return;
          }
          if (!shown.length) return;
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setActive((a) => (a + 1) % shown.length);
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => (a - 1 + shown.length) % shown.length);
          } else if (e.key === "Enter") {
            e.preventDefault();
            pick(shown[active]!);
          }
        }}
        onBlur={() => {
          setAt(null);
          if (text !== (node.text ?? "")) actions.setText(node.id, text);
          onDraft?.(null);
        }}
      />
      <p id={`${list}-hint`} className="sr-only">Type @ to put in something on the canvas: an input, a result, or a part okuro read.</p>
      {at && (
        <ul id={list} role="listbox" aria-label="On the canvas" className="lens-slot-list nowheel">
          {!shown.length && <li className="type-label">{all.length ? "Nothing on the canvas is called that." : "Nothing on the canvas to put in yet."}</li>}
          {shown.map((o, k) => (
            <li key={o.key} id={`${list}-${k}`} role="option" aria-selected={k === active}
              className="lens-chip type-label" data-on={k === active ? "" : undefined} data-from={o.from}
              onMouseDown={(e) => {
                e.preventDefault();
                pick(o);
              }}>
              {o.media ? <OptionThumb id={o.from} /> : <AtSign aria-hidden="true" />}<span>{o.label}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** An input's or a result's own picture in what "@" offers (two of one name look apart). */
function OptionThumb({ id }: { id: string }) {
  const { doc, views, palette } = useStudio();
  const node = doc.nodes.find((n) => n.id === id);
  const src = useNodeMedium(node, node ? views[node.id] : undefined, palette);
  return src.item ? <img src={madeApi.thumbUrl(src.item, 256)} alt="" draggable={false} /> : <i className="lens-chip-dot" aria-hidden="true" />;
}

/** One of the step's inputs as a chip: its thumbnail and the words that name it ("picture 1"). */
function MediaChip({ from, port, words, onPut, locked }: {
  from: StudioNode | undefined; port: PalettePort; words: string; onPut: () => void; locked: boolean;
}) {
  const { views, palette } = useStudio();
  const src = useNodeMedium(from, from ? views[from.id] : undefined, palette);
  const { ref: coChipRef } = useCopresenceTarget("ui:studio.step-prompt-input", "Input chip");
  return (
    <button ref={coChipRef} type="button" className="lens-chip type-label" style={{ ["--lens-c" as string]: colour(port.media) }}
      disabled={locked} title={locked ? "Unwire the words to type" : port.required ? undefined : "optional"}
      aria-label={locked ? words : `Put “${words}” in the prompt`}
      onMouseDown={(e) => e.preventDefault() /* the field keeps its caret */}
      onClick={onPut}>
      {src.item ? <img src={madeApi.thumbUrl(src.item, 256)} alt="" draggable={false} /> : <i className="lens-chip-dot" aria-hidden="true" />}
      <span>{words}</span>
    </button>
  );
}

/** Where a slot's wired words come from, in plain words ("Words", "Write"). */
function sourceName(source: StudioNode | undefined, palette: ReturnType<typeof useStudio>["palette"]): string {
  if (!source) return "something that is gone";
  if (source.kind === "prompt") return "Words";
  if (source.kind === "module") return palette.find((p) => p.module === source.module)?.name ?? "a step";
  return "something";
}

/** THE PROMPT SLOT: typed, or held by a wire (then read-only, its source named, Unwire). */
export function PromptSlot({ node, name, m, onDraft }: {
  node: StudioNode; name: string; m: Maker;
  /** the words while they are typed: the step's Make reads them before they are saved */
  onDraft?: (draft: string | null) => void;
}) {
  const { doc, palette, actions } = useStudio();
  const insert = useRef<((words: string) => void) | null>(null);
  const { ref: coUnwireRef } = useCopresenceTarget("ui:studio.step-prompt-unwire", "Unwire");
  const port = wordsPort(palette, node);
  const held = slotWire(doc, palette, node.id);
  const inputs = mediaChips(doc, palette, node.id);
  // the locked words hold MORE than three lines: whole lines and "…", the rest in the title
  const lockedRef = useMore<HTMLParagraphElement>(`${held?.source?.id ?? ""}|${held?.source?.text ?? ""}|${node.text ?? ""}`);
  // a step that takes no words has no slot — unless words were typed into it before S3
  if (!port && !typedWords(node)) return null;
  const out = outputOf(palette, node);
  const chips = [...inputs.map((c) => c.words), ...m.edges.map((e) => partName(e, m.things.get(e.from.node)))];
  const from = sourceName(held?.source, palette);
  const wired = held?.source?.kind === "prompt" ? (held.source.text ?? "").trim() : held ? `the words ${from} makes` : "";
  // words typed into the step before S3 AND a wire: both are its words (nothing is lost)
  const legacy = held ? typedWords(node) : "";
  return (
    <div className="lens-slot" role="group" aria-label={`${name}: prompt`} data-locked={held ? "" : undefined}>
      <div className="lens-slot-head type-label">
        <span>Prompt{port?.required ? " *" : ""}</span>
        {held && <span className="lens-slot-src" title={`← ${from}`}>← {from}</span>}
        {held && (
          // an icon, its words its name and tooltip (owner rule 4, 2026-11-23)
          <button ref={coUnwireRef} type="button" className="lens-chip type-label" aria-label={`Unwire ${from} from ${name}'s prompt`}
            title={`Unwire ${from} from ${name}'s prompt`} onClick={() => actions.unwire(node.id)}>
            <Unlink aria-hidden="true" />
          </button>
        )}
      </div>
      {held
        ? (
          <p ref={lockedRef} className="lens-slot-locked" aria-readonly="true" aria-label={`${name}: prompt from ${from}`}
            title={`${legacy ? `${legacy}\n` : ""}${wired || "nothing yet"}\n\nUnwire to type here`}>
            {legacy && <>{legacy}{"\n"}</>}
            {wired || "nothing yet"}
          </p>
        )
        : (
          <SlotField node={node} name={name} chips={chips} insertRef={insert} onDraft={onDraft}
            placeholder={`Describe the ${MEDIA_WORD[out ?? ""] ?? "result"}… @ adds a thing`} />
        )}
      {inputs.length > 0 && (
        <span className="lens-sentence" aria-label={`${name}: its inputs`}>
          {inputs.map((c) => (
            <MediaChip key={c.port.port} from={doc.nodes.find((x) => x.id === c.from)} port={c.port} words={c.words}
              locked={!!held} onPut={() => insert.current?.(c.words)} />
          ))}
        </span>
      )}
    </div>
  );
}
