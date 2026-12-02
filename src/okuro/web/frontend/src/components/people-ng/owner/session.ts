/**
 * PEOPLE-NG — the owner session on the client (contract r2 UL; frozen shapes
 * v1 §5.2, §6). One definition, used by every PEOPLE-NG surface, B4's
 * capture cards included:
 *
 *   useOwnerSession()   { unlocked, expiresAt, session, requestUnlock(), lock() }
 *   useOwnerLevel()     "owner" | "agent" — which projection a read asks for
 *   ownerKey(…)         every owner query's key, under [PEOPLE_NG_KEY, "owner"]
 *   useOwnerSessionWatch()   mounted once by the leaf: a 403
 *                       `owner_session_required` on ANY query or mutation
 *                       flips the page to locked
 *
 * LOCKING PURGES THE CACHE. A lock, an expiry or a 403 removes every
 * `[PEOPLE_NG_KEY, "owner", …]` query, so a locked screen (a screen-share,
 * a walk away) can never repaint owner data from memory. Owner queries are
 * `enabled` only while unlocked, so none fires while locked.
 *
 * …AND EVERY OWNER WRITE (review M4). A mutation keeps its variables, its
 * answer and its closure for gcTime after it settles — the unlock secret, an
 * export, a survey answer. Every PEOPLE-NG write goes through
 * `useOwnerMutation` (keyed under OWNER_WRITE), and a purge removes them all;
 * a write still in flight at the lock settles without its callbacks (D1). The
 * unlock call also leaves the cache as soon as it settles. Owner
 * state kept outside the cache (B4's composer drafts) registers with
 * `onOwnerPurge` and is told why: "lock", "expired" or "write-refused" (a
 * draft is kept only across a 403 on a save — owner ruling).
 *
 * The status read never slides the TTL (B1 §2.3), so polling it cannot keep a
 * session alive; the client re-reads it when the known expiry passes, and on
 * window focus.
 *
 * A LOCK NEVER FAILS OPEN (review M2). The Lock button locks this page at
 * once and holds a local lock intent: the status's `unlocked` is ignored until
 * the server confirms the lock or the owner unlocks again. A failed lock
 * request keeps the page locked and says so (`lockFailed`, with a retry). A
 * status read already in flight when the page locks cannot write `unlocked`
 * back over it (the lock epoch).
 */

import { useCallback, useEffect, useRef, useSyncExternalStore } from "react";
import {
  useMutation,
  useQuery,
  useQueryClient,
  type MutationKey,
  type QueryClient,
  type UseMutationOptions,
  type UseMutationResult,
} from "@tanstack/react-query";
import { PEOPLE_NG_KEY } from "@/lib/people-ng-api";
import { toast } from "@/components/ui/toast";
import { isOwnerSessionRequired, ownerApi, type OwnerSession } from "@/lib/people-ng-owner-api";
import { parseApiDate } from "@/lib/format";

export const OWNER_KEY = [PEOPLE_NG_KEY, "owner"] as const;
/** NOT under OWNER_KEY: the status must survive the purge it triggers. */
export const OWNER_STATUS_KEY = [PEOPLE_NG_KEY, "owner-status"] as const;

export function ownerKey(...parts: unknown[]) {
  return [...OWNER_KEY, ...parts] as const;
}

/**
 * A 403 `owner_session_required` is final: retrying it only keeps owner data
 * on screen after the server said the session is gone (review m2). Anything
 * else keeps the app's one retry.
 */
export function ownerRetry(failures: number, error: unknown): boolean {
  return !isOwnerSessionRequired(error) && failures < 1;
}

/** The options every owner read shares; spread first: `useQuery({ ...OWNER_READ, queryKey: ownerKey(…), … })`. */
export const OWNER_READ = { retry: ownerRetry } as const;

/** The mutationKey of every PEOPLE-NG write: under OWNER_KEY, so a purge finds it. */
export const OWNER_WRITE = ownerKey("write");

/** Why the owner data went: the Lock button, the session ended, or a write was refused (403). */
export type OwnerPurgeReason = "lock" | "expired" | "write-refused";

const PURGE_LISTENERS = new Set<(why: OwnerPurgeReason) => void>();

/**
 * Owner state kept OUTSIDE the query cache (a module-level draft map) clears
 * itself here. Returns the unsubscribe. Called on every purge, once.
 */
export function onOwnerPurge(fn: (why: OwnerPurgeReason) => void): () => void {
  PURGE_LISTENERS.add(fn);
  return () => {
    PURGE_LISTENERS.delete(fn);
  };
}

/**
 * Every owner query and every owner write leave the cache; outside state is
 * told why. The lock epoch moves with EVERY purge — the Lock button, an expiry,
 * a 403, a status re-read — so a read or a write still in flight is fenced
 * whichever way the page learned it is locked.
 */
function purgeOwner(qc: QueryClient, why: OwnerPurgeReason): void {
  setLock(qc, { epoch: lockStore(qc).state.epoch + 1 });
  qc.removeQueries({ queryKey: OWNER_KEY });
  const mutations = qc.getMutationCache();
  for (const m of mutations.findAll({ mutationKey: OWNER_KEY })) mutations.remove(m);
  for (const fn of PURGE_LISTENERS) fn(why);
}

// ── The local lock, per query client (outside the cache a purge could drop) ─

type LockState = {
  /** The owner pressed Lock and the server has not confirmed it yet. */
  intent: boolean;
  /** The last lock request failed: the server session may still be open. */
  failed: unknown;
  locking: boolean;
  /** Bumped by every local lock; a status read begun before it is stale. */
  epoch: number;
};
type LockStore = { state: LockState; listeners: Set<() => void> };

const LOCKS = new WeakMap<QueryClient, LockStore>();

function lockStore(qc: QueryClient): LockStore {
  let store = LOCKS.get(qc);
  if (!store) {
    store = { state: { intent: false, failed: null, locking: false, epoch: 0 }, listeners: new Set() };
    LOCKS.set(qc, store);
  }
  return store;
}

function setLock(qc: QueryClient, patch: Partial<LockState>): void {
  const store = lockStore(qc);
  store.state = { ...store.state, ...patch };
  for (const l of store.listeners) l();
}

function useLockState(qc: QueryClient): LockState {
  const store = lockStore(qc);
  const subscribeLock = useCallback(
    (l: () => void) => {
      store.listeners.add(l);
      return () => {
        store.listeners.delete(l);
      };
    },
    [store],
  );
  return useSyncExternalStore(subscribeLock, () => store.state, () => store.state);
}

/**
 * The lock epoch: it moves with EVERY purge (Lock, expiry, a 403, a status
 * re-read). A write into the owner cache that does not go through
 * useOwnerMutation fences itself with it — take it before the request, drop
 * the answer when it moved (W4 delta N2: MAP's re-read after a 409).
 */
export function ownerEpoch(qc: QueryClient): number {
  return lockStore(qc).state.epoch;
}

/** The status, read so that an answer to a read begun before a local lock cannot reopen it. */
function readStatus(qc: QueryClient): Promise<OwnerSession> {
  const epoch = lockStore(qc).state.epoch;
  return ownerApi
    .status()
    .then((s) => (lockStore(qc).state.epoch === epoch ? s : { ...s, unlocked: false, expires_at: null }));
}

/** Locked on this client: status says so, and every owner query and write is gone. */
export function lockLocally(qc: QueryClient, why: OwnerPurgeReason = "lock"): void {
  qc.setQueryData<OwnerSession | undefined>(OWNER_STATUS_KEY, (s) =>
    s ? { ...s, unlocked: false, expires_at: null } : s,
  );
  purgeOwner(qc, why);
}

/**
 * The Lock button: this page locks now, the server is asked to follow. Until
 * it confirms, the local intent keeps the page locked whatever a status read
 * says; a failure is kept for the badge to show, with a retry.
 */
export function lockOwnerView(qc: QueryClient): void {
  setLock(qc, { intent: true, failed: null, locking: true });
  lockLocally(qc);
  ownerApi.lock().then(
    (s) => {
      if (s.unlocked) {
        setLock(qc, { failed: new Error("the server kept the session open"), locking: false });
        return;
      }
      qc.setQueryData(OWNER_STATUS_KEY, s);
      setLock(qc, { intent: false, failed: null, locking: false });
    },
    (e: unknown) => setLock(qc, { failed: e ?? new Error("lock failed"), locking: false }),
  );
}

// ── The unlock dialog's open state: one per app, reachable from anywhere ────

let dialogOpen = false;
const listeners = new Set<() => void>();
function setDialogOpen(open: boolean) {
  dialogOpen = open;
  for (const l of listeners) l();
}
function subscribe(l: () => void) {
  listeners.add(l);
  return () => listeners.delete(l);
}

/** Open the unlock dialog (any surface's Unlock button, or a 403). */
export function requestUnlock(): void {
  setDialogOpen(true);
}

/**
 * THE "owner view is locked" answer to a refused write (review m8): a 403
 * `owner_session_required` says so in words, opens the unlock dialog and
 * returns true; anything else returns false for the caller's own words.
 * (The leaf's watch locks the page either way.)
 */
export function refusedForLock(e: unknown, what: string): boolean {
  if (!isOwnerSessionRequired(e)) return false;
  toast.error(`${what} — the owner view is locked. Unlock it, then try again.`);
  requestUnlock();
  return true;
}

/** Close it from outside a component (tests, a lock elsewhere). */
export function closeUnlockDialog(): void {
  setDialogOpen(false);
}

export function useUnlockDialog(): [boolean, (open: boolean) => void] {
  const open = useSyncExternalStore(subscribe, () => dialogOpen, () => false);
  return [open, setDialogOpen];
}

// ── Hooks ────────────────────────────────────────────────────────────────────

const MAX_TIMER_MS = 2_147_483_647;

function expired(expiresAt: string | null | undefined, now = Date.now()): boolean {
  if (!expiresAt) return false;
  const t = parseApiDate(expiresAt).getTime();
  return !Number.isNaN(t) && t <= now;
}

export function useOwnerSession() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: OWNER_STATUS_KEY,
    queryFn: () => readStatus(qc),
    staleTime: 30_000,
    refetchOnWindowFocus: true,
    retry: false,
  });
  const lockState = useLockState(qc);
  const session = q.data;
  const unlocked = !lockState.intent && session?.unlocked === true && !expired(session.expires_at);

  return {
    unlocked,
    expiresAt: unlocked ? (session?.expires_at ?? null) : null,
    session,
    statusLoading: q.isLoading,
    requestUnlock,
    lock: () => lockOwnerView(qc),
    locking: lockState.locking,
    /** The last Lock request failed; the page stays locked until a lock succeeds or an unlock. */
    lockFailed: lockState.intent && lockState.failed != null,
  };
}

/** Which projection a read asks for: the owner's only while unlocked. */
export function useOwnerLevel(): "owner" | "agent" {
  return useOwnerSession().unlocked ? "owner" : "agent";
}

/** The unlock call, for the dialog. On success the status is the server's answer. */
export function useUnlock() {
  const qc = useQueryClient();
  return useMutation({
    mutationKey: ownerKey("unlock"),
    // The secret is this mutation's variables: gone from the cache the moment nothing watches it.
    gcTime: 0,
    mutationFn: (secret: string) => ownerApi.unlock(secret),
    onSuccess: (s) => {
      qc.setQueryData(OWNER_STATUS_KEY, s);
      // Unlocking again is the owner's call: it lifts a lock the server never confirmed.
      if (s.unlocked) setLock(qc, { intent: false, failed: null });
    },
  });
}

type Fenced<TOnMutate> = { epoch: number; inner: TOnMutate | undefined };

/** A caller's own key stays, under OWNER_WRITE, so a purge always finds the write. */
function ownerWriteKey(key: MutationKey | undefined): MutationKey {
  if (!key) return OWNER_WRITE;
  return OWNER_WRITE.every((part, i) => key[i] === part) ? key : [...OWNER_WRITE, ...key];
}

/**
 * THE owner write — every PEOPLE-NG write goes through here (guard:
 * owner/purge.test.tsx). Keyed under OWNER_WRITE, so a purge removes it (M4).
 *
 * A WRITE IN FLIGHT WHEN THE PAGE LOCKS IS FENCED (review D1). The purge
 * removes the mutation from the cache, but its request is still out; when it
 * settles, the caller's onSuccess would put owner data back into the purged
 * root (setQueryData) or refetch it. The lock epoch is taken when the write
 * starts; if a purge moved it, the caller's onSuccess / onError / onSettled do
 * not run — the page is locked, and nothing owner-level may land on it.
 */
export function useOwnerMutation<TData = unknown, TError = Error, TVariables = void, TOnMutate = unknown>(
  options: UseMutationOptions<TData, TError, TVariables, TOnMutate>,
): UseMutationResult<TData, TError, TVariables, Fenced<TOnMutate>> {
  const qc = useQueryClient();
  const { mutationKey, onMutate, onSuccess, onError, onSettled, ...rest } = options;
  const live = (f: Fenced<TOnMutate> | undefined) => f !== undefined && f.epoch === lockStore(qc).state.epoch;
  return useMutation<TData, TError, TVariables, Fenced<TOnMutate>>({
    ...rest,
    mutationKey: ownerWriteKey(mutationKey),
    onMutate: async (variables, context) => {
      const epoch = lockStore(qc).state.epoch; // before the request leaves
      return { epoch, inner: onMutate ? await onMutate(variables, context) : undefined };
    },
    onSuccess: (data, variables, f, context) =>
      live(f) ? onSuccess?.(data, variables, f.inner as TOnMutate, context) : undefined,
    onError: (error, variables, f, context) => (live(f) ? onError?.(error, variables, f?.inner, context) : undefined),
    onSettled: (data, error, variables, f, context) =>
      live(f) ? onSettled?.(data, error, variables, f?.inner, context) : undefined,
  });
}

/**
 * Mounted ONCE, by the leaf: any query or mutation that answers 403
 * `owner_session_required` means the session is gone (expired, locked in
 * another tab, server restarted) — lock locally, whoever asked.
 */
export function useOwnerSessionWatch(): void {
  const qc = useQueryClient();
  const { session, unlocked } = useOwnerSession();

  // However the page learns it is locked — the Lock button, an expiry, a
  // status re-read on focus, another tab — the owner cache goes with it. A
  // local lock (its epoch moved) already purged and said why; anything else
  // is the session ending.
  const wasUnlocked = useRef(unlocked);
  const seenEpoch = useRef(lockStore(qc).state.epoch);
  useEffect(() => {
    const epoch = lockStore(qc).state.epoch;
    if (wasUnlocked.current && !unlocked && epoch === seenEpoch.current) purgeOwner(qc, "expired");
    wasUnlocked.current = unlocked;
    seenEpoch.current = lockStore(qc).state.epoch; // after the purge above, which moved it

  }, [unlocked, qc]);

  // Re-read the status once the known expiry passes: any owner request may
  // have slid it, or the session is over. One timer, here, not one per user
  // of the hook; clamped, because setTimeout fires at once past 2^31-1 ms.
  const expiresAt = session?.unlocked ? session.expires_at : null;
  useEffect(() => {
    if (!expiresAt) return undefined;
    const ms = parseApiDate(expiresAt).getTime() - Date.now();
    if (Number.isNaN(ms)) return undefined;
    const id = window.setTimeout(() => {
      void qc.fetchQuery({ queryKey: OWNER_STATUS_KEY, queryFn: () => readStatus(qc) }).then(
        (s) => !s.unlocked && lockLocally(qc, "expired"),
        () => lockLocally(qc, "expired"),
      );
    }, Math.min(MAX_TIMER_MS, Math.max(0, ms) + 500));
    return () => window.clearTimeout(id);
  }, [expiresAt, qc]);

  useEffect(() => {
    // Deferred: the purge removes the very query whose update is being reported.
    const onError = (error: unknown, why: OwnerPurgeReason) => {
      if (isOwnerSessionRequired(error)) queueMicrotask(() => lockLocally(qc, why));
    };
    const offQ = qc.getQueryCache().subscribe((e) => {
      if (e.type === "updated" && e.action.type === "error") onError(e.action.error, "expired");
    });
    const offM = qc.getMutationCache().subscribe((e) => {
      if (e.type === "updated" && e.action.type === "error") onError(e.action.error, "write-refused");
    });
    return () => {
      offQ();
      offM();
    };
  }, [qc]);
}
