import { useDrillStep } from "@/hooks/use-drill-step";

/**
 * Sync a `<Tabs>` active value with the URL `?tab=` query string so
 * refresh, back/forward, and bookmarks preserve tab state.
 *
 * `defaultValue` is returned when no `?tab=` is present. Unknown values
 * in the URL are passed through — the `Tabs` component tolerates that.
 *
 * A TAB PICK IS A DRILL STEP (`use-drill-step.ts`, phone audit C5 2026-09-27).
 * It used to REPLACE the URL, and it deleted the param for the default tab.
 * On a phone the tab list and the tab are two screens, so Back after picking
 * a section left Settings entirely. Now the first pick pushes and later picks
 * replace, so Back returns to the list. `open` says whether a tab was picked at
 * all: a phone shows the list until one is. The default tab is written like
 * any other, because picking it has to open it too.
 */
export function useUrlTab(defaultValue: string, paramName: string = "tab") {
  const drill = useDrillStep(paramName);
  return {
    value: drill.value ?? defaultValue,
    onValueChange: drill.open,
    open: drill.value != null,
    back: drill.back,
  };
}
