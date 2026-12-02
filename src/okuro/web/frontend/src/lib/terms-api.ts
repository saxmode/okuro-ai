import { api } from "@/lib/api";
import { UNKNOWN_TIME, parseApiDate } from "@/lib/format";

/**
 * The terms of use, client side.
 *
 * Mirrors `GET /api/terms` (src/okuro/web/app.py::api_terms →
 * okuro.legal.terms.status). The text and its version live in
 * `src/okuro/legal/terms.txt` and nowhere else; this module never holds a
 * copy of either. Acceptance is recorded by the installers and the first
 * start, never from the page, so the page only reads.
 */

/** One line of `~/.okuro/legal/terms-acceptance.jsonl` — the newest one. */
export interface TermsAcceptance {
  version: string;
  effective: string;
  /** SHA-256 of the exact text that was on screen. */
  sha256: string;
  /** UTC, `YYYY-MM-DDTHH:MM:SSZ`. */
  accepted_at: string;
  /** OS user account. */
  by: string;
  /** install.sh · update.sh · first-run · okuro init · okuro terms accept */
  via: string;
  /** interactive · flag · env */
  method: string;
}

export interface TermsResponse {
  version: string;
  effective: string;
  text: string;
  accepted: TermsAcceptance | null;
  /** True when the newest acceptance is of the version shipped now. */
  current: boolean;
}

export function fetchTerms(): Promise<TermsResponse> {
  return api<TermsResponse>("/api/terms");
}

/** A response is usable only when it carries a version and a text. */
export function isTerms(data: unknown): data is TermsResponse {
  const d = data as Partial<TermsResponse> | null | undefined;
  return typeof d?.version === "string" && typeof d?.text === "string";
}

/**
 * `2026-10-12T21:40:05Z` → `2026-10-12 21:40 UTC`.
 *
 * UTC as recorded, not converted: it is a record of consent, and a date that
 * shifts with the viewer's time zone would show a different day than the
 * file on disk says.
 */
export function formatAcceptedAt(iso: string): string {
  if (Number.isNaN(parseApiDate(iso).getTime())) return UNKNOWN_TIME;
  const m = iso.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]} UTC` : UNKNOWN_TIME;
}

/** In-app address of the full text (About · TERMS). */
export const TERMS_ROUTE = "/system/about?view=terms";
