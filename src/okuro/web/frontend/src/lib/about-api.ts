import { api } from "@/lib/api";

/**
 * Project authorship, client side.
 *
 * Mirrors `GET /api/about` (src/okuro/web/app.py::api_about), which reads
 * the installed distribution's metadata. The name and address live in
 * pyproject's `[project] authors` and nowhere else — this module must never
 * hard-code either, because the release owner gate permits them in LICENSE,
 * NOTICE and pyproject.toml only, and a literal here would be a finding.
 *
 * WHY THE API AND NOT A BUILD-TIME CONSTANT. Same reason as `features-api`:
 * the bundle is built once and installed everywhere. Baking a value in means
 * the source of truth is whatever the build machine happened to read, which
 * is exactly the drift the single-home rule exists to prevent.
 */

/**
 * One piece of upstream software okuro installs and runs beside itself.
 *
 * Mirrors `okuro.system.third_party.ThirdPartyComponent`. The list is NOT
 * written on the page: okuro bundles SearXNG (AGPL) and ComfyUI (GPL) and
 * will bundle more, and a hand-written block already fell behind once —
 * SearXNG was listed, ComfyUI was not. The Python declaration is the single
 * home and a test refuses a component that is missing from it.
 */
export interface ThirdPartyComponent {
  id: string;
  name: string;
  purpose: string;
  /** SPDX-ish identifier, as upstream states it. */
  license: string;
  license_url: string;
  source_url: string;
  /** How okuro keeps its distance — the sentence the page prints. */
  relationship: string;
  unmodified: boolean;
  on_demand: boolean;
  /** Unit name when okuro supervises it as a service, else null. */
  service: string | null;
}

export interface AboutResponse {
  /** Display name, or null when the distribution declares no author. */
  author: string | null;
  /** Address, or null. Either half may be absent independently. */
  author_email: string | null;
  /** Declared third-party components. Empty only if the fetch failed. */
  third_party: ThirdPartyComponent[];
}

/** Credit-less shape. A failed fetch drops the line; it never blocks the page. */
export const ABOUT_UNKNOWN: AboutResponse = {
  author: null,
  author_email: null,
  third_party: [],
};

export function fetchAbout(): Promise<AboutResponse> {
  return api<AboutResponse>("/api/about");
}
