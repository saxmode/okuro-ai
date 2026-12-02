// <!-- AGENT_HEADER
// role: code
// purpose: Studio's CAST (Film plan A1, lib/studio-cast-api): the people, places
//   and looks a person keeps for every shot. Two faces:
//   KeepAs — on a Thing (its whole picture, or one chip of the reading): keep
//     it as a NEW entry (name, role from the "use as" catalogue — preselected
//     when the chip's name is a role's label, the server's propose — and
//     facts, one per line, prefilled from the chip's peek) or ADD it to an
//     existing entry as one more view (side, back, close-up).
//   CastStrip — under "From Made": every kept entry (main picture, name,
//     role); one opens to rename it, edit its facts, drop a view, put its
//     main picture on the canvas as a Thing, make views of it (front, sides,
//     back — make-views.tsx; they join it as views), or remove it. A save names the
//     version it read; never a silent overwrite: the editor keeps ONE draft
//     and MERGES any newer version under it (a refetch, or the 409's stored
//     entry) three-way: facts line by line, views by item, nothing either
//     side changed is dropped; a name changed in both places waits for the
//     person (Keep mine / Take newest) and Save waits with it. Every read is scoped (scopedRead): one landing
//     after the isolation scope changed fills no cache. A failed read says
//     why, never "Nothing kept yet". Identity lives in the PICTURES; facts
//     are what must hold. Inside an isolation normal okuro's kept things show
//     too, marked "from normal": a save keeps the scope's own copy (normal's
//     stays as it was), Remove is not offered for them. A kept PERSON's saved
//     views beyond the main one offer Check same person (Character I,
//     studio-identity SamePersonCheck).
// index: useCast | KeepAs | CastStrip
// AGENT_HEADER_END -->
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookmarkPlus, Check, Plus, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { madeApi, type MadeItem } from "@/lib/make-api";
import {
  castApi, castKey, castRefusal, type CastEntry, type CastPicture, type CastWrite, type KeepableRole,
} from "@/lib/studio-cast-api";
import { scopedRead } from "@/lib/studio-flows-api";
import { whyNot } from "@/lib/studio-reader-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { MadeThumb } from "../made-thumb";
import { MakeViews } from "../make-views";
import { useStudio } from "./studio-context";
import { SamePersonCheck } from "./studio-identity";

const STALE = "This changed in another window, so it was not saved. It shows the newest now — try again.";
/** the editor keeps what was typed and lays it over the newest version */
const STALE_KEPT = "This changed in another window, so it was not saved. Both sets of changes are merged below — check them and save again.";

function lines(text: string): string[] {
  return text.split("\n").map((l) => l.trim()).filter(Boolean);
}

/** The scope's kept entries and the roles one may play. ``scope`` = the
 *  page's isolation scope (the Cast strip sits outside the canvas's context,
 *  so the tab hands it in; a Thing reads it from useStudio). */
export function useCast(scope: string) {
  // a read that lands after the isolation scope changed never fills this scope's cache
  const list = useQuery({ queryKey: castKey.list(scope), queryFn: () => scopedRead(castApi.list, "the cast") });
  const roles = useQuery({ queryKey: castKey.roles, queryFn: castApi.roles, staleTime: Infinity });
  return { scope, list, roles };
}

function roleLabel(roles: KeepableRole[] | undefined, id: string): string {
  return roles?.find((r) => r.id === id)?.label ?? id;
}

function Thumb({ asset, label }: { asset: string; label: string }) {
  const item = useQuery({
    queryKey: ["made", "item", asset],
    queryFn: () => madeApi.get(asset),
    retry: false,
  });
  if (!item.data) {
    return <div aria-label={label} className="aspect-square w-full rounded-md border border-border-subtle bg-surface-subtle" />;
  }
  return <MadeThumb item={item.data as MadeItem} px={96} />;
}

/** "Keep as …" for a Thing's picture: a new entry, or one more view of an existing one. */
export function KeepAs({ asset, media, handle, peek, onDone }: {
  asset: string;
  /** what the picture IS (fileMedia): only the roles that take it are offered */
  media: string;
  /** the chip it was asked on; null = the whole picture */
  handle: string | null;
  peek?: string | null;
  onDone: () => void;
}) {
  const qc = useQueryClient();
  // CO-PRESENCE: the form is one target; its fields and buttons are its members
  const { ref: coKeepRef } = useCopresenceTarget("ui:studio.keep-as", "Keep for every shot");
  const { scope } = useStudio();
  const { list, roles } = useCast(scope);
  const proposal = useQuery({
    queryKey: castKey.propose(scope, asset),
    queryFn: () => scopedRead(() => castApi.propose(asset), "the reading"),
    enabled: handle !== null,
    retry: false,
  });
  const suggested = handle ? proposal.data?.proposals.find((p) => p.handle === handle)?.role ?? null : null;
  const [mode, setMode] = useState<"new" | "add">("new");
  const [name, setName] = useState("");
  const [role, setRole] = useState<string | null>(null);
  const [facts, setFacts] = useState(peek ?? "");
  const [target, setTarget] = useState("");
  const [view, setView] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const fits = (id: string | null) => !!id && !!roles.data?.some((r) => r.id === id && r.takes.includes(media));
  const chosen = role ?? (fits(suggested) ? suggested! : "");
  const others = (list.data ?? []).filter((e) => fits(e.role) && !e.pictures.some((p) => p.asset === asset));

  const keep = useMutation({
    mutationFn: async () => {
      if (mode === "new") {
        return castApi.create({
          name: name.trim(), role: chosen, pictures: [{ asset }], facts: lines(facts),
          source: handle ? { asset, handle } : { asset },
        });
      }
      const e = (list.data ?? []).find((x) => x.id === target);
      if (!e) throw new Error("Pick what to add this picture to.");
      const pictures = [...e.pictures, view.trim() ? { asset, view: view.trim() } : { asset }];
      return castApi.save(e.id, { name: e.name, role: e.role, pictures, facts: e.facts, version: e.version });
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: castKey.list(scope) });
      onDone();
    },
    onError: (e) => {
      if (castRefusal(e)?.kind === "stale") {
        void qc.invalidateQueries({ queryKey: castKey.list(scope) });
        setProblem(STALE);
      } else setProblem(whyNot(e, "okuro could not keep this."));
    },
  });

  const ready = mode === "new" ? !!name.trim() && !!chosen : !!target;
  return (
    <form ref={coKeepRef} data-okuro-members="button, input, select, textarea"
      className="nodrag space-y-2 rounded-sm border border-border-subtle p-2 text-base"
      aria-label="Keep for every shot"
      onSubmit={(e) => {
        e.preventDefault();
        setProblem(null);
        if (ready) keep.mutate();
      }}>
      <div className="flex gap-1" role="radiogroup" aria-label="Keep it how">
        <Button type="button" size="sm" variant={mode === "new" ? "secondary" : "ghost"} className="text-base"
          role="radio" aria-checked={mode === "new"} onClick={() => setMode("new")}>
          New
        </Button>
        <Button type="button" size="sm" variant={mode === "add" ? "secondary" : "ghost"} className="text-base"
          role="radio" aria-checked={mode === "add"} disabled={!others.length} onClick={() => setMode("add")}>
          Add as a view
        </Button>
      </div>
      {mode === "new" ? (
        <>
          <Input aria-label="Name" placeholder="Name — e.g. Mia, Kitchen" className="h-8 md:text-base" autoFocus
            value={name} onChange={(e) => setName(e.currentTarget.value)} />
          <select aria-label="What it is" value={chosen} onChange={(e) => setRole(e.currentTarget.value)}
            className="w-full rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
            <option value="">What is it?</option>
            {(roles.data ?? []).filter((r) => r.takes.includes(media)).map((r) => (
              <option key={r.id} value={r.id}>{r.label}</option>
            ))}
          </select>
          <textarea aria-label="Facts that must hold" rows={3} value={facts}
            onChange={(e) => setFacts(e.currentTarget.value)}
            placeholder="Facts that must hold in every shot — one per line, e.g. red wool coat"
            className="nowheel w-full resize-y rounded-sm border border-border-subtle bg-surface p-2 text-base text-fg placeholder:text-fg-subtle" />
        </>
      ) : (
        <>
          <select aria-label="Add to" value={target} onChange={(e) => setTarget(e.currentTarget.value)}
            className="w-full rounded-sm border border-border-subtle bg-surface px-2 py-1 text-base text-fg">
            <option value="">Add to…</option>
            {others.map((e) => (
              <option key={e.id} value={e.id}>{e.name} · {roleLabel(roles.data, e.role)}</option>
            ))}
          </select>
          <Input aria-label="Which view" placeholder="Which view — e.g. side, back, close-up" className="h-8 md:text-base"
            value={view} onChange={(e) => setView(e.currentTarget.value)} />
        </>
      )}
      {problem && <p className="text-warning" role="alert">{problem}</p>}
      <div className="flex gap-1">
        <Button type="submit" size="sm" variant="outline" className="text-base" disabled={!ready || keep.isPending}>
          <BookmarkPlus /> Keep
        </Button>
        <Button type="button" size="sm" variant="ghost" className="text-base" onClick={onDone}>Cancel</Button>
      </div>
    </form>
  );
}

/** What the editor holds while a person types. */
type Draft = { name: string; facts: string; pictures: CastPicture[] };

function draftOf(e: CastEntry): Draft {
  return { name: e.name, facts: e.facts.join("\n"), pictures: e.pictures };
}

function samePictures(a: CastPicture[], b: CastPicture[]): boolean {
  return a.length === b.length && a.every((p, i) => p.asset === b[i]!.asset && (p.view ?? "") === (b[i]!.view ?? ""));
}

const fold = (f: string) => f.toLowerCase();

/** Three-way merge of the person's draft (``mine``, typed over ``base``) with a
 *  newer stored version (``now``) — nothing either side changed is lost:
 *  - name: one side changed it -> that side; both, differently -> a CLASH
 *    (``clash`` = the newest name; the person picks, Save waits)
 *  - facts, line by line: the newest lines, minus the lines the person
 *    removed, plus the lines the person added (an edited line = removed + added)
 *  - pictures, by item: the newest, minus the views the person dropped, plus any they added
 *  ``merged`` = the newest brought in something the person had not seen. */
function merge(mine: Draft, base: CastEntry, now: CastEntry): { draft: Draft; clash: string | null; merged: boolean } {
  let name = mine.name;
  let clash: string | null = null;
  const typed = mine.name.trim();
  if (typed === base.name) name = now.name;
  else if (now.name !== base.name && now.name !== typed) clash = now.name;

  const mineF = lines(mine.facts);
  const factsTouched = mineF.join("\n") !== base.facts.join("\n");
  let facts = now.facts.join("\n");
  if (factsTouched) {
    const removed = new Set(base.facts.filter((b) => !mineF.some((m) => fold(m) === fold(b))).map(fold));
    const added = mineF.filter((m) => !base.facts.some((b) => fold(b) === fold(m)));
    const out = now.facts.filter((f) => !removed.has(fold(f)));
    for (const a of added) if (!out.some((o) => fold(o) === fold(a))) out.push(a);
    facts = out.join("\n");
  }

  const dropped = new Set(base.pictures.filter((b) => !mine.pictures.some((m) => m.asset === b.asset)).map((b) => b.asset));
  const addedP = mine.pictures.filter((m) => !base.pictures.some((b) => b.asset === m.asset));
  const pictures = [...now.pictures.filter((p) => !dropped.has(p.asset)),
    ...addedP.filter((a) => !now.pictures.some((p) => p.asset === a.asset))];

  const draft = { name, facts, pictures };
  const merged = clash !== null || name !== mine.name || lines(facts).join("\n") !== mineF.join("\n")
    || !samePictures(pictures, mine.pictures);
  return { draft, clash, merged };
}

/** The editor's state: the draft, the version it is typed over, a name clash, a note. */
interface Ed { base: CastEntry; draft: Draft; clash: string | null; note: string | null }

const MERGED_NOTE = "This changed in another window — the changes there are merged with yours.";

/** ``s`` with a newer stored version laid under the draft: an untouched draft
 *  just becomes the newest; a touched one is merged (never replaced). */
function withNewer(s: Ed, now: CastEntry, note: string | null = MERGED_NOTE): Ed {
  if (now.version <= s.base.version) return s;
  const touched = s.draft.name.trim() !== s.base.name || lines(s.draft.facts).join("\n") !== s.base.facts.join("\n")
    || !samePictures(s.draft.pictures, s.base.pictures);
  if (!touched) return { base: now, draft: draftOf(now), clash: null, note: s.note };
  const m = merge(s.draft, s.base, now);
  // an open clash stays only while the newest still says what it said; a
  // newer name that agrees with the typed one (or names a third) replaces it
  const clash = m.clash ?? (now.name === s.base.name ? s.clash : null);
  return { base: now, draft: m.draft, clash, note: m.merged ? note : s.note };
}

/** One kept entry opened: rename, facts, views, put on canvas, remove. */
function CastEditor({ entry, roles, scope, onPut, onClose }: {
  entry: CastEntry;
  scope: string;
  roles: KeepableRole[] | undefined;
  onPut: (asset: string) => void;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  // CO-PRESENCE: the opened entry is one target; its fields and buttons are its members
  const { ref: coEntryRef } = useCopresenceTarget("ui:studio.cast-entry", "Cast entry");
  // ONE draft over the version it was read at (``base``). A newer version — a
  // refetch after "Add as a view", or the 409's stored entry — is MERGED
  // under the draft (three-way, field by field): nothing either side changed
  // is dropped; a name changed on both sides waits for the person (clash)
  const [ed, setEd] = useState<Ed>(() => ({ base: entry, draft: draftOf(entry), clash: null, note: null }));
  if (entry.id === ed.base.id && entry.version > ed.base.version) setEd((s) => withNewer(s, entry));
  const { base, draft } = ed;
  const [sure, setSure] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const refresh = () => void qc.invalidateQueries({ queryKey: castKey.list(scope) });
  const fail = (e: unknown) => {
    const why = castRefusal(e);
    if (why?.kind === "stale") {
      const now = why.current;
      if (now) setEd((s) => ({ ...withNewer(s, now, null), note: null }));
      refresh();
      setProblem(now ? STALE_KEPT : STALE);
    } else setProblem(whyNot(e, "okuro could not save this."));
  };
  const save = useMutation({
    mutationFn: (body: CastWrite & { version: number }) => castApi.save(entry.id, body),
    onSuccess: (saved, sent) => {
      // what was typed WHILE the save was on its way stays: merge over what was sent
      setEd((s) => {
        const was: CastEntry = { ...s.base, name: sent.name, facts: sent.facts, pictures: sent.pictures };
        const m = merge(s.draft, was, saved);
        return { base: saved, draft: m.draft, clash: m.clash, note: null };
      });
      refresh();
    },
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: () => castApi.remove(entry.id),
    onSuccess: () => {
      refresh();
      onClose();
    },
    onError: fail,
  });
  const set = (patch: Partial<Draft>) => setEd((s) => ({ ...s, draft: { ...s.draft, ...patch } }));
  const name = draft.name;
  const facts = draft.facts;
  const pictures = draft.pictures;
  const changed = name.trim() !== base.name || lines(facts).join("\n") !== base.facts.join("\n")
    || !samePictures(pictures, base.pictures);
  // normal okuro's kept thing, read inside an isolation: saved as the scope's own copy, never removed here
  const fromNormal = entry.from_scope === "normal";
  const resolve = (take: boolean) =>
    setEd((s) => ({ ...s, clash: null, draft: take && s.clash !== null ? { ...s.draft, name: s.clash } : s.draft }));
  return (
    <div ref={coEntryRef} data-okuro-members="button, input, textarea"
      className="space-y-2 rounded-sm border border-border-subtle p-2" role="group"
      aria-label={`${entry.name}, ${roleLabel(roles, entry.role)}`}>
      <div className="flex items-center gap-2">
        <Input aria-label="Name" className="h-8 md:text-base" value={name} onChange={(e) => set({ name: e.currentTarget.value })} />
        <span className="shrink-0 text-fg-muted">{roleLabel(roles, entry.role)}</span>
        <Button type="button" size="sm" variant="ghost" aria-label="Close" onClick={onClose}><X /></Button>
      </div>
      {ed.clash !== null && (
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Name changed in both places">
          <span className="text-warning">Another window named it “{ed.clash}”.</span>
          <Button type="button" size="sm" variant="ghost" className="text-base" onClick={() => resolve(false)}>Keep mine</Button>
          <Button type="button" size="sm" variant="ghost" className="text-base" onClick={() => resolve(true)}>Take “{ed.clash}”</Button>
        </div>
      )}
      <ul className="nowheel flex gap-1 overflow-x-auto" aria-label="Views">
        {pictures.map((p, i) => (
          <li key={p.asset} className="relative w-16 shrink-0">
            <Thumb asset={p.asset} label={p.view || (i === 0 ? "main view" : "a view")} />
            <span className="block truncate text-fg-muted">{p.view || (i === 0 ? "main" : "view")}</span>
            {i > 0 && roles?.find((r) => r.id === base.role)?.person && base.pictures.some((x) => x.asset === p.asset) && (
              <SamePersonCheck castId={entry.id} asset={p.asset} />
            )}
            {pictures.length > 1 && (
              <button type="button" aria-label={`Drop the ${p.view || "view"} ${i + 1}`}
                onClick={() => set({ pictures: pictures.filter((x) => x.asset !== p.asset) })}
                className="absolute right-0 top-0 rounded-sm bg-surface p-0.5 text-fg-subtle hover:text-fg">
                <X className="size-3" />
              </button>
            )}
          </li>
        ))}
      </ul>
      {/* Make views (CHAR-V): front, sides and back of this kept thing's main picture,
          with one model — the finished views join it with their labels */}
      <MakeViews place="studio" cast={entry.id} name={entry.name} scope={scope} />
      <textarea aria-label="Facts that must hold" rows={3} value={facts}
        onChange={(e) => set({ facts: e.currentTarget.value })}
        placeholder="Facts that must hold in every shot — one per line"
        className="nowheel w-full resize-y rounded-sm border border-border-subtle bg-surface p-2 text-base text-fg placeholder:text-fg-subtle" />
      {fromNormal && (
        <p className="text-fg-muted" data-slot="from-normal">
          From normal okuro — Save keeps your own copy here; the one in normal okuro stays as it was.
        </p>
      )}
      {problem && <p className="text-warning" role="alert">{problem}</p>}
      {!problem && ed.note && <p className="text-fg-muted" role="status">{ed.note}</p>}
      {!pictures.length && (
        <p className="text-warning" role="status">No view is left — a kept thing needs at least one picture. Close without saving to keep it as it was.</p>
      )}
      <div className="flex flex-wrap gap-1">
        <Button type="button" size="sm" variant="outline" className="text-base"
          disabled={!changed || !name.trim() || !pictures.length || save.isPending || ed.clash !== null}
          onClick={() => {
            setProblem(null);
            save.mutate({ name: name.trim(), role: base.role, pictures, facts: lines(facts), version: base.version });
          }}>
          <Check /> Save
        </Button>
        <Button type="button" size="sm" variant="ghost" className="text-base" onClick={() => onPut(base.pictures[0]!.asset)}>
          <Plus /> Put on canvas
        </Button>
        {fromNormal ? null : sure ? (
          <Button type="button" size="sm" variant="ghost" className="text-base text-warning" onClick={() => remove.mutate()}>
            <Trash2 /> Yes, remove {entry.name}
          </Button>
        ) : (
          <Button type="button" size="sm" variant="ghost" className="text-base" onClick={() => setSure(true)}>
            <Trash2 /> Remove
          </Button>
        )}
      </div>
    </div>
  );
}

/** Every kept person, place and look of this scope, under "From Made". */
export function CastStrip({ scope, onPut }: { scope: string; onPut: (asset: string) => void }) {
  const { list, roles } = useCast(scope);
  // CO-PRESENCE: the strip is one target; its buttons (a kept one, Try again) are its members
  const { ref: coCastRef } = useCopresenceTarget("ui:studio.cast", "Cast and places");
  const [open, setOpen] = useState<string | null>(null);
  const entries = useMemo(() => list.data ?? [], [list.data]);
  const opened = entries.find((e) => e.id === open) ?? null;
  return (
    <div ref={coCastRef} data-okuro-members="button" className="space-y-1" role="group" aria-label="Cast and places">
      <p className="type-label text-fg-subtle">People, places and looks you keep, the same in every shot.</p>
      {list.isLoading && <p className="type-small text-fg-subtle">Loading…</p>}
      {list.isError && (
        <p className="type-small text-warning" role="alert">
          {whyNot(list.error, "okuro could not read what is kept.")}{" "}
          <button type="button" className="underline" onClick={() => void list.refetch()}>Try again</button>
        </p>
      )}
      {list.isSuccess && !entries.length && (
        <p className="type-small text-fg-subtle">Nothing kept yet. On a picture okuro read, choose Keep for every shot….</p>
      )}
      {/* the Library's tile grid (studio-library.css), the width of the panel */}
      <div className="nowheel slib-cast-grid">
        {entries.map((e) => (
          <button key={e.id} type="button" aria-expanded={open === e.id}
            aria-label={`${e.name}, ${roleLabel(roles.data, e.role)}, ${e.pictures.length} picture${e.pictures.length === 1 ? "" : "s"}${e.from_scope === "normal" ? ", from normal okuro" : ""}`}
            onClick={() => setOpen(open === e.id ? null : e.id)}
            className={`min-w-0 overflow-hidden rounded-sm border text-left ${open === e.id ? "border-border" : "border-border-subtle"}`}>
            <Thumb asset={e.pictures[0]!.asset} label={e.name} />
            <span className="type-small block truncate px-1 text-fg">{e.name}</span>
            <span className="type-label block truncate px-1 text-fg-subtle">{roleLabel(roles.data, e.role)}</span>
            {e.from_scope === "normal" && <span className="type-label block truncate px-1 text-fg-subtle">from normal</span>}
          </button>
        ))}
      </div>
      {opened && (
        <CastEditor key={opened.id} entry={opened} roles={roles.data} scope={scope}
          onPut={onPut} onClose={() => setOpen(null)} />
      )}
    </div>
  );
}
