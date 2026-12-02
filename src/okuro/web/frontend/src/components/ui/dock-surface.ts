// <!-- AGENT_HEADER
// role: code
// purpose: THE PAGE A NESTED LIST'S DOCK LIVES IN (element mode, owner 2026-11-27). A list
//   rendered deep inside a page (a settings tab, a panel shared by two pages, a dialog's body)
//   cannot be its own Dock surface: a surface the height of a row puts the bar ON the row. So the
//   page marks its root `data-dock-surface` (and `relative`), and every list inside it uses that
//   root, the bar placed in the page's box. Outside a marked page the list's own root is the
//   surface. ONE SELECTION PER SURFACE: two useDockSelection hooks on one box both pick the same
//   key on a click, and the base's one-pick-per-page lets only the last keep it (measured live:
//   /system/scheduled's runs lost every pick to the daemon-jobs hook) — so a page with several
//   lists runs ONE hook at its root (DockSurfaceProvider + useDockSurfaceRoot) and every list reads
//   it (useListSelection); a list with no provider around it runs its own. `InSurface` renders the
//   Dock INTO the surface element, so the bar's offset parent is the box it is placed in.
// index: DOCK_SURFACE | useDockSurface | useDockSurfaceRoot | DockSurfaceProvider | useListSelection | InSurface
// AGENT_HEADER_END -->
import * as React from "react";
import { createPortal } from "react-dom";
import { useDockSelection } from "@/components/ui/dock";

/** Spread on a page root (with `relative`): the Dock surface of every list inside it. */
export const DOCK_SURFACE = { "data-dock-surface": "" } as const;

/** The surface of the list whose root is `own`: the nearest marked page around it, else `own`.
 *  A getter, read when the Dock and the selection read it — after mount, never during render. */
export function useDockSurface(own: React.RefObject<HTMLElement | null>): React.RefObject<HTMLElement | null> {
  return React.useMemo(() => {
    const ref = {
      get current(): HTMLElement | null {
        const el = own.current;
        return el?.parentElement?.closest<HTMLElement>("[data-dock-surface]") ?? el;
      },
    };
    return ref as React.RefObject<HTMLElement | null>;
  }, [own]);
}

/** The Dock, rendered inside the surface element (its box is where the bar is placed). The element is
 *  read after each commit — on the first render the page's DOM is not attached yet — so a Dock mounted
 *  for good (invisible at home with an empty line) appears once its surface exists. */
export function InSurface({ surface, children }: { surface: React.RefObject<HTMLElement | null>; children: React.ReactNode }) {
  const [el, setEl] = React.useState<HTMLElement | null>(null);
  const read = () => {
    const next = surface.current;
    setEl((prev) => (prev === next ? prev : next));
  };
  // before paint where the surface is already attached; and once more after every ref of the commit
  // is (a surface that is this Dock's own ancestor gets its ref only after the child's layout effects)
  React.useLayoutEffect(read);
  React.useEffect(read);
  return el ? createPortal(children, el) : null;
}

type Selection = ReturnType<typeof useDockSelection>;
interface SharedSurface { sel: Selection; surface: React.RefObject<HTMLElement | null> }
const Shared = React.createContext<SharedSurface | null>(null);

/** The page's ONE selection, for a root marked as the surface of several lists:
 *  `const root = useDockSurfaceRoot()` · `<DockSurfaceProvider value={root.value}>` ·
 *  `<div ref={root.ref} {...DOCK_SURFACE}>`. */
export function useDockSurfaceRoot<T extends HTMLElement = HTMLDivElement>() {
  const ref = React.useRef<T | null>(null);
  const sel = useDockSelection(ref);
  const value = React.useMemo<SharedSurface>(() => ({ sel, surface: ref }), [sel]);
  return { ref, value };
}
export const DockSurfaceProvider = Shared.Provider;

/** A list's selection and surface: the page's one selection where a provider is around it, else its
 *  own hook on its surface (the nearest marked root, or its own root). */
export function useListSelection(own: React.RefObject<HTMLElement | null>): { surface: React.RefObject<HTMLElement | null>; sel: Selection } {
  const shared = React.useContext(Shared);
  const surface = useDockSurface(own);
  // the page's one selection serves a list INSIDE the page's root; a list in a portal (a dialog, a
  // sheet, a full-screen view — React context crosses portals, the DOM does not) runs its own
  const within = React.useCallback(() => {
    const root = shared?.surface.current;
    const o = own.current;
    return !!(root && o && root.contains(o));
  }, [shared, own]);
  const [inPage, setInPage] = React.useState(!!shared);
  React.useLayoutEffect(() => { const v = within(); setInPage((p) => (p === v ? p : v)); });
  // where the page's selection serves, the list's own hook never listens (a box of null)
  const box = React.useMemo(() => ({
    get current(): HTMLElement | null { return within() ? null : surface.current; },
  }) as React.RefObject<HTMLElement | null>, [within, surface]);
  const mine = useDockSelection(box);
  return shared && inPage ? { surface: shared.surface, sel: shared.sel } : { surface, sel: mine };
}
