/**
 * PEOPLE-NG — every query the sections share, one key root (`PEOPLE_NG_KEY`)
 * so a single invalidation after a write refreshes the map, the 360s and the
 * channel lists together. CRM reads (companies, projects, a person's hats) keep
 * the old leaf's `["crm", …]` keys so both leaves share one cache.
 */

import { useMemo } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { crmApi } from "@/lib/crm-api";
import {
  PEOPLE_NG_KEY,
  peopleNgApi,
  type AgentChannel,
  type AgentMap,
  type AgentOwnerHat,
  type AgentResolve,
  type Channel,
  type ChannelFilter,
  type HatRef,
  type OwnerHat,
  type Resolution,
} from "@/lib/people-ng-api";
import { ownerApi, type OwnerMap, type PeopleLayout } from "@/lib/people-ng-owner-api";
import { OWNER_READ, ownerKey, useOwnerLevel, useOwnerSession } from "./owner/session";

/**
 * A read that has an agent and an owner projection asks for the owner's only
 * while unlocked, under OWNER_KEY, so a lock purges it; every owner read
 * spreads OWNER_READ (a refused session is not retried). A previous result is
 * kept as a placeholder only within the SAME level: after a lock the agent
 * read starts empty instead of repainting owner data.
 */
function leveled(level: "owner" | "agent", ...parts: unknown[]) {
  return level === "owner" ? ownerKey(...parts) : ([PEOPLE_NG_KEY, ...parts] as const);
}
function sameLevel<T>(key: readonly unknown[]) {
  return (prev: T | undefined, prevQuery: { queryKey: readonly unknown[] } | undefined) =>
    prevQuery && prevQuery.queryKey[1] === key[1] ? prev : undefined;
}

/** The map at either level; narrow on `level` before reading a hat's notes. */
export type LeveledMap = OwnerMap | AgentMap;

export function useRoleMap(actAs: string | null = null) {
  const level = useOwnerLevel();
  const key = leveled(level, "map", actAs);
  return useQuery({
    ...OWNER_READ,
    queryKey: key,
    queryFn: (): Promise<LeveledMap> => (level === "owner" ? ownerApi.map(actAs) : peopleNgApi.map(actAs)),
    placeholderData: sameLevel<LeveledMap>(key),
  });
}

/** MAP › People's arrangement: the query key, under OWNER_KEY so a lock purges it. */
export const LAYOUT_KEY = ownerKey("layout");

/**
 * MAP › People's saved arrangement (owner level; fetched only while unlocked).
 * Read ONCE and then owned by the page (R4 §5: the server is the only store,
 * the cache is the local copy): `staleTime: "static"` keeps every PEOPLE-NG
 * invalidation, a window focus or a reconnect from refetching it over an edit
 * that is still on its way to the server. A lock purges it; the next unlock
 * reads it afresh.
 */
export function usePeopleLayout(enabled = true, onRead?: (layout: PeopleLayout) => void) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: LAYOUT_KEY,
    // `onRead` sees exactly what the server sent, at the read — never a cache
    // value the page wrote itself (the saver's "what the server holds").
    queryFn: () =>
      ownerApi.layout().then((layout) => {
        onRead?.(layout);
        return layout;
      }),
    enabled: enabled && unlocked,
    staleTime: "static",
  });
}

/** The person at the agent level: name, active hats, relation word, scope, relations, channels. */
export function useAgent360(personId: string | null) {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "agent360", personId],
    queryFn: () => peopleNgApi.agent360(personId!),
    enabled: !!personId,
  });
}

/** The person at the owner level — fetched only while unlocked (key under OWNER_KEY). */
export function useOwner360(personId: string | null) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("360", personId),
    queryFn: () => ownerApi.person360(personId!),
    enabled: !!personId && unlocked,
  });
}

/**
 * The owner Directory: rows with last touch and profile counts; `q` is searched
 * server-side. The previous search's rows stay up while the next one loads —
 * only while unlocked: a lock must never hand the purged rows back (review m1).
 */
export function useOwnerDirectory(q: string) {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("persons", q),
    queryFn: () => ownerApi.persons(q || undefined),
    enabled: unlocked,
    placeholderData: unlocked ? keepPreviousData : undefined,
  });
}

/**
 * The owner-only COUNTS of the retired People page's ledger rows (W2b, owner
 * decision ed15516e (2)): no names, ids or values. Fetched only while unlocked.
 */
export function useLegacySourceCounts() {
  const { unlocked } = useOwnerSession();
  return useQuery({
    ...OWNER_READ,
    queryKey: ownerKey("legacy-source-counts"),
    queryFn: () => ownerApi.legacySourceCounts(),
    enabled: unlocked,
    staleTime: 60_000,
  });
}

/*
 * The leveled reads answer a union discriminated by `level` (review m7): an
 * owner-only field (a hat's notes, a channel's purpose, the modality reasons)
 * type-checks only after narrowing to "owner".
 */
export type LeveledHats = { level: "owner"; hats: OwnerHat[] } | { level: "agent"; hats: AgentOwnerHat[] };
export type LeveledChannels = { level: "owner"; channels: Channel[] } | { level: "agent"; channels: AgentChannel[] };
export type LeveledResolution = ({ level: "owner" } & Resolution) | ({ level: "agent" } & AgentResolve);

/** The owner's hats; their notes only at the owner level. */
export function useOwnerHats() {
  const level = useOwnerLevel();
  return useQuery({
    ...OWNER_READ,
    queryKey: leveled(level, "owner-hats"),
    queryFn: (): Promise<LeveledHats> =>
      level === "owner"
        ? ownerApi.ownerHats().then((r) => ({ level: "owner", hats: r.hats }))
        : peopleNgApi.listOwnerHats().then((r) => ({ level: "agent", hats: r.hats })),
  });
}

/** Channels; the free-text purpose only at the owner level. */
export function useChannels(filter: ChannelFilter = {}) {
  const level = useOwnerLevel();
  return useQuery({
    ...OWNER_READ,
    queryKey: leveled(level, "channels", filter),
    queryFn: (): Promise<LeveledChannels> =>
      level === "owner"
        ? ownerApi.channels(filter).then((r) => ({ level: "owner", channels: r.channels }))
        : peopleNgApi.listChannels(filter).then((r) => ({ level: "agent", channels: r.channels })),
  });
}

export function useResolution(channelId: string | null) {
  const level = useOwnerLevel();
  return useQuery({
    ...OWNER_READ,
    queryKey: leveled(level, "resolve", channelId),
    queryFn: (): Promise<LeveledResolution> =>
      level === "owner"
        ? ownerApi.resolve(channelId!).then((r) => ({ ...r, level: "owner" as const }))
        : peopleNgApi.resolveChannel(channelId!).then((r) => ({ ...r, level: "agent" as const })),
    enabled: !!channelId,
  });
}

export function useRelationTypes() {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "relation-types"],
    queryFn: () => peopleNgApi.relationTypes(),
    staleTime: 5 * 60_000,
  });
}

/**
 * The role classes a HAT can be given — the server's one catalog
 * (GET /api/crm/role-classes, no person data). Every hat picker reads it:
 * Edit › Add hat, Profile › Change (review M1) and the owner's own hats in
 * HATS (todo dfdb0eb5).
 */
export function useRoleClassCatalog() {
  return useQuery({
    queryKey: [PEOPLE_NG_KEY, "role-classes"],
    queryFn: () => crmApi.listRoleClasses(),
    staleTime: 5 * 60_000,
  });
}

export function useCompanies() {
  const q = useQuery({ queryKey: ["crm", "companies"], queryFn: () => crmApi.listCompanies() });
  return useMemo(
    () => (q.data?.companies ?? []).map((c) => ({ value: c.id, label: c.name })),
    [q.data],
  );
}

export function useProjects() {
  const q = useQuery({ queryKey: ["crm", "projects"], queryFn: () => crmApi.listProjects() });
  return useMemo(
    () => (q.data?.projects ?? []).map((p) => ({ value: p.id, label: p.name || p.id })),
    [q.data],
  );
}

/**
 * Another person's hats, for the "their hat" side of a relation. Read through
 * the CRM router (affiliations are the existing table, PLAN v2 §1) and shaped
 * as the contract's HatRef.
 */
export function usePersonHats(personId: string | null) {
  const q = useQuery({
    queryKey: ["crm", "affiliations", personId],
    queryFn: () => crmApi.listAffiliations(personId!),
    enabled: !!personId,
  });
  const hats: HatRef[] = useMemo(
    () =>
      (q.data?.affiliations ?? []).map((a) => ({
        id: a.id,
        company_id: a.company_id,
        company_name: a.company_name,
        role: a.role ?? null,
        role_class: a.role_class ?? null,
        status: a.status,
        is_primary: !!a.is_primary,
      })),
    [q.data],
  );
  return { ...q, hats };
}
