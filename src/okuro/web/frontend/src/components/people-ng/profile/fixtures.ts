/**
 * TYPED FIXTURES for the v2 configurator and COMPOSE, built to contract
 * cc075887 §4 — imported by tests only, so they never reach the bundle.
 * Slider text at 1 / 5 is the spec's (draft r3 §2); 2 / 4 are stand-ins.
 * Synthetic people only (CONTENT guard).
 */

import type {
  Allowlist,
  ComposeResponse,
  Ledger,
  ProfileMeta,
  SliderMeta,
} from "@/lib/profile-v2-api";
import type { OwnerProfile, TopicLine } from "@/lib/people-ng-owner-api";

function slider(
  key: string,
  group: string,
  label: string,
  left: string,
  right: string,
  one: string,
  five: string,
  check: string,
): SliderMeta {
  return {
    key,
    group,
    label,
    left,
    right,
    instructions: { "1": one, "2": `Lean: ${one}`, "4": `Lean: ${five}`, "5": five },
    check,
    active: false,
    active_reason: "not measured yet",
  };
}

export const META: ProfileMeta = {
  groups: [
    {
      key: "structure",
      label: "Structure",
      sliders: [
        slider("focus", "structure", "Focus", "one topic in depth", "the map: topics and how they connect",
          "Cover the main topic fully; mention related topics in one closing line.",
          "Open with a 3–5 line map of the topics and how they connect; then one short block per topic.",
          "map block present / number of topic blocks"),
        slider("depth", "structure", "Depth", "essentials only", "every detail",
          "Bottom line and key points only (≈40% of source length); move the rest to Details.",
          "Keep all supporting detail inline.", "word ratio; Details block"),
        slider("reasoning", "structure", "Reasoning", "just the conclusion", "the full reasoning",
          "State conclusions; move the reasons to Details.", "Keep each reason inline right after its claim.",
          "reasons inline vs Details"),
        slider("start_with", "structure", "Start with", "the context", "the answer",
          "Open with 1–2 sentences of context, then the answer.", "Sentence 1 states the answer or ask.",
          "position of the ask"),
        slider("altitude", "structure", "Altitude", "concrete how", "big-picture why",
          "Steps and the concrete how first; the why at the end.", "The why and the big picture first; steps after.",
          "order of rationale vs action claims"),
        slider("shape", "structure", "Shape", "flowing text", "bullets & tables", "Prose paragraphs, no lists.",
          "Bullets, one claim each; a table for ≥2 comparable items; 2–4 headings.", "bullet ratio, headings"),
        slider("pace", "structure", "Pace", "one idea at a time", "dense & packed",
          "Sentences ≤12 words, one fact per sentence.", "Sentences of 20–30 words; combine related facts.",
          "words per sentence"),
      ],
    },
    {
      key: "style",
      label: "Style",
      sliders: [
        slider("vocabulary", "style", "Vocabulary", "plain", "expert", "Plain words; define every term in ≤8 words.",
          "Field terms and acronyms without definitions.", "term rate, readability"),
        slider("numbers", "style", "Numbers", "in words & gist", "raw figures",
          "Keep every number; add a plain gist next to each rate ('about 1 in 8').",
          "Exact figures with units; a small table when ≥3 figures.", "number retention = 100%"),
        slider("visuals", "style", "Visuals", "text only", "charts welcome",
          "No charts; numbers in sentences or a simple table.", "A chart for ≥3 data points, with a one-line takeaway.",
          "module choice"),
        slider("evidence", "style", "Evidence", "facts & analysis", "examples & stories",
          "Lead with the data and analysis in the source.",
          "Lead with examples from the source; if there are none, insert [example needed] for the sender. Never invent one.",
          "new-claim diff = 0"),
      ],
    },
    {
      key: "tone",
      label: "Tone",
      sliders: [
        slider("decisions", "tone", "Decisions", "lay out the options", "give me your recommendation",
          "Options first, neutrally; recommendation last.", "Recommendation first; alternatives after.", "position"),
        slider("certainty", "tone", "Certainty", "show nuance & caveats", "crisp",
          "Keep caveats inline, with ranges and conditions.", "One short caveat line; ranges kept in Details.",
          "ranges retained"),
        slider("framing", "tone", "Framing", "risks first", "opportunities first", "Risks first, then opportunities.",
          "Opportunities first, then risks.", "both present"),
      ],
    },
  ],
  // The registry's shape (X2a): [{value, label}] with lower-case labels.
  practical: {
    length: {
      shape: "one of options",
      options: [
        { value: "lt1", label: "< 1 min", max_words: 240 },
        { value: "1to3", label: "1–3 min", max_words: 720 },
        { value: "3to10", label: "3–10 min", max_words: 2400 },
        { value: "gt10", label: "> 10 min", max_words: null },
      ],
    },
    language: {
      options: [
        { value: "effortless", label: "effortless" },
        { value: "fine", label: "fine" },
        { value: "effort", label: "takes effort" },
      ],
      lang_pattern: "^[a-z]{2,3}(-[A-Za-z]{2,4})?$",
      max_items: 6,
    },
    formats: { options: ["page", "long_doc", "deck", "audio", "video", "chat", "call"] },
    // registry.PRACTICAL["presentation"] as served (PEOPLE-PORT W3).
    presentation: {
      options: [
        { value: "visual", label: "pictures first" },
        { value: "text", label: "words first" },
        { value: "audio", label: "listening first" },
      ],
      decision_kinds: [
        { value: "layout", label: "arrangement and layout" },
        { value: "look", label: "look (colour, image, style)" },
        { value: "wording", label: "wording people will see (taglines, headlines, labels)" },
        { value: "sound", label: "sound" },
        { value: "motion", label: "motion" },
      ],
      self_stated_only: ["audio"],
    },
  },
};

export const ALLOWLIST: Allowlist = {
  sliders: {
    shape: {
      low: { active: true, effect_ratio: 12.4, measured_at: "2026-10-29 10:00:00" },
      high: { active: true, effect_ratio: 9.1, measured_at: "2026-10-29 10:00:00" },
    },
    depth: { high: { active: true, effect_ratio: 4.2, measured_at: "2026-10-29 10:00:00" } },
  },
};

const unset = {
  value: null,
  source: null,
  confidence: null,
  updated_at: null,
  writer: null,
  suggestion: null,
  suggestion_source: null,
  origin: null,
  held_out: false,
};

/** Survey topics with nothing known: the same jargon-only line each (render_disclosure). */
export const NOTHING_KNOWN: TopicLine[] = ["Legal", "Marketing"].map((label) => ({
  label,
  says: "explain — define its terms, add one plain example; jargon 2/5 (nothing known about them here)",
  basis: "unknown",
}));

/** The owner read (frozen shapes §5.3): every value carries `origin` and `held_out`. */
export function profileFixture(over: Partial<OwnerProfile> = {}): OwnerProfile {
  return {
    person_id: "p1",
    lens: "all",
    sliders: {
      focus: { ...unset, suggestion: 4, suggestion_source: "role:executive" },
      depth: {
        value: 2,
        source: "stated",
        confidence: 0.95,
        updated_at: "2026-10-20 09:00:00",
        writer: "web:people-ng@owner",
        suggestion: 2,
        suggestion_source: "role:executive",
        origin: "owner",
        held_out: false,
      },
      shape: {
        value: 5,
        source: "v1_survey",
        confidence: 0.75,
        updated_at: "2026-08-01 12:00:00",
        writer: "survey:s1",
        suggestion: null,
        suggestion_source: null,
        origin: "self",
        held_out: false,
      },
    },
    practical: {
      length: { value: "1to3", source: "your_view", confidence: 0.6, updated_at: "2026-10-21 08:00:00", writer: null, origin: "owner", held_out: false },
      language: {
        value: [
          { lang: "de", comfort: "effortless" },
          { lang: "en", comfort: "fine" },
        ],
        source: "stated",
        confidence: 0.95,
        updated_at: "2026-10-21 08:00:00",
        writer: null,
        origin: "owner",
        held_out: false,
      },
      address_form: null,
      formats: null,
      access_needs: null,
    },
    knowledge: [{ area: "Logistics", depth: 4, jargon: 5, mode: "skip", source: "survey" }],
    // The server's shape (X2a select.effective): every set op, rank null when not sent.
    effective: {
      ops: [
        { key: "shape", value: 5, instruction: "Bullets, one claim each; a table for ≥2 comparable items; 2–4 headings.", active: true, rank: 1 },
        { key: "certainty", value: 1, instruction: "Keep caveats inline, with ranges and conditions.", active: true, rank: null },
        { key: "depth", value: 2, instruction: "Lean: Bottom line and key points only (≈40% of source length); move the rest to Details.", active: false, rank: null },
      ],
      dropped: [
        { key: "certainty", reason: "cap", detail: "over the cap of 6 instructions per render" },
        { key: "depth", reason: "not_measured", detail: "not active yet — not measured" },
      ],
      floor: ["Keep every number.", "Never invent a claim."],
      fixed: [{ key: "length", instruction: "Main text at most 720 words (1–3 minutes to read); put the rest in Details." }],
      max_words: 720,
    },
    // The owner read's render disclosure (PEOPLE-PORT W1).
    topic_lines: [
      { label: "Logistics", says: "skip the basics — no background or definitions, keep every fact; jargon 5/5 (self-reported)", basis: "self-reported" },
      { label: "Finance", says: "explain — define its terms, add one plain example; jargon 2/5 (assumed)", basis: "assumed" },
      ...NOTHING_KNOWN,
    ],
    render_refusal: null,
    // Where the role chips come from (PEOPLE-PORT W2a, peer.crm.suggestion_origin).
    suggestion_from: { role: "executive", via: "class", hat_id: "a1" },
    ...over,
  };
}

export const LEDGER: Ledger = {
  source_hash: "h1",
  claims: [
    { id: "c1", text: "Revenue grew 12% in Q3.", tier: "must", kind: "number" },
    { id: "c2", text: "The pilot ran in two regions.", tier: "may_demote", kind: "fact" },
  ],
};

export function composeFixture(over: Partial<ComposeResponse> = {}): ComposeResponse {
  return {
    mode: "specific",
    escalated: false,
    escalation_reason: null,
    ledger: { claims: LEDGER.claims },
    results: [
      {
        person_ids: ["p1"],
        channel_id: "ch1",
        text: "**Revenue grew 12% in Q3.**\n\n- Pilot in two regions",
        spec_hash: "s1",
        ops: [{ key: "shape", instruction: "Bullets, one claim each." }],
        dropped: [],
        checks: [
          { id: "numbers", metric: "number retention", value: 1, target: 1, pass: true },
          { id: "shape", metric: "bullet ratio", value: 0.8, target: 0.6, pass: true },
        ],
        repaired: false,
        flags: [],
        missing_must: [],
        success: true,
        error: null,
        conflicts: [{ rule: "shape_high+pace_high", resolution: "pace applies to prose segments only" }],
      },
      {
        person_ids: ["p2"],
        channel_id: null,
        text: "The pilot ran in two regions.",
        spec_hash: "s2",
        ops: [],
        dropped: [],
        checks: [{ id: "numbers", metric: "number retention", value: 0, target: 1, pass: false }],
        repaired: true,
        flags: ["blocked", "numbers_dropped"],
        missing_must: ["c1"],
        success: true,
        error: null,
      },
    ],
    matrix: [
      { claim_id: "c1", tier: "must", present: [true, false] },
      { claim_id: "c2", tier: "may_demote", present: [true, true] },
    ],
    ...over,
  };
}
