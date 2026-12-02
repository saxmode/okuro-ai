// <!-- AGENT_HEADER
// role: code
// purpose: ENTRY POINT · the save coordinator shared by the two editor leaves
//   — debounce, one-write-at-a-time, the empty-canvas clobber guard, the
//   no-op-revision guard, base_rev conflict adoption, stale-save cancellation.
// AGENT_HEADER_END -->
//
// THIS ENTRY IS WHERE THE ADDRESS DEFECT WAS FIXED ONCE. The coordinator used
// to call `window.history.replaceState` itself; it now takes an injected
// `syncId` callback, so a late write from a departing pane goes through the
// router instead of stamping this document's id onto the arriving leaf.
export {
  DEBOUNCE_MS,
  useGraphEditor,
  type GraphEditorApi,
  type GraphEditorOptions,
  type SaveBody,
  type SavedDoc,
  type SaveState,
} from "./editor/use-graph-editor";
// Undo/redo — the first editing behaviour moved out of /flow (option A).
export {
  HISTORY_DEBOUNCE_MS,
  HISTORY_LIMIT,
  useGraphHistory,
  type GraphHistory,
  type GraphHistoryOptions,
} from "./editor/use-graph-history";
// Selection — derived from the canvas's node.selected (option A, step 2).
export { useGraphSelection, type GraphSelection } from "./editor/use-graph-selection";
// Keyboard shortcuts and clipboard (option A, step 3).
export {
  useGraphKeyboard,
  type AlignDir,
  type GraphKeyActions,
  type GraphKeyboardOptions,
} from "./editor/use-graph-keyboard";
// Where a new node goes — the one placement rule (D1): the nearest spot no node's box covers.
export { FREE_GAP, blockBox, freeSpot, type Box as PlacedBox } from "./editor/free-spot";
export {
  PASTE_OFFSET,
  useGraphClipboard,
  type GraphClipboardOptions,
  type PortRemap,
} from "./editor/use-graph-clipboard";
// The editor shell on every size (option A, step 4): side panel state. The tools are
// each editor's instance of the one Dock (components/ui/dock, the okuro-action-bar M3);
// where the Dock is — the picked node, nodes or connection — is shared.
export {
  useEditorSidePanel,
  type EditorSidePanel,
  type EditorSidePanelOptions,
} from "./editor/use-editor-side-panel";
export { useGraphDock, type GraphDockOptions, type GraphDockPick, type GraphDockTarget } from "./editor/use-graph-dock";
