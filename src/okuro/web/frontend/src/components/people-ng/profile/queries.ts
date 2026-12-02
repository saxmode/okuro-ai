/**
 * PROFILE v2 queries. Keys start with `PEOPLE_NG_KEY`, so the leaf's one
 * invalidation (`useInvalidateNg`) refreshes them with everything else.
 *
 * A write answers with the whole Profile (§4.3), so the lens's cache entry is
 * replaced from the response instead of refetched; the 360 is invalidated
 * because its completeness counts the profile.
 */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { PEOPLE_NG_KEY } from "@/lib/people-ng-api";
import { profileV2Api, type Profile, type ProfileWrite } from "@/lib/profile-v2-api";
import { OWNER_READ, ownerKey, useOwnerMutation } from "../owner/session";

/** Owner level: under OWNER_KEY, so a lock purges every person's values. */
export const profileKey = (personId: string, lens: string) => ownerKey("profile", personId, lens);

export function useProfileMeta() {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "profile-meta"],
    queryFn: () => profileV2Api.meta(),
    staleTime: 5 * 60_000,
  });
}

/** The L1 allowlist. Optional: without it the meta's slider-level `active` stands in. */
export function useAllowlist() {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "profile-allowlist"],
    queryFn: () => profileV2Api.allowlist(),
    staleTime: 60_000,
    retry: false,
  });
}

export function useProfile(personId: string, lens: string) {
  return useQuery({
    ...OWNER_READ,
    queryKey: profileKey(personId, lens),
    // No placeholder from the previous lens: its values would read as this one's.
    queryFn: () => profileV2Api.get(personId, lens),
  });
}

export function useProfileWrite(personId: string, lens: string) {
  const queryClient = useQueryClient();
  return useOwnerMutation({
    mutationFn: (body: Omit<ProfileWrite, "lens">) => profileV2Api.put(personId, { ...body, lens }),
    onSuccess: (profile: Profile) => {
      // The PUT answers a Profile; the owner read's extras (topic_candidates,
      // render_refusal — v1 data a v2 write cannot change) stay from the read.
      queryClient.setQueryData(profileKey(personId, lens), (old: object | undefined) => ({ ...old, ...profile }));
      void queryClient.invalidateQueries({ queryKey: ownerKey("360", personId) });
    },
  });
}

/**
 * The self-form's languages and limits (GET /selfform/languages). No fallback
 * list: a server without the route has no self-form to offer (review m6).
 */
export function useSelfformInfo() {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "selfform-languages"],
    queryFn: () => profileV2Api.selfformLanguages(),
    staleTime: 5 * 60_000,
    retry: false,
  });
}

/**
 * The download dialog's defaults (GET /selfform/sender, owner level): the
 * sender line and contact from the owner's own data (owner decision
 * 2026-11-29). Under OWNER_KEY: a lock purges his email with the rest.
 */
export function useSelfformSender(personId: string | null) {
  return useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("selfform-sender", personId),
    queryFn: () => profileV2Api.selfformSender(personId),
    staleTime: 10_000, // as the You card's profile read: an edit in Settings shows soon
  });
}

/** The notice registry (GET /notices): which instruments are paused, and why (review m9). */
export function useNotices() {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "notices"],
    queryFn: () => profileV2Api.notices(),
    staleTime: 5 * 60_000,
    retry: false,
  });
}
