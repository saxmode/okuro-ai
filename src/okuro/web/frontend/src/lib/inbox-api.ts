/**
 * Inbox API client — /api/inbox.
 *
 * Mirrors okuro.sense.inbox (Phase 1/2): the unified, ranked, deduped
 * overlay across todos / signals / reminders / continuations / research.
 * Rows are projected from the `inbox` table and ordered by salience DESC.
 * Disposition (act / defer / dismiss) writes back via /dispose.
 */

import { api } from "./api";

/**
 * THE BACKEND'S `TYPE_WEIGHT` KEYS, and that is not a comment — it is asserted.
 *
 * `src/__tests__/correctness/inbox-kind-vocabulary.test.ts` reads
 * `okuro/sense/inbox/scorer.py` and fails if this union, `KIND_LABEL`,
 * `KIND_TONE` and `KIND_ORDER` do not cover exactly its keys. `commitment` was
 * missing here for months while the live API served ten of it per fifty rows:
 * every one rendered a badge with a dot and no text, and no chip could reach
 * them. The gate exists so kind ten cannot land the same way.
 */
export type InboxKind =
  // THE HUMAN QUEUE (okuro/sense/human_queue.py): a run stopped until the
  // owner answers, an open question a run's AI put to him, an agent's prose
  // resume line waiting on his word, and a parked model a job needed (its
  // link is "Bring back", to its row on the Models page). They lead the list
  // by salience.
  | "gate"
  | "question"
  | "ask"
  | "model"
  // a role text waiting for the owner's release to public (its link is
  // "Release", to the text on WORK · Agents) — okuro.roles.release
  | "role"
  // a project charter an agent proposed, waiting for the owner's approval (its
  // link is "Review", to the text on WORK · Projects) — okuro.sense.charter_proposals
  | "charter"
  // a problem okuro reported to the owner, ONE item per problem (its link is
  // "Show", to the okuro place with the action) — okuro.notify.owner
  | "notice"
  // one of the week's five mined lessons (its link is "Decide", to the lesson
  // on KNOW · Lessons, where Approve and Reject live) —
  // okuro.sense.distill.review_batch
  | "lesson"
  | "continue"
  | "note"
  | "commitment"
  | "task"
  | "saved"
  | "signal"
  | "research"
  | "reminder"
  | "forgotten";

export type InboxState =
  | "new"
  | "surfaced"
  | "staging"
  | "active"
  | "all"
  | "disposed";

export type InboxAction = "act" | "defer" | "dismiss";

/**
 * The explain-yourself block a producer can attach to a row.
 *
 * A title plus a salience score cannot answer "what is this about, where did
 * it come from, and why is it on my list?" — this carries the answer. Written
 * by producers into their own JSON column (todos.context / signals.evidence)
 * and lifted back out server-side by inbox._tag_block, which is key-driven:
 * any producer emitting these keys renders, with no allow-list to maintain.
 *
 * Today only notes-extract populates it, so every field is optional and the
 * UI branches on presence.
 */
export interface TagBlock {
  /** Kebab-case subject, e.g. "meridian-strategy". Shown inline on the row. */
  topic?: string;
  /** People / projects / systems this item involves. */
  entities?: string[];
  /** Where in the source this came from — a quote or section name. */
  context?: string;
  /** Why this earned a slot on the list — justification, not restatement. */
  rationale?: string;
  /** Title of the originating note. */
  note_title?: string;
  note_id?: string;
  /** Extractor's 0..1 self-reported certainty. */
  confidence?: number;
}

export interface InboxItem {
  /** Composite ref "ref_table:ref_id". */
  id: string;
  kind: InboxKind;
  ref_table: string;
  ref_id: string;
  project: string | null;
  title: string;
  /** Ranked salience score (~0..0.1), DESC ordering. */
  salience: number;
  importance: number;
  type_weight: number;
  source_trust: number;
  gravity: number;
  age_anchor_at: string | null;
  state: string;
  dedup_key: string | null;
  /** >1 means this row collapsed N duplicates. */
  dup_count: number;
  snoozed_until: string | null;
  surfaced_at: string | null;
  created_at: string;
  updated_at: string;
  /** True when the source row has an expandable markdown body. */
  has_detail?: boolean;
  /** Present when this row's producer explained itself. See TagBlock. */
  tags?: TagBlock | null;
  /**
   * Where this row's verb goes, when it is not a disposition. Human-queue
   * rows: "Answer" → the run's task page (gate, question); "Open" → the
   * project on the resume board (ask, which has no answer path). A todo whose
   * detail is one in-app address: "Open" → that address. Server-built
   * (`human_queue.link_for`, `sense/inbox.in_app_link` — same origin only),
   * never derived here.
   */
  link?: InboxLink | null;
  /** todos only: the session already working on it (reopened, not restarted). */
  claimed_session_id?: string | null;
}

export interface InboxLink {
  href: string;
  /** Answer → a run's task page · Open → a project, or a todo's in-app address · Bring back → a parked
   *  model's row on the Models page · Release → a role's text · Show → the
   *  okuro place an owner notice's action names · Decide → a lesson of the
   *  week on the Lessons page (okuro/sense/human_queue.py link_for) */
  label: "Answer" | "Open" | "Bring back" | "Release" | "Show" | "Decide";
}

export const inboxApi = {
  list: (params?: {
    kind?: InboxKind;
    /** Partition over the overlay; defaults to the gated "surfaced" view. */
    state?: InboxState;
    project?: string;
    limit?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.kind) qs.set("kind", params.kind);
    qs.set("state", params?.state ?? "surfaced");
    if (params?.project) qs.set("project", params.project);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const q = qs.toString();
    return api<{ inbox: InboxItem[] }>(`/api/inbox${q ? `?${q}` : ""}`);
  },

  /**
   * `snooze_until` IS GONE FROM THIS SIGNATURE, ruled by the owner (START
   * summary S4). It was accepted here and no caller ever passed it, so
   * "Defer" always deferred to the server's default — a parameter that
   * outlived its last reader, which is the shape three post-p10 defects had.
   * The endpoint still accepts it (`DisposeBody.snooze_until`), so wiring a
   * real until-picker later needs no backend change and no re-decision; it
   * just does not pretend to exist in the client until something calls it.
   */
  /**
   * THE SHOWING PANE'S STATEMENT THAT THESE ITEMS WERE ON SCREEN — the only
   * writer of the engagement readout's "views" (2026-11-20). `list` is a pure
   * read now; call this through `useInboxImpression`, never directly, so it
   * fires once per activation of a VISIBLE pane and never from a mounted but
   * inactive one. The server drops it for automation (okuro.sense.attention).
   */
  impression: (body: {
    surface: "inbox" | "now" | "task";
    item_ids: string[];
    state?: InboxState;
    kind?: InboxKind | null;
  }) =>
    api<{ logged: boolean; reason?: string }>(`/api/inbox/impression`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  dispose: (id: string, action: InboxAction) =>
    api<InboxItem>(`/api/inbox/${id}/dispose`, {
      method: "POST",
      body: JSON.stringify({ action }),
    }),

  /**
   * Fetch the readable body of any inbox item's source row → markdown, so a
   * row of any kind can expand inline. The server resolves ref_table
   * (todos / thoughts / commitments / signals / reminder_suggestions) into a
   * single normalized body; unknown tables resolve to null.
   */
  detail: (refTable: string, refId: string) =>
    api<InboxDetail>(
      `/api/inbox/detail?ref_table=${encodeURIComponent(refTable)}&ref_id=${encodeURIComponent(refId)}`,
    ),
};

export interface InboxDetail {
  body?: string | null;
  /** Same block the list payload carries — see TagBlock. */
  tags?: TagBlock | null;
}
