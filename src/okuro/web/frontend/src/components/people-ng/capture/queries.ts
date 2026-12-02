/**
 * CAPTURE — the queries the three surfaces share.
 *
 * EVERY KEY STARTS `[PEOPLE_NG_KEY, "owner", …]` (frozen shapes §6): locking the
 * owner view, or any 403 `owner_session_required`, purges that root, so owner
 * text never outlives the session in the cache. Every query is `enabled` only
 * while the owner view is unlocked (a locked page sends no owner request) and
 * spreads B3's OWNER_READ first: a refused session is never retried (m2).
 *
 * EVERY MUTATION goes through `useCaptureMutation`, built on B3's one owner
 * write helper `useOwnerMutation` (review D1: a write in flight at a lock
 * settles without its callbacks). Its key sits under OWNER_WRITE (so a lock's
 * purge removes it with the rest, review M4), it is
 * garbage-collected at once (gcTime 0), and it resets right after it settles,
 * so no answer, note text or saved row stays in the MutationCache.
 */

import { useRef } from "react";
import { useInfiniteQuery, useQuery, type QueryClient, type UseMutationOptions } from "@tanstack/react-query";
import { captureApi } from "@/lib/people-ng-capture-api";
import { OWNER_READ, OWNER_WRITE, ownerKey, useOwnerMutation, useOwnerSession } from "../owner/session";

export const captureKeys = {
  root: ownerKey("capture"),
  /** Under B3's OWNER_WRITE (owner/session), so a lock's purge removes the write. */
  mutation: (name: string) => [...OWNER_WRITE, "capture", name] as const,
  activity: (personId: string) => ownerKey("capture", "activity", personId),
  surveyOpen: (personId: string) => ownerKey("capture", "survey-open", personId),
  proposals: (personId: string) => ownerKey("capture", "proposals", personId),
  survey: (sid: string) => ownerKey("capture", "survey", sid),
  surveyNext: (sid: string) => ownerKey("capture", "survey-next", sid),
  names: ownerKey("capture", "names"),
  nameProjects: ownerKey("capture", "name-projects"),
};

/** The new names okuro saw in its memory (owner level; the dialog's list). */
export function useNameCandidates(enabled = true) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: captureKeys.names,
    queryFn: () => captureApi.names(),
    enabled: enabled && unlocked,
  });
}

/** The projects okuro may read for names, and the one-time list's suggestions. */
export function useNameProjects(enabled = true) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: captureKeys.nameProjects,
    queryFn: () => captureApi.nameProjects(),
    enabled: enabled && unlocked,
  });
}

export const ACTIVITY_PAGE = 50;

/** The owner's log, newest first, one page of 50 at a time (`next_before` pages back). */
export function useActivity(personId: string) {
  const { unlocked } = useOwnerSession();
  return useInfiniteQuery({
    ...OWNER_READ,
    queryKey: captureKeys.activity(personId),
    queryFn: ({ pageParam }) => captureApi.activityList(personId, { before: pageParam, limit: ACTIVITY_PAGE }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_before ?? undefined,
    enabled: unlocked && !!personId,
  });
}

export function useOpenSurveys(personId: string, enabled = true) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: captureKeys.surveyOpen(personId),
    queryFn: () => captureApi.surveyOpen(personId),
    enabled: enabled && unlocked && !!personId,
  });
}

export function useProposals(personId: string) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: captureKeys.proposals(personId),
    queryFn: () => captureApi.proposals(personId),
    enabled: unlocked && !!personId,
  });
}

/**
 * A capture mutation: owner-rooted key, gcTime 0, reset once settled. The
 * caller's onSuccess/onError/onSettled run first; then the payload is dropped.
 * A write the lock fenced runs none of them (the purge already removed it).
 */
export function useCaptureMutation<TData = unknown, TVariables = void>(
  name: string,
  options: Omit<UseMutationOptions<TData, Error, TVariables>, "mutationKey" | "gcTime">,
) {
  const reset = useRef<() => void>(() => undefined);
  const mutation = useOwnerMutation<TData, Error, TVariables>({
    mutationKey: captureKeys.mutation(name),
    ...options,
    gcTime: 0,
    onSettled: (...args) => {
      void options.onSettled?.(...args);
      queueMicrotask(() => reset.current());
    },
  });
  reset.current = mutation.reset;
  return mutation;
}

/**
 * A one-off owner read inside a handler (the survey's next item, the resume
 * read), fetched THROUGH the QueryCache under the owner root: a 403 there is
 * seen by the page's session watch (lock + purge), like any owner query
 * (review m3). OWNER_READ's retry rule; never served from cache.
 */
export function fetchOwnerOnce<T>(qc: QueryClient, queryKey: readonly unknown[], queryFn: () => Promise<T>): Promise<T> {
  return qc.fetchQuery({ ...OWNER_READ, queryKey, queryFn, staleTime: 0 });
}
