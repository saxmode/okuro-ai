// <!-- AGENT_HEADER
// role: code
// purpose: The PART side of the Dock's element mode: a part a page renders but does not own (a
//   prism block, the slides asset panel, a layer list) answers for its own Dock keys, and the
//   page that hosts the one Dock (useElementDock) asks it when one of them is picked. Kept apart
//   from use-element-dock.ts and free of runtime imports from the Dock, so a part also renders in a
//   bundle without one (the exported prism deck): there the host is null and the part keeps its
//   own controls.
// index: DockFunctionsOf | DockFunctionsHost | DockFunctionsProvider | useDockFunctions | useDockHost
// AGENT_HEADER_END -->
import * as React from "react";
import type { DockItem } from "@/components/ui/dock";

/** A picked key → its Dock line (primary last), or nothing when the key is not this part's. */
export type DockFunctionsOf = (key: string) => DockItem[] | null | undefined;

/** What a page that hosts the Dock hands to the parts it renders: they add their own keys'
 *  functions, and `clear` sends the bar home before a function takes its item off the page. */
export interface DockFunctionsHost {
  add(fn: { current: DockFunctionsOf }): () => void;
  clear(how: string): void;
}

const HostContext = React.createContext<DockFunctionsHost | null>(null);
/** <DockFunctionsProvider value={host}> around the parts that answer for their own keys;
 *  value={null} under a layer the Dock cannot reach (a portalled overlay): the parts keep theirs. */
export const DockFunctionsProvider = HostContext.Provider;

/** Answer for your own keys (read fresh each time the page asks). Returns the host — null where no
 *  page hosts a Dock: then the part keeps its own controls. */
export function useDockFunctions(fn: DockFunctionsOf): DockFunctionsHost | null {
  const host = React.useContext(HostContext);
  const ref = React.useRef(fn);
  ref.current = fn;
  React.useLayoutEffect(() => host?.add(ref), [host]);
  return host;
}

/** The host, for a list whose rows answer for their keys: their <ul> is a DOCK_LIST exactly while
 *  they are Dock rows (under a host), a plain list otherwise. */
export function useDockHost(): DockFunctionsHost | null {
  return React.useContext(HostContext);
}
