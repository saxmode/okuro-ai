/**
 * People API client — /api/people/* (the person record PEOPLE-NG creates,
 * updates and erases; the handover and task pickers list it) and the public
 * questionnaire page's /api/q/*.
 *
 * The v1 PEOPLE page's own calls (graph, layout, presets, sources, sliders,
 * offline survey, translate) left with that page (deleted 2026-11-08,
 * owner-approved). Shape mirrors the on-disk schema: communication /
 * cognitive / contact / tags are already parsed into JSON by the server.
 */

import { api } from "./api";

export type PersonSummary = {
  id: string;
  display_name: string;
  organization?: string | null;
  role?: string | null;
  relation_to_user?: string | null;
  relation_type?: string | null;
  tags?: string[];
  active?: number;
  updated_at?: string;
  similarity?: number;
};

export type PersonCommunication = {
  style?: string;
  language?: string;
  formality?: string;
  response_length?: string;
  decision_style?: string;
  format_preferences?: string[];
  avoid?: string[];
  [key: string]: unknown;
};

export type SliderProvenance = {
  value?: number;
  confidence?: number;
  source?: string;
  updated_at?: string;
};

export type TopicInterest = { topic: string; weight?: number; detail?: string };
export type KnowledgeArea = {
  area: string;
  depth?: number;
  jargon?: number;
  recency?: string;
  detail?: string;
};

export type PersonCognitive = {
  accessibility?: string[];
  learning_style?: string;
  attention_span?: string;
  expertise_level?: Record<string, string>;
  pet_peeves?: string[];
  sliders?: Record<string, number>;
  // Per-axis provenance written by PUT /sliders (1.0 = user-set). Absent for
  // role-seeded previews and legacy pre-provenance rows.
  slider_provenance?: Record<string, SliderProvenance>;
  // CV / survey-derived knowledge map (see okuro.peer.cognitive_profile).
  profession?: string;
  function?: string;
  seniority?: string;
  topic_interests?: TopicInterest[];
  knowledge_areas?: KnowledgeArea[];
  [key: string]: unknown;
};

export type PersonContact = {
  email?: string;
  phone?: string;
  [key: string]: unknown;
};

export type PersonRecord = PersonSummary & {
  notes?: string | null;
  communication?: PersonCommunication;
  cognitive?: PersonCognitive;
  contact?: PersonContact;
  created_at?: string;
};

export type PersonUpsert = Partial<
  Omit<PersonRecord, "id" | "created_at" | "updated_at" | "similarity">
>;

export const peopleApi = {
  list: (includeInactive = false) =>
    api<{ people: PersonSummary[] }>(
      `/api/people${includeInactive ? "?include_inactive=true" : ""}`,
    ),

  create: (payload: PersonUpsert & { display_name: string }) =>
    api<PersonRecord>("/api/people", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  update: (id: string, payload: PersonUpsert) =>
    api<PersonRecord>(`/api/people/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  /** Soft (204, nothing back) or, `hard`, the erase with its receipt. */
  delete: (id: string, hard = false) =>
    api<EraseReceipt | undefined>(`/api/people/${encodeURIComponent(id)}${hard ? "?hard=true" : ""}`, {
      method: "DELETE",
    }),
};

/**
 * What a hard delete answers (orchestrator/api/people.py delete_person): no
 * name — only whether the erased name could be blocked from being proposed
 * again by the new-names finder (false when the keyring could not be read;
 * okuro then files one nameless todo, review fe879606 m5).
 */
export interface EraseReceipt {
  erased: true;
  name_block_skipped: boolean;
}

// Public (bearerless) questionnaire API — used by the /q/:token form.
// Recipients loading this page aren't authenticated users; we must not
// try to fetch /api/auth/token (which is loopback-only). Use raw fetch.
async function publicFetch<T>(path: string, opts?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(opts?.headers || {}) },
  });
  if (!res.ok) {
    let detail: unknown;
    try {
      detail = await res.json();
    } catch {
      detail = res.statusText;
    }
    const msg =
      typeof detail === "object" && detail !== null && "detail" in detail
        ? String((detail as Record<string, unknown>).detail)
        : res.statusText;
    throw new Error(msg);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

// Structured survey v2 (deterministic, no-LLM) — shared shape with the scorer.
export type SurveySlider = {
  id: string;
  statement: string;
  low: string;
  high: string;
  scale: [number, number];
  // The tappable options, translated. Present from the i18n change onward.
  cards: SurveyCard[];
};

export type SurveyForm = {
  identity: {
    function_options: string[];
    /** Stable keys the scorer reads — NOT display text. */
    seniority_options: string[];
    seniority_labels?: Record<string, string>;
  };
  knowledge: {
    /** Stable topic keys — a pick stores the key, never the label. */
    starter_domains: string[];
    starter_domain_labels?: Record<string, string>;
    depth_scale: [number, number];
    depth_anchors: string[];
    depth_helpers: string[];
    detail_prompt: string;
    // Keys stay English (the scorer reads them); labels are translated.
    recency_options: string[];
    recency_labels: Record<string, string>;
    confidence_scale: [number, number];
  };
  cognitive: SurveySlider[];
  angle: SurveySlider[];
  // Step order, display name, tier and measured axes — the single definition
  // both recipient transports render from (peer/survey.py::_STEPS). Optional
  // so a client talking to a pre-P3.1 server still renders.
  steps?: SurveyStep[];
  modules?: SurveyModule[];
  // Resolved language — also drives the document's <html lang> attribute.
  // Review status is NOT here: it governs delivery, which peer/survey_guard
  // enforces before a survey is ever handed out.
  lang?: string;
  // Buttons, placeholders and other chrome, from the same catalogue.
  ui?: Record<string, string>;
  // The privacy notice shown before the first question. "{sender}" in any
  // string is replaced with the survey's sender.
  notice?: SurveyNotice;
};

export type SurveyNotice = { version: string } & Record<string, string>;

// What the respondent agreed to, and when. The server refuses answers
// without it.
export type SurveyConsent = {
  agreed: true;
  notice_version: string;
  given_at: string;
  lang: string;
  sender: string;
};

export type SurveyStep = {
  id: string;
  name: string;
  tier: "core" | "module";
  module?: string;
  axes: string[];
  // Recipient-facing copy for this step, from the language catalogue.
  heading?: string;
  hint?: string;
  [k: string]: unknown;
};

export type SurveyModule = { key: string; name: string; blurb: string };

// `value` is the datum the scorer reads and is identical in every language;
// label and helper are the translated part.
export type SurveyCard = { value: number; label: string; helper: string };

export type StructuredSurveyResponse = {
  identity?: {
    display_name?: string;
    profession?: string;
    function?: string;
    seniority?: string;
  };
  knowledge: {
    areas: Array<{ area: string; depth: number; detail?: string; recency?: string }>;
    weaknesses: Array<{ area: string; mode: "explain" | "skip" }>;
    confidence?: number;
  };
  cognitive: Record<string, number>;
  angle: Record<string, number>;
};

export const questionnaireApi = {
  get: (token: string) =>
    publicFetch<{
      person_display_name: string;
      /** Who the privacy notice names as asking. */
      sender: string;
      questions: Array<{ id: string; prompt: string }>;
      survey_form?: SurveyForm;
      structured?: boolean;
      status: string;
      already_answered: boolean;
      expires_at: string | null;
    }>(`/api/q/${encodeURIComponent(token)}`),

  submit: (token: string, responses: Record<string, string>, consent: SurveyConsent) =>
    publicFetch<{ ok: boolean; fields_updated: string[]; evidence?: string }>(
      `/api/q/${encodeURIComponent(token)}`,
      { method: "POST", body: JSON.stringify({ responses, consent }) },
    ),

  submitSurvey: (token: string, survey: StructuredSurveyResponse, consent: SurveyConsent) =>
    publicFetch<{
      ok: boolean;
      fields_updated: string[];
      measured_axes: string[];
      over_claim_flags: number;
    }>(`/api/q/${encodeURIComponent(token)}`, {
      method: "POST",
      body: JSON.stringify({ survey, consent }),
    }),
};
