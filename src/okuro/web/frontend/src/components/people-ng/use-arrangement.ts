/**
 * MAP › People — the arrangement as the page holds it (PEOPLE-PORT W4, R4 §5).
 *
 *   layout     the server's arrangement, hydrated before the People view
 *              mounts (`usePeopleLayout`), then edited in the query cache
 *   edit(doc)  the owner changed it: the cache takes it at once, the saver
 *              sends it (debounced, fingerprint-guarded) through
 *              `useOwnerMutation` — the one owner write, fenced at a lock
 *   saveState  "not-saved" after a 403 or a failed send (L4)
 *
 * A successful PUT puts `saved_at` into the cache with setQueryData and NEVER
 * invalidates: a refetch would land the server's copy over an edit made while
 * the PUT was in flight. The saver learns what the server holds from the read
 * itself (`usePeopleLayout`'s onRead), never from the cache, which also holds
 * the page's own edits.
 */

import { useCallback, useEffect, useSyncExternalStore } from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ownerApi, type PeopleLayout } from "@/lib/people-ng-owner-api";
import { createArrangementSaver, type ArrangementSaver, type SaveState, type ServerLayout } from "./arrangement-save";
import { ownerEpoch, useOwnerMutation } from "./owner/session";
import type { Arrangement } from "./people-map";
import { LAYOUT_KEY, usePeopleLayout } from "./queries";

type PutVars = { doc: Arrangement; keepalive: boolean; baseRevision: string | null };

/**
 * ONE saver per query client, not per mount: the cached arrangement outlives
 * MAP (the query is "static"), so what the server holds must outlive it too —
 * a saver born on a remount would never see a server read and never send.
 * It writes through the newest mount's owner mutation.
 */
type SaverStore = {
  saver: ArrangementSaver;
  put: ((v: PutVars) => Promise<unknown>) | null;
  state: SaveState;
  listeners: Set<() => void>;
};
const STORES = new WeakMap<QueryClient, SaverStore>();

function saverFor(qc: QueryClient): SaverStore {
  const known = STORES.get(qc);
  if (known) return known;
  const store: SaverStore = { put: null, state: "idle", listeners: new Set(), saver: null as unknown as ArrangementSaver };
  // Only ever UPDATES a cached arrangement: after a purge there is none, and
  // owner data must not be put back (W4 delta N2).
  const show = (doc: ServerLayout, whole?: PeopleLayout) =>
    qc.setQueryData<PeopleLayout>(LAYOUT_KEY, (old) =>
      old ? (whole ?? { ...old, positions: doc.positions, groups: doc.groups, revision: doc.revision ?? old.revision }) : old,
    );
  store.saver = createArrangementSaver({
    put: (doc, o) => (store.put ? store.put({ doc, ...o }) : Promise.reject(new Error("MAP is closed"))),
    // A 409 stale_layout: the saver re-reads the server's copy (owner level),
    // fenced like useOwnerMutation: an answer that lands after a lock is
    // dropped, and the change reads "not saved".
    refetch: async () => {
      const epoch = ownerEpoch(qc);
      const fresh = await ownerApi.layout();
      if (ownerEpoch(qc) !== epoch) throw new Error("the owner view locked during the re-read");
      return fresh;
    },
    onRebased: (doc) => show(doc),
    onReloaded: (fresh) => show(fresh, fresh as PeopleLayout),
    onState: (st) => {
      store.state = st;
      for (const l of store.listeners) l();
    },
  });
  STORES.set(qc, store);
  return store;
}

export function useArrangement(enabled: boolean) {
  const qc = useQueryClient();
  const store = saverFor(qc);
  const saver = store.saver;
  const saveState = useSyncExternalStore(
    useCallback(
      (l: () => void) => {
        store.listeners.add(l);
        return () => {
          store.listeners.delete(l);
        };
      },
      [store],
    ),
    () => store.state,
    () => store.state,
  );

  const put = useOwnerMutation({
    mutationKey: ["people-layout"],
    mutationFn: ({ doc, keepalive, baseRevision }: PutVars) => ownerApi.putLayout(doc, { keepalive, baseRevision }),
    onSuccess: (res) => {
      qc.setQueryData<PeopleLayout>(LAYOUT_KEY, (old) =>
        old ? { ...old, saved_at: res.saved_at, revision: res.revision } : old,
      );
    },
  });
  store.put = put.mutateAsync;

  // A server read (the first, or the one after an unlock) is what the server holds.
  const query = usePeopleLayout(enabled, saver.hydrate);

  // Closing or hiding the tab mid-debounce sends the last change, keepalive;
  // leaving MAP sends it too.
  useEffect(() => {
    const flush = () => saver.flush({ keepalive: true });
    const onHidden = () => {
      if (document.visibilityState === "hidden") flush();
    };
    window.addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", onHidden);
    return () => {
      window.removeEventListener("pagehide", flush);
      document.removeEventListener("visibilitychange", onHidden);
      saver.flush();
    };
  }, [saver]);

  const edit = useCallback(
    (doc: Arrangement) => {
      qc.setQueryData<PeopleLayout>(LAYOUT_KEY, (old) =>
        old ? { ...old, positions: doc.positions, groups: doc.groups } : old,
      );
      saver.schedule(doc);
    },
    [qc, saver],
  );

  return { query, layout: query.data, edit, saveState };
}
