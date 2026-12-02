// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE's ELEMENT MODE on the one Dock (owner 2026-11-27, components/ui/dock.tsx):
//   an item carries no action icons of its own; a click picks it and the Dock flies under or
//   over it with that item's functions — and still does what the click did before (open,
//   expand, show the folder: dockRow onOpen); right-click / long-press picks without opening.
//   ProduceDock is a page's surface: it runs the selection (useDockSelection, native) over
//   every element inside it and draws the page's <Dock>. useDockElement makes an item one of
//   its elements and hands the surface its functions (read live, primary last). An OPENED item
//   (a list open in place) gives the Dock its line while it is open (useDockOpened, Q4).
//   These pages keep their page tools on the header bar (owner ruling Made B): with no home
//   line the Dock is invisible at home (the one Dock's own rule, data-dock-empty) and flies in
//   from there on a pick. useHeldBack is the Undo window of a destructive function (never a confirm): the
//   item leaves at once, the call goes when the toast ends, Undo puts it back, and what is
//   still held when the page goes is sent then. The co-presence ids stay literals at the call
//   sites (the manual's scan reads them there): a page passes their refs.
//   DockSurface is the same without a box of its own: a dialog (the Made lightbox, the
//   playlists) hosts its own Dock instance in its own content box.
// index: DockFns | ProduceDock | DockSurface | useDockElement | useDockOpened | DockLine | useDockPick | useHeldBack
// AGENT_HEADER_END -->
import * as React from "react";
import {
  Dock, dockRow, useDockSelection, useDockToast, type DockGroup, type DockItem, type DockRef, type DockRowOptions,
} from "@/components/ui/dock";
import { cn } from "@/lib/utils";

/** An element's functions now: primary last (the Dock puts the primary at the right end). */
export interface DockFns {
  items: DockItem[];
  /** "above": try above the element first (a bubble of its own opens below it) */
  prefer?: "above" | "below";
}

/** What every element of a surface handed it, and the one it is at. The Dock reads it live:
 *  only a change of the picked element's functions (or of an opened line) draws it again. */
class DockStore {
  private els = new Map<string, DockFns>();
  private opened = new Map<string, DockGroup[]>();
  private subs = new Set<() => void>();
  private v = 0;
  at: string | null = null;
  /** the picked element left (unmounted, or has no functions any more): the surface goes home */
  gone: (key: string) => void = () => {};
  readonly subscribe = (f: () => void) => {
    this.subs.add(f);
    return () => { this.subs.delete(f); };
  };
  readonly version = () => this.v;
  private bump() {
    this.v += 1;
    for (const f of this.subs) f();
  }
  put(key: string, fns: DockFns) {
    this.els.set(key, fns);
    if (key === this.at) this.bump();
  }
  drop(key: string) {
    if (!this.els.delete(key) || key !== this.at) return;
    this.bump();
    this.gone(key);
  }
  fns(key: string | null): DockFns | null {
    return key ? this.els.get(key) ?? null : null;
  }
  open(owner: string, groups: DockGroup[] | null) {
    if (groups) this.opened.set(owner, groups);
    else if (!this.opened.delete(owner)) return;
    this.bump();
  }
  /** the line of the item opened last (one at a time is open on these pages) */
  home(): DockGroup[] | null {
    const all = [...this.opened.values()];
    return all.length ? all[all.length - 1]! : null;
  }
  pick(key: string | null) {
    if (this.at === key) return;
    this.at = key;
    this.bump();
  }
}

interface Surface {
  store: DockStore;
  member?: string;
  clear(how?: string): void;
  select(key: string): void;
}
const Ctx = React.createContext<Surface | null>(null);

type Selection = ReturnType<typeof useDockSelection>;

interface SurfaceProps {
  /** the Dock's test id + co-presence scope (`data-dock`) */
  id: string;
  /** the toolbar's name */
  label: string;
  /** co-presence of the bar */
  rootRef?: DockRef;
  /** co-presence of an element's functions: on the bar while it is at an element */
  actionsRef?: DockRef;
  /** what each element is a member of (data-okuro-member) */
  member?: string;
}

/** A page of PRODUCE as one Dock surface: its elements, and the Dock that flies to them. */
export function ProduceDock({
  id, label, rootRef, actionsRef, member, className, children, ...rest
}: SurfaceProps & {
  className?: string;
  children: React.ReactNode;
} & Omit<React.HTMLAttributes<HTMLDivElement>, "id" | "children">) {
  const boxRef = React.useRef<HTMLDivElement | null>(null);
  return (
    <div ref={boxRef} {...rest} className={cn("relative", className)}>
      <DockSurface boxRef={boxRef} id={id} label={label} rootRef={rootRef} actionsRef={actionsRef} member={member}>
        {children}
      </DockSurface>
    </div>
  );
}

/** The surface in a box someone else draws (a dialog's content, positioned): its elements and
 *  its Dock, rendered where `children` are — no box of its own. */
export function DockSurface({ boxRef, id, label, rootRef, actionsRef, member, children }: SurfaceProps & {
  boxRef: React.RefObject<HTMLElement | null>;
  children: React.ReactNode;
}) {
  const [store] = React.useState(() => new DockStore());
  // the box is an ANCESTOR of this part: React attaches its ref after this part's layout effects, so
  // the selection would see no surface until a later render — one render once it is attached
  const [, attached] = React.useState(false);
  React.useEffect(() => attached(true), []);
  const goneRef = React.useRef<(how: string) => void>(() => {});
  const sel = useDockSelection(boxRef, null, {
    // a key holds ":" "/" "|": matched by value, never spliced into a selector. A picked item that is
    // not drawn any more (opened in its place, deleted, filtered away) sends the bar home — it never
    // comes back to the item when one with its key is drawn again later
    find: (k) => {
      const el = [...(boxRef.current?.querySelectorAll<HTMLElement>("[data-dock-key]") ?? [])]
        .find((x) => x.dataset.dockKey === k) ?? null;
      if (!el) void Promise.resolve().then(() => goneRef.current("gone"));
      return el;
    },
  });
  goneRef.current = sel.clear;
  const at = sel.selected?.key ?? null;
  React.useLayoutEffect(() => store.pick(at), [store, at]);
  const { clear, select } = sel;
  store.gone = () => clear("gone");
  const ctx = React.useMemo<Surface>(() => ({ store, member, clear: (how = "done") => clear(how), select }),
    [store, member, clear, select]);
  return (
    <Ctx.Provider value={ctx}>
      {children}
      <SurfaceDock id={id} label={label} boxRef={boxRef} sel={sel} store={store} rootRef={rootRef} actionsRef={actionsRef} />
    </Ctx.Provider>
  );
}

function SurfaceDock({ id, label, boxRef, sel, store, rootRef, actionsRef }: {
  id: string;
  label: string;
  boxRef: React.RefObject<HTMLElement | null>;
  sel: Selection;
  store: DockStore;
  rootRef?: DockRef;
  actionsRef?: DockRef;
}) {
  React.useSyncExternalStore(store.subscribe, store.version, store.version);
  const picked = sel.selected;
  const fns = store.fns(picked?.key ?? null);
  const home = store.home();
  const atEl = !!(picked && fns);
  const dockRoot = React.useCallback((el: HTMLElement | null) => {
    const offs = [attach(rootRef, el), atEl ? attach(actionsRef, el) : undefined];
    return () => { for (const off of offs) if (typeof off === "function") off(); };
  }, [rootRef, actionsRef, atEl]);
  return (
    <Dock id={id} label={label} containerRef={boxRef} groups={home ?? []} rootRef={dockRoot}
      selection={picked && fns ? { key: picked.key, element: picked.element, items: fns.items, prefer: fns.prefer,
        onClear: (how) => sel.clear(how) } : null} />
  );
}

function attach(ref: DockRef | undefined, el: HTMLElement | null): (() => void) | void {
  if (!ref) return undefined;
  if (typeof ref === "function") return (ref as (e: HTMLElement | null) => void | (() => void))(el) ?? undefined;
  (ref as React.RefObject<HTMLElement | null>).current = el;
  return () => { (ref as React.RefObject<HTMLElement | null>).current = null; };
}

/** Makes an item one of its surface's elements: spread what it returns on the item's element.
 *  `fns` null = no functions now (it is no element). Outside a surface it returns nothing. */
export function useDockElement(key: string, fns: DockFns | null, o: DockRowOptions) {
  const s = React.useContext(Ctx);
  const on = !!(s && fns);
  // the functions close over the item's state: handed over on every render
  React.useLayoutEffect(() => {
    if (s && fns) s.store.put(key, fns);
  });
  React.useLayoutEffect(() => {
    if (!s || !on) return undefined;
    return () => s.store.drop(key);
  }, [s, key, on]);
  if (!on) return {};
  return { ...dockRow(key, o), ...(s.member ? { "data-okuro-member": s.member } : {}) };
}

/** An opened item's functions are the Dock's line while it is open (Q4): `groups` null = closed. */
export function useDockOpened(owner: string, groups: DockGroup[] | null) {
  const s = React.useContext(Ctx);
  const on = !!(s && groups);
  React.useLayoutEffect(() => {
    if (s && groups) s.store.open(owner, groups);
  });
  React.useLayoutEffect(() => {
    if (!s || !on) return undefined;
    return () => s.store.open(owner, null);
  }, [s, owner, on]);
  return on;
}

/** useDockOpened as a part: place it where the opened item is drawn (inside its surface). */
export function DockLine({ owner, groups }: { owner: string; groups: DockGroup[] | null }) {
  useDockOpened(owner, groups);
  return null;
}

/** The surface's selection: `clear` sends the Dock home (after a function that leaves the item). */
export function useDockPick(): { clear(how?: string): void; select(key: string): void } | null {
  return React.useContext(Ctx);
}

/** The Undo window of a destructive function (component.toast; never a confirm): `hide` takes
 *  the item off at once, `send` goes when the toast ends, `show` puts it back on Undo. Whatever
 *  is still held when the page goes is sent then. */
export function useHeldBack() {
  const say = useDockToast();
  const held = React.useRef(new Map<string, () => void>());
  React.useEffect(() => {
    const all = held.current;
    return () => {
      for (const send of [...all.values()]) send();
      all.clear();
    };
  }, []);
  return React.useCallback((key: string, text: string, o: {
    hide?(): void; show?(): void; send(): unknown;
  }) => {
    if (held.current.has(key)) return;
    o.hide?.();
    const send = () => {
      if (!held.current.delete(key)) return;
      void o.send();
    };
    held.current.set(key, send);
    say(text, {
      action: { label: "Undo", onClick: () => { if (held.current.delete(key)) o.show?.(); } },
      onGone: (how) => { if (how === "ended") send(); },
    });
  }, [say]);
}
