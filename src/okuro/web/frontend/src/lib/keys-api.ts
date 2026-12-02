/**
 * Keys API client — the SEMANTIC key catalog over the keyring.
 *
 * `/api/keyring` (keyring-api.ts) is the technical view: any name, any value.
 * `/api/keys` lists only the keys okuro knows (backend: okuro/keys/catalog.yaml)
 * with what each unlocks, where to get it and whether it matters on this
 * edition. Categories and entries are DATA from the backend — this file
 * declares no list of providers, so a new catalog entry needs no frontend
 * change.
 *
 * Writes and tests need the keyring session from keyring-api's unlock (same
 * `X-Keyring-Session` header). No response ever carries a key value.
 */

import { api } from "./api";
import { getKeyringSession } from "./keyring-api";

export type KeyState = "set" | "missing" | "invalid" | "not_relevant";

export type KeyTestStatus = "valid" | "invalid" | "error" | "unsupported" | "missing";

export type KeyTest = {
  status: KeyTestStatus;
  detail: string;
  tested_at: number; // epoch seconds
  http_status: number | null;
  source: string | null; // keyring NAME that was tested
};

export type KeyRow = {
  id: string;
  category: string;
  label: string;
  unlocks: string;
  canonical: string;
  aliases: string[];
  necessity: "required" | "optional";
  order: number;
  get_url: string | null;
  get_hint: string | null;
  docs_url: string | null;
  cost: string | null;
  relevance: { editions: string[] | null; cli: string | null };
  probe: { method: string; url: string; billable: string | null } | null;
  managed_by: { label: string; route: string } | null;
  set: boolean;
  source: string | null;
  source_kind: "canonical" | "alias" | null;
  duplicates: string[];
  relevant: boolean;
  test: KeyTest | null;
  state: KeyState;
};

export type KeyCategory = {
  id: string;
  label: string;
  description: string;
  fallback: string | null;
  active: string | null; // entry id okuro uses first in this category
};

export type KeysResponse = {
  edition: string;
  local_inference: boolean;
  categories: KeyCategory[];
  keys: KeyRow[];
  keyring: { initialized: boolean; unlocked: boolean };
};

function sessionHeaders(): Record<string, string> {
  const tok = getKeyringSession();
  return tok ? { "X-Keyring-Session": tok } : {};
}

const path = (id: string) => `/api/keys/${encodeURIComponent(id)}`;

export const keysApi = {
  list: () => api<KeysResponse>("/api/keys", { headers: sessionHeaders() }),

  save: (id: string, value: string) =>
    api<{ status: string; id: string; name: string; key: KeyRow | null }>(path(id), {
      method: "PUT",
      headers: sessionHeaders(),
      body: JSON.stringify({ value }),
    }),

  remove: (id: string) =>
    api<{ status: string; id: string; removed: string[]; key: KeyRow | null }>(path(id), {
      method: "DELETE",
      headers: sessionHeaders(),
    }),

  test: (id: string) =>
    api<{ id: string; result: KeyTest; key: KeyRow | null }>(`${path(id)}/test`, {
      method: "POST",
      headers: sessionHeaders(),
    }),
};
