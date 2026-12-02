// <!-- AGENT_HEADER
// role: code
// purpose: What every list surface shares (Prompt Sets P4 drawer, P6 Lists
//   page, the AI list card): the library's query key and reader, the words
//   for where a list came from, and the "Looks right" gate — the one
//   mutation that lets a run use an AI list. Moved out of list-drawer.tsx so
//   the AI card can live in its own file without an import cycle.
//   useSetLists: the lists a Prompt's sets name that the library listing
//   lacks, read by id — an ARCHIVED list answers (it stays readable by id),
//   a DELETED one answers 404 (owner 2026-10-19 "B: Prompts never block").
//   useListsChanged: what every change to a list refreshes — the library
//   (and every list read by id) AND the Make box's count, whose expand key
//   carries only the Prompt and its drafts, not the library's items.
// index: LISTS_KEY | ARCHIVED_KEY | EXPAND_KEY | listKey | useLists | useSetLists | useListsChanged |
//   LIST_ORIGIN | useLooksRight | escaped
// AGENT_HEADER_END -->
import { useMemo, type KeyboardEvent } from "react";
import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/api";
import { promptSetsApi, type PromptListRecord } from "@/lib/make-api";

export const LISTS_KEY = ["prompt-sets", "lists"] as const;
/** The archived lists (P6) — under LISTS_KEY, so one invalidation refreshes both. */
export const ARCHIVED_KEY = [...LISTS_KEY, "archived"] as const;

/** The prefix of the Make box's expand query (make-tab: ["prompt-sets",
 *  "expand", <the Prompt and its drafts>]). A library list's items are not in
 *  that key, so a change to a list asks the count again through this prefix. */
export const EXPAND_KEY = ["prompt-sets", "expand"] as const;

/** After a list changed (edited, recreated, undone, archived, deleted, checked):
 *  the library and every list read by id, and the Make box's count. */
export function useListsChanged() {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: LISTS_KEY });
    void qc.invalidateQueries({ queryKey: EXPAND_KEY });
  };
}

/** The library, read once and shared (the drawer and the field read the same).
 *  `enabled` false = not read yet (a Make without sets asks for nothing new).
 *  Archived lists are not in it (P6). */
export function useLists(enabled = true) {
  return useQuery({ queryKey: LISTS_KEY, queryFn: () => promptSetsApi.lists(), enabled });
}

/** One list read by its id — under LISTS_KEY, so a change to the library
 *  (a delete on the Lists page, Keep in your lists) reads it again. */
export const listKey = (id: string) => [...LISTS_KEY, "by-id", id] as const;

/** The lists a Prompt's sets read, as the box shows them: the library, plus
 *  each id in `ids` the library listing lacks, read by its id — an archived
 *  list is found that way. `gone`: the ids that answered 404 — lists that
 *  were deleted. A list that could not be read for another reason is in
 *  neither: nothing is claimed about it. Pass draft ids out of `ids`: a draft
 *  lives with the Prompt and is never asked for. `enabled` false = ask
 *  nothing yet (wait for the library listing). */
export function useSetLists(ids: readonly string[], library: PromptListRecord[], enabled = true) {
  const ask = useMemo(() => {
    const known = new Set(library.map((l) => l.id));
    return [...new Set(ids)].filter((id) => !known.has(id)).sort();
  }, [ids, library]);
  const answers = useQueries({
    queries: ask.map((id) => ({
      queryKey: listKey(id),
      queryFn: () => promptSetsApi.list(id),
      enabled,
      retry: false,
      staleTime: 30_000,
    })),
  });
  // one key for what came back, so the derived lists keep their identity
  const seen = answers.map((a, i) => `${ask[i]}:${a.dataUpdatedAt}:${a.errorUpdatedAt}:${a.fetchStatus}`).join("|");
  return useMemo(() => {
    const found: PromptListRecord[] = [];
    const gone = new Set<string>();
    answers.forEach((a, i) => {
      if (a.data) found.push(a.data);
      else if (a.error instanceof ApiError && a.error.status === 404) gone.add(ask[i]!);
    });
    // still asking: whether a set's list was deleted is not known yet
    const pending = answers.some((a) => a.fetchStatus === "fetching" && !a.data && !a.error);
    return { lists: found.length ? [...library, ...found] : library, gone, pending };
    // `seen` stands for `answers` (a new array every render)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [library, seen]);
}

/** Where a list came from, in the words every list surface uses. */
export const LIST_ORIGIN: Record<string, string> = { yours: "yours", ai: "written by AI", made: "from Made" };

/** "Looks right": the person has read an AI list, and from now on a run may
 *  use it (POST /lists/{id}/check). The one gate, wherever the button sits. */
export function useLooksRight(onDone?: () => void) {
  const changed = useListsChanged();
  return useMutation({
    mutationFn: (listId: string) => promptSetsApi.checkList(listId),
    onSuccess: () => {
      changed();
      onDone?.();
    },
  });
}

/** Escape, once: true when it is, and the key goes no further (the list
 *  editor's asks, the opened list, New list). */
export function escaped(e: KeyboardEvent): boolean {
  if (e.key !== "Escape") return false;
  e.preventDefault();
  e.stopPropagation();
  return true;
}
