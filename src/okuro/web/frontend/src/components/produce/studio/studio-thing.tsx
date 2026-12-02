// <!-- AGENT_HEADER
// role: code
// purpose: okuro-studio's THING node (S2-b, concept §3b/§4): a Made item (dragged
//   from the Cast, or an uploaded one — WHICH reader reads it and
//   what it is called come from its medium: the server's reads_as) or words
//   (typed or pasted) is READ at once (lib/studio-reader-api) into at most 5
//   handles — chips with a dot for their family (who · look · words · a
//   lens, the kit's category colours) and their peek on hover or focus.
//   While okuro reads it the node says so in plain words — "Loading the
//   reader…" while the reader is not up yet (studio-reader-warm: Studio keeps
//   it ready), "Reading…", "In line to be read" — and polls; a reading that
//   fails says why in plain words and offers Try again — never an empty row
//   without a reason. A chip's menu offers "Focus on…" (the focused answer
//   shows below); "+ lens" lists, creates, picks and removes the user's
//   lenses, a lens reading being one more (dashed) chip. Every chip is an
//   OUTPUT: given to a Maker (a drag, or "Use in…" — no dragging needed) it is
//   a ROLE EDGE (S3d, use_as asked by the Maker); so are the reading's
//   Description, a focused answer (its focus goes with it) and the whole
//   Thing (its own handle at the top) — usable AT ONCE, before and whatever
//   the reading (it is the picture or the words themselves), with "Focus on…"
//   too (a focused reading never waits for the plain one). Readings are cached under the page's
//   isolation scope and an answer that lands after the scope changed is
//   dropped (scopeMark), so nothing read inside an isolation reaches normal okuro's
//   caches; a Maker reads the same cache entries (readingQuery).
// index: useReading | ThingBody | THING_DROP
// AGENT_HEADER_END -->
import { useEffect, useMemo, useState } from "react";
import { useUpdateNodeInternals } from "@xyflow/react";
import { LensIconButton, Port, useMore } from "./studio-lens";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Cable, Check, Eye, Loader2, MessageCircleQuestion, Plus, RotateCcw, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { madeApi } from "@/lib/make-api";
import { scopeMark } from "@/lib/studio-flows-api";
import { CHIP_WORDS, LINE_SLOT, MEDIA_WORD, WHOLE, fileMedia, handleEdges, roleWire, type StudioNode } from "@/lib/studio-graph";
import {
  FAMILY_SLOT, FAMILY_WORD, handleKey, handlesQuery, isReading, readerApi, readerOf,
  readingQuery, refOf, whyNot, type Handle as Found, type Lens, type ThingKind, type ThingRef,
} from "@/lib/studio-reader-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useStudio } from "./studio-context";
import { useReaderWarm } from "./studio-reader-warm";
import { KeepAs, useCast } from "./studio-cast";

/** What "Keep as…" keeps: the Thing's own Made item and what it IS. */
type Keep = { asset: string; media: string };

/** The canvas's drop place for a Made item (made-drag's [data-made-drop] key). */
export const THING_DROP = "studio:canvas";

export function useReading(thing: ThingRef | null, opts: { lens?: string; focus?: string } = {}) {
  const { scope } = useStudio();
  const qc = useQueryClient();
  return useQuery(readingQuery(scope, qc, thing, opts));
}

function dot(family: string): string {
  return `var(--${FAMILY_SLOT[family] ?? LINE_SLOT})`;
}

/** The Makers (Module nodes) a Thing — one handle, or all of it — can be
 *  given to, and whether it already is. */
function useMakers(thingId: string, handle: string | null, focus?: string | null) {
  const { doc, palette } = useStudio();
  const given = new Set(handleEdges(doc).map((e) => e.id));
  return doc.nodes.filter((n) => n.kind === "module").map((n) => ({
    node: n.id,
    name: palette.find((p) => p.module === n.module)?.name ?? "a Module not on this computer",
    given: given.has(roleWire({ node: thingId, handle }, n.id, focus).id),
  }));
}

/** "Use in…": every Maker on the canvas, one item each (a role edge). */
function UseIn({ thingId, handle, focus, onDone }: {
  thingId: string; handle: string | null; focus?: string | null; onDone: () => void;
}) {
  const { actions } = useStudio();
  const makers = useMakers(thingId, handle, focus);
  if (!makers.length) return <p className="text-base text-fg-muted">Add a step to use it in.</p>;
  return (
    <>
      <p className="text-base text-fg-muted">Use it in a step:</p>
      {makers.map((m) => (
        <Button key={m.node} variant="ghost" size="sm" className="text-base" role="menuitem" disabled={m.given}
          onClick={() => {
            onDone();
            actions.wireChip({ node: thingId, handle }, { node: m.node }, focus);
          }}>
          <Cable /> {m.name}{m.given ? " (in use)" : ""}
        </Button>
      ))}
    </>
  );
}

/** One handle: a chip (its family's dot, its name), its peek on hover or
 *  focus, its menu (Focus on… · Use in…), and its output port. `handle` is
 *  the key a role edge names it by; `focus` goes with a focused answer. */
function Chip({ h, handle, thingId, dashed, wireable, focus, onFocusAsk, onRemove, keep }: {
  h: Found;
  /** set: the chip may be kept as a person, a place, a look (Film plan A1) */
  keep?: Keep | null;
  handle: string;
  thingId: string;
  dashed?: boolean;
  wireable: boolean;
  focus?: string | null;
  onFocusAsk?: () => void;
  onRemove?: () => void;
}) {
  const [peek, setPeek] = useState(false);
  const [menu, setMenu] = useState(false);
  const [keeping, setKeeping] = useState(false);
  // CO-PRESENCE: the open menu is one target; its items (Keep as…, Focus on…) are its members
  const { ref: coChipMenuRef } = useCopresenceTarget("ui:studio.chip-menu", "What to do with a part");
  const peekId = `peek-${thingId}-${focus ? "f-" : ""}${h.id}`;
  // a chip is one of the node's handles: React Flow learns when one appears or
  // goes (a lens or a focused answer that finishes reading later included)
  const updateInternals = useUpdateNodeInternals();
  useEffect(() => {
    if (!wireable) return;
    updateInternals(thingId);
    return () => updateInternals(thingId);
  }, [wireable, updateInternals, thingId]);
  return (
    <li className="relative space-y-1">
      <div className="flex items-center gap-1">
        <button
          type="button"
          aria-label={`${h.name} (${FAMILY_WORD[h.family] ?? h.family})`}
          aria-describedby={peekId}
          aria-expanded={menu}
          onMouseEnter={() => setPeek(true)}
          onMouseLeave={() => setPeek(false)}
          onFocus={() => setPeek(true)}
          onBlur={() => setPeek(false)}
          onClick={() => setMenu((m) => !m)}
          className={`flex min-w-0 flex-1 items-center gap-2 rounded-sm border px-2 py-1 text-left text-base text-fg ${dashed ? "border-dashed border-border" : "border-border-subtle"}`}
        >
          <span aria-hidden="true" style={{ color: dot(h.family) }}>●</span>
          <span className="truncate">{h.name}</span>
        </button>
        {onRemove && (
          <button type="button" aria-label={`Remove the question ${h.name}`} onClick={onRemove}
            className="shrink-0 rounded-sm p-0.5 text-fg-subtle hover:text-fg">
            <X className="size-4" />
          </button>
        )}
      </div>
      <p id={peekId} role="tooltip" className={peek ? "text-base text-fg-muted" : "sr-only"}>{h.peek}</p>
      {menu && (onFocusAsk || wireable || keep) && (
        <div ref={coChipMenuRef} data-okuro-members="button" className="space-y-1" role="menu" aria-label={`${h.name}: what to do`}>
          {(keep || onFocusAsk) && (
            <div className="lens-actions">
              {keep && (
                <LensIconButton role="menuitem" label="Keep for every shot…"
                  onClick={() => {
                    setMenu(false);
                    setKeeping(true);
                  }}>
                  <BookmarkPlus aria-hidden="true" />
                </LensIconButton>
              )}
              {onFocusAsk && (
                <LensIconButton role="menuitem" label="Read only one part…"
                  onClick={() => {
                    setMenu(false);
                    onFocusAsk();
                  }}>
                  <Eye aria-hidden="true" />
                </LensIconButton>
              )}
            </div>
          )}
          {wireable && <UseIn thingId={thingId} handle={handle} focus={focus} onDone={() => setMenu(false)} />}
        </div>
      )}
      {keeping && keep && (
        <KeepAs asset={keep.asset} media={keep.media} handle={h.name} peek={h.peek} onDone={() => setKeeping(false)} />
      )}
      {wireable && (
        <Port type="source" id={`${focus ? "f" : "h"}:${handle}`} connectable chip why={CHIP_WORDS}
          label={`Give ${h.name}${focus ? ` (only ${focus})` : ""} to a step`} colour={dot(h.family)} />
      )}
    </li>
  );
}

const capital = (s: string) => (s ? s[0]!.toUpperCase() + s.slice(1) : s);

/** What a Made item is called by its medium ("the whole sound", "the whole
 *  clip", "the whole text"); not known yet (its item still loads): an item. */
function itemNoun(media: string | null): string {
  if (!media) return "item";
  return media === "text" ? "text" : MEDIA_WORD[media] ?? media;
}

/** What a reading says while it is not a row of chips: loading the reader,
 *  reading, waiting, failed, nothing found — the server's own words while it
 *  reads; before its answer, the reader's pre-load state. */
function ReadingLine({ q, onRetry, what, kind }: {
  q: ReturnType<typeof useReading>;
  onRetry: () => void;
  what: string;
  /** the reader this Thing needs (the server's reads_as); null = not known yet */
  kind: ThingKind | null;
}) {
  // CO-PRESENCE: "Try again" on a reading that failed
  const { ref: coRetryRef } = useCopresenceTarget("ui:studio.thing-retry", "Try again");
  const r = q.data;
  const reader = useReaderWarm(kind);
  if (q.isLoading || isReading(r)) {
    const words = r?.says ? capital(r.says)
      : reader && reader.state !== "ready" && reader.state !== "refused" ? "Loading the reader…" : "Reading…";
    return (
      <p className="text-base text-fg" role="status" aria-label={`${what}: reading`}>
        <Loader2 className="mr-1 inline size-4 animate-spin" />
        {words}
      </p>
    );
  }
  const failed = q.error ? whyNot(q.error)
    : r && (r.state === "failed" || r.state === "refused") ? r.error || "okuro could not read this."
      : r && r.state === "done" && !r.handles.length ? "okuro found nothing to name in this."
        : null;
  if (!failed) return null;
  return (
    <div className="space-y-1" role="alert" aria-label={`${what}: not read`}>
      <p className="text-base text-warning">{failed}</p>
      <LensIconButton ref={coRetryRef} label="Try again" onClick={onRetry}>
        <RotateCcw aria-hidden="true" />
      </LensIconButton>
    </div>
  );
}

/** A picked lens: one more reading, its answer a dashed chip. */
function LensChip({ thing, thingId, lens, kind, onRemove }: {
  thing: ThingRef; thingId: string; lens: string; kind: ThingKind | null; onRemove: () => void;
}) {
  const q = useReading(thing, { lens });
  const { ref: coQuestionRemoveRef } = useCopresenceTarget("ui:studio.thing-question-remove", "Remove the question");
  const h = q.data?.state === "done" ? q.data.handles[0] : undefined;
  if (h) return <Chip h={h} handle={handleKey(h)} thingId={thingId} dashed wireable onRemove={onRemove} />;
  return (
    <li className="space-y-1">
      <ReadingLine q={q} onRetry={() => void q.refetch()} what={`The question ${lens}`} kind={kind} />
      {!isReading(q.data) && !q.isLoading && (
        <LensIconButton ref={coQuestionRemoveRef} label={`Remove the question ${lens}`} onClick={onRemove}>
          <X aria-hidden="true" />
        </LensIconButton>
      )}
    </li>
  );
}

/** The user's lenses: list, create, pick, remove. */
function LensPanel({ picked, onPick, onClose }: { picked: string[]; onPick: (name: string) => void; onClose: () => void }) {
  const { scope } = useStudio();
  const qc = useQueryClient();
  const key = ["studio", "lenses", scope] as const;
  const lenses = useQuery({
    queryKey: key,
    retry: false,
    queryFn: async (): Promise<Lens[]> => {
      const same = scopeMark();
      const got = await readerApi.lenses();
      if (!same()) throw new Error("the isolation scope changed while the lenses were read");
      return got;
    },
  });
  const [name, setName] = useState("");
  const [question, setQuestion] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const create = async () => {
    const n = name.trim();
    if (!n) return;
    setProblem(null);
    const same = scopeMark();
    try {
      const lens = await readerApi.addLens(n, question.trim() || undefined);
      if (!same()) return;
      qc.setQueryData<Lens[]>(key, (cur) => [...(cur ?? []), lens]);
      setName("");
      setQuestion("");
      onPick(lens.name);
    } catch (e) {
      setProblem(whyNot(e, "okuro could not save this question."));
    }
  };
  const remove = async (lens: Lens) => {
    setProblem(null);
    const same = scopeMark();
    try {
      await readerApi.removeLens(lens.id);
      if (!same()) return;
      qc.setQueryData<Lens[]>(key, (cur) => (cur ?? []).filter((l) => l.id !== lens.id));
    } catch (e) {
      setProblem(whyNot(e, "okuro could not remove this question."));
    }
  };
  return (
    <div className="space-y-2 rounded-sm border border-border-subtle p-2 text-base" role="group" aria-label="Your questions">
      <div className="flex items-center justify-between">
        <p className="text-fg-muted">Your questions: okuro asks them about anything it reads</p>
        <button type="button" aria-label="Close your questions" onClick={onClose}
          className="rounded-sm p-0.5 text-fg-subtle hover:text-fg">
          <X className="size-4" />
        </button>
      </div>
      {lenses.isLoading && <p className="text-fg-muted">Loading your questions…</p>}
      {lenses.error && <p className="text-warning" role="alert">{whyNot(lenses.error, "okuro could not read your questions.")}</p>}
      <ul className="space-y-1" aria-label="Saved questions">
        {(lenses.data ?? []).map((l) => (
          <li key={l.id} className="flex items-center gap-1">
            <Button variant="outline" size="sm" className="min-w-0 flex-1 justify-start text-base"
              disabled={picked.includes(l.name)} onClick={() => onPick(l.name)} title={l.question}>
              {picked.includes(l.name) ? `${l.name} (in use)` : `Use ${l.name}`}
            </Button>
            <Button variant="ghost" size="sm" className="text-base" aria-label={`Delete the question ${l.name}`}
              onClick={() => void remove(l)}>
              <Trash2 />
            </Button>
          </li>
        ))}
      </ul>
      <div className="space-y-1">
        <Input aria-label="New question: about what" placeholder="About what? e.g. energy" className="h-8 md:text-base"
          value={name} onChange={(e) => setName(e.currentTarget.value)} />
        <Input aria-label="New question: the words" placeholder="The question itself (optional)" className="h-8 md:text-base"
          value={question} onChange={(e) => setQuestion(e.currentTarget.value)} />
        <LensIconButton label="Save this question" disabled={!name.trim()} onClick={() => void create()}>
          <Plus aria-hidden="true" />
        </LensIconButton>
      </div>
      {problem && <p className="text-warning" role="alert">{problem}</p>}
    </div>
  );
}

/** The focused answer: the reading again with "only …" words. Each of its
 *  handles is a chip too (S3d): given to a Maker, the focus goes with it. */
function Focused({ thing, thingId, focus, kind }: { thing: ThingRef; thingId: string; focus: string; kind: ThingKind | null }) {
  const q = useReading(thing, { focus });
  return (
    <div className="space-y-1" role="group" aria-label={`Only ${focus}`}>
      <p className="text-base text-fg-muted">Only “{focus}”</p>
      <ReadingLine q={q} onRetry={() => void q.refetch()} what={`Only ${focus}`} kind={kind} />
      {q.data?.state === "done" && (
        <ul className="space-y-1">
          {q.data.handles.map((h) => (
            <Chip key={h.id} h={h} handle={h.name} thingId={thingId} wireable focus={focus} />
          ))}
        </ul>
      )}
    </div>
  );
}

/** The whole Thing as one output — usable before the reading is done: its own handle at the
 *  end of the Thing's action line, "Use … as it is…" (an icon on that line: Use in… without
 *  dragging, Focus on…, Keep as…) and its menu under the line. */
function useWhole() {
  const [menu, setMenu] = useState(false);
  const [keeping, setKeeping] = useState(false);
  return { menu, setMenu, keeping, setKeeping };
}

function WholeButton({ what, w }: { what: string; w: ReturnType<typeof useWhole> }) {
  // CO-PRESENCE: "Use … as it is…" opens its menu (Focus on…, Keep as…, Use in…)
  const { ref: coUseRef } = useCopresenceTarget("ui:studio.thing-use", "Use it as it is");
  return (
    <LensIconButton ref={coUseRef} label={`Use ${what} as it is…`} expanded={w.menu} onClick={() => w.setMenu((m) => !m)}>
      <Cable aria-hidden="true" />
    </LensIconButton>
  );
}

function WholeMenu({ thingId, what, onFocusAsk, keep, w }: {
  thingId: string; what: string; onFocusAsk: () => void; keep?: Keep | null; w: ReturnType<typeof useWhole>;
}) {
  return (
    <>
      {w.menu && (
        <div className="space-y-1" role="menu" aria-label={`${what}: use it in`}>
          <div className="lens-actions">
            <LensIconButton role="menuitem" label="Read only one part…"
              onClick={() => {
                w.setMenu(false);
                onFocusAsk();
              }}>
              <Eye aria-hidden="true" />
            </LensIconButton>
            {keep && (
              <LensIconButton role="menuitem" label="Keep for every shot…"
                onClick={() => {
                  w.setMenu(false);
                  w.setKeeping(true);
                }}>
                <BookmarkPlus aria-hidden="true" />
              </LensIconButton>
            )}
          </div>
          <UseIn thingId={thingId} handle={null} onDone={() => w.setMenu(false)} />
        </div>
      )}
      {w.keeping && keep && <KeepAs asset={keep.asset} media={keep.media} handle={null} onDone={() => w.setKeeping(false)} />}
    </>
  );
}

/** What okuro made from this item to read it (D10 = B: a transcript, a frame) —
 *  kept and reused, never in Made; shown here, under its source. Asked again
 *  when a reading finishes. */
function MadeForReading({ assetId, readingId }: { assetId: string; readingId: string | null }) {
  const q = useQuery({
    queryKey: ["made", "derived", assetId, readingId],
    queryFn: () => madeApi.derived(assetId),
    retry: false,
  });
  const items = q.data?.derived ?? [];
  if (!items.length) return null;
  return (
    <ul className="space-y-1 text-base text-fg-muted" aria-label="Made to read it">
      {items.map((d) => (
        <li key={d.id}>
          okuro made{" "}
          <a className="underline" href={d.url} target="_blank" rel="noreferrer">{d.label}</a>
          {" "}to read it
        </li>
      ))}
    </ul>
  );
}

/** A Thing node: what was dropped, and what okuro read in it. */
export function ThingBody({ node, shell }: {
  node: StudioNode;
  /** the Lens (studio-nodes): `medium` = typed words (the Thing's own words are
   *  its medium); a picture's medium is drawn by the Lens itself */
  shell: (p: {
    title: string; sub?: string; label: string; medium: React.ReactNode;
    /** the Thing's ONE action line (owner rule 4): its icons, then `remove`, then the whole Thing's port */
    actions: (remove: React.ReactNode) => React.ReactNode;
    children: React.ReactNode;
  }) => React.ReactElement;
}) {
  const { actions } = useStudio();
  const thing = useMemo(() => refOf(node), [node]);
  const q = useReading(thing);
  const [asking, setAsking] = useState(false);
  const [focusWords, setFocusWords] = useState("");
  const [lensesOpen, setLensesOpen] = useState(false);
  const whole = useWhole();
  const item = useQuery({
    queryKey: ["made", "item", node.thing?.asset?.id],
    queryFn: () => madeApi.get(node.thing!.asset!.id),
    enabled: !!node.thing?.asset?.id,
    retry: false,
  });
  const handles = useQuery(handlesQuery);
  // a Made item (else typed words): WHICH reader and WHAT it is called come from
  // its medium — the server's reads_as, never "it has an item, so a picture"
  const hasItem = !!node.thing?.asset;
  const media = hasItem ? (item.data ? fileMedia(item.data) : null) : "text";
  const kind: ThingKind | null = hasItem ? readerOf(media, handles.data) : "words";
  const noun = hasItem ? itemNoun(media) : "words";
  const title = hasItem ? node.thing!.asset!.name || capital(noun) : "Words";
  const what = hasItem ? `the whole ${noun}` : "these words";
  const lenses = node.lenses ?? [];
  const done = q.data?.state === "done" ? q.data : null;
  // Keep as… (Film plan A1): a Made item whose medium some keepable role takes;
  // which chips may be kept = the families the server's keepable roles are in
  const { scope } = useStudio();
  const { roles: keepRoles } = useCast(scope);
  const keepFamilies = new Set((keepRoles.data ?? []).map((r) => r.family));
  const keep: Keep | null = hasItem && media && (keepRoles.data ?? []).some((r) => r.takes.includes(media))
    ? { asset: node.thing!.asset!.id, media } : null;
  // the chips are this node's output handles: React Flow learns when they change
  // (xyflow: call updateNodeInternals after adding or removing handles)
  const updateInternals = useUpdateNodeInternals();
  const typed = useMore<HTMLTextAreaElement>();
  const handleSet = `${(done?.handles ?? []).map((h) => h.name).join("|")}#${lenses.join("|")}#${node.focus ?? ""}#${done?.description ? 1 : 0}`;
  useEffect(() => {
    updateInternals(node.id);
  }, [handleSet, updateInternals, node.id]);
  return shell({
    title,
    sub: hasItem ? "okuro reads it and lists what is in it" : "okuro reads these words and lists what is in them",
    label: `${title}, read by okuro`,
    medium: hasItem ? null : (
      <textarea
        ref={typed}
        aria-label="Words to read"
        className="lens-words-medium type-body nowheel"
        placeholder="Type or paste words okuro should read…"
        defaultValue={node.thing?.text ?? ""}
        onBlur={(e) => actions.update(node.id, { thing: { text: e.currentTarget.value } })}
      />
    ),
    actions: (remove) => (
      <div className="lens-actions">
        {thing && <WholeButton what={what} w={whole} />}
        {thing && (
          <LensIconButton label="Ask a question" expanded={lensesOpen} onClick={() => setLensesOpen((v) => !v)}>
            <MessageCircleQuestion aria-hidden="true" />
          </LensIconButton>
        )}
        {remove}
        {thing && <Port type="source" id={WHOLE} connectable chip why={CHIP_WORDS} label={`Give ${what} to a step`} colour={`var(--${LINE_SLOT})`} />}
      </div>
    ),
    children: (
      <>
        {thing && <WholeMenu thingId={node.id} what={what} onFocusAsk={() => setAsking(true)} keep={keep} w={whole} />}
        {thing && lensesOpen && (
          <LensPanel picked={lenses} onClose={() => setLensesOpen(false)}
            onPick={(name) => {
              if (!lenses.includes(name)) actions.update(node.id, { lenses: [...lenses, name] });
              setLensesOpen(false);
            }} />
        )}
        {thing && <ReadingLine q={q} onRetry={() => void q.refetch()} what={title} kind={kind} />}
        {hasItem && <MadeForReading assetId={node.thing!.asset!.id} readingId={done?.id ?? null} />}
        {done && done.handles.length > 0 && (
          <ul className="space-y-1" aria-label="What's in it">
            {done.handles.slice(0, 5).map((h) => (
              <Chip key={h.id} h={h} handle={handleKey(h)} thingId={node.id} wireable onFocusAsk={() => setAsking(true)}
                keep={keepFamilies.has(h.family) ? keep : null} />
            ))}
            {done.description.trim() && (
              <Chip h={{ id: `${done.id}.description`, name: "Description", family: "words", peek: done.description }}
                handle="description" thingId={node.id} wireable />
            )}
          </ul>
        )}
        {thing && lenses.length > 0 && (
          <ul className="space-y-1" aria-label="Answers to your questions">
            {lenses.map((l) => (
              <LensChip key={l} thing={thing} thingId={node.id} lens={l} kind={kind}
                onRemove={() => actions.update(node.id, { lenses: lenses.filter((x) => x !== l) })} />
            ))}
          </ul>
        )}
        {asking && (
          <form className="flex items-center gap-1" onSubmit={(e) => {
            e.preventDefault();
            const f = focusWords.trim();
            if (f) actions.update(node.id, { focus: f });
            setAsking(false);
          }}>
            <Input aria-label="Which part to read" placeholder="Only… e.g. the jacket" className="h-8 md:text-base" autoFocus
              value={focusWords} onChange={(e) => setFocusWords(e.currentTarget.value)} />
            <LensIconButton type="submit" label="Read">
              <Check aria-hidden="true" />
            </LensIconButton>
          </form>
        )}
        {thing && node.focus && <Focused thing={thing} thingId={node.id} focus={node.focus} kind={kind} />}
      </>
    ),
  });
}
