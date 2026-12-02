// SPDX-License-Identifier: Apache-2.0
/**
 * Read a web-search or web-fetch result out of a tool result.
 *
 * WHY THIS EXISTS. ``web_search`` answers with a normalised envelope —
 * ``{ok, query, provider, count, results:[{title,url,snippet,source}],
 * attempts:[…], notice}`` — and a card that prints that as pretty JSON has
 * shown the user a wall of quoted strings where eight links belong. The same
 * envelope is what every provider's session gets, because the tool is okuro's
 * and the chain (Brave → Tavily → Exa → bundled SearXNG) lives behind it, so
 * one reader covers cloud CLI sessions and the local adapter alike.
 *
 * ``web_fetch`` answers with ``{ok, url, final_url, title, chars, truncated,
 * text}`` where ``text`` is fenced untrusted page content. The card shows the
 * page's identity and lets the body stay collapsed — printing a 12,000
 * character fence into the column is not reading, it is flooding.
 *
 * UNTRUSTED, AND THE UI SAYS SO. Everything here came off the public web. The
 * renderer never interprets it: links open in a new tab with
 * ``rel="noreferrer"``, and the snippet is text, never markup.
 *
 * Pure and synchronous, like ``tool-result-media``: given a result value,
 * return what is in it. The markup is the caller's.
 */

export interface SearchHit {
  title: string;
  url: string;
  snippet: string;
  /** The backend that produced the hit — a provider name, or `searxng:<engines>`. */
  source: string;
  published?: string;
}

export interface SearchAnswer {
  query: string;
  /** Which provider in the chain answered. Null when none could. */
  provider: string | null;
  hits: SearchHit[];
  /** Set when the chain produced nothing — the tool's own explanation. */
  message?: string;
  /** What each provider in the chain did, for the "why so few" question. */
  attempts: { provider: string; status: string; detail?: string }[];
}

export interface FetchedPage {
  url: string;
  final_url?: string;
  title: string;
  chars?: number;
  truncated?: boolean;
  status?: number;
}

function parseMaybeJson(value: unknown): unknown {
  if (typeof value !== "string") return value;
  const trimmed = value.trim();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return value;
  try {
    return JSON.parse(trimmed);
  } catch {
    // A truncated envelope is not an envelope. The caller falls back to the
    // raw body, which is the honest rendering of half a JSON object.
    return value;
  }
}

function asObject(result: unknown): Record<string, unknown> | null {
  const value = parseMaybeJson(result);
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

const HTTP_URL = /^https?:\/\//i;

/** The search answer in a tool result, or null when it is not one. */
export function extractSearchAnswer(result: unknown): SearchAnswer | null {
  const obj = asObject(result);
  if (!obj) return null;
  // The discriminator is the SHAPE, not the tool name: a card may be rendering
  // a result that reached it through okuro_tool_call or a proxied server, and
  // the envelope is the same either way.
  if (!Array.isArray(obj.results) || typeof obj.query !== "string") return null;

  const hits: SearchHit[] = [];
  for (const raw of obj.results) {
    if (!raw || typeof raw !== "object") continue;
    const hit = raw as Record<string, unknown>;
    const url = str(hit.url);
    if (!HTTP_URL.test(url)) continue;
    hits.push({
      title: str(hit.title) || url,
      url,
      snippet: str(hit.snippet),
      source: str(hit.source),
      ...(str(hit.published) ? { published: str(hit.published) } : {}),
    });
  }

  const attempts: SearchAnswer["attempts"] = [];
  if (Array.isArray(obj.attempts)) {
    for (const raw of obj.attempts) {
      if (!raw || typeof raw !== "object") continue;
      const a = raw as Record<string, unknown>;
      if (!str(a.provider)) continue;
      attempts.push({
        provider: str(a.provider),
        status: str(a.status),
        ...(str(a.detail) ? { detail: str(a.detail) } : {}),
      });
    }
  }

  return {
    query: obj.query,
    provider: typeof obj.provider === "string" ? obj.provider : null,
    hits,
    ...(str(obj.message) ? { message: str(obj.message) } : {}),
    attempts,
  };
}

/** The fetched page in a tool result, or null when it is not one. */
export function extractFetchedPage(result: unknown): FetchedPage | null {
  const obj = asObject(result);
  if (!obj) return null;
  const url = str(obj.url);
  if (!HTTP_URL.test(url)) return null;
  // web_fetch is the only okuro tool whose envelope carries a page body under
  // `text` alongside a `chars` count; requiring both keeps a search envelope
  // (which has neither) out of this branch.
  if (typeof obj.chars !== "number" || typeof obj.text !== "string") return null;
  return {
    url,
    ...(str(obj.final_url) ? { final_url: str(obj.final_url) } : {}),
    title: str(obj.title) || url,
    chars: obj.chars,
    truncated: obj.truncated === true,
    ...(typeof obj.status === "number" ? { status: obj.status } : {}),
  };
}

/** Hostname for the source line under a hit. Falls back to the raw URL. */
export function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}
