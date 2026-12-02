# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Shared helpers for profile-compliance hooks across providers.
# index: imports | helpers | def extract_profile_compliance_rules | def build_profile_turn_context | def detect_profile_violations | writers
# AGENT_HEADER_END -->
"""Shared compliance-rules cache for provider hook scripts.

Multiple provider adapters (claude, gemini, future) install Stop/AfterAgent
hooks that enforce the user profile. They all read the same JSON cache at
``~/.okuro/profile-hook-rules.json`` so the rules live in one place even
though the hook scripts and their stdin/stdout shapes differ per provider.

This module owns the caches: extracting the profile subset and writing it
atomically to disk. Adapters call ``write_profile_hook_rules()`` and
``write_profile_turn_context()`` from their ``install_hooks()`` methods.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import time
import uuid
from collections import Counter
from typing import Any
from okuro.db.engine import okuro_home

log = logging.getLogger(__name__)


def _rules_path() -> str:
    return str(okuro_home() / "profile-hook-rules.json")


def _turn_context_path() -> str:
    return str(okuro_home() / "profile-turn-context.txt")


def atomic_write_text(path: str, content: str, *, mode: int | None = None) -> str:
    """Atomically write ``content`` to ``path`` (temp file + os.replace).

    Shared by every provider adapter that persists a config or hook-script
    file so the "write tmp, fsync, rename" pattern lives in exactly one
    place. ``os.replace`` is atomic on POSIX and on same-volume Windows, so
    a concurrent reader sees either the whole old file or the whole new one
    — never a truncated mid-write.

    ``mode`` (a hook script: 0o755) is set on the TEMP file, before the
    rename: a chmod after it leaves the name pointing at a 0644 file for a
    moment, and a hook launched then is "Permission denied" (todo 94915bbe).
    """
    target_dir = os.path.dirname(path) or "."
    os.makedirs(target_dir, exist_ok=True)
    ts = time.strftime("%Y%m%dT%H%M%S")
    # Unique per CALL, not per process-second: two threads installing the same
    # hook in one second shared one temp name, and the second rename found the
    # first one's file already gone (FileNotFoundError). "x" refuses a clash.
    tmp_path = os.path.join(
        target_dir,
        f"{os.path.basename(path)}.tmp.{os.getpid()}.{ts}.{uuid.uuid4().hex[:12]}",
    )
    try:
        with open(tmp_path, "x") as f:
            f.write(content)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass  # fsync optional — atomicity comes from rename
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return path


def atomic_write_json(path: str, obj: Any) -> str:
    """Atomically write ``obj`` as indented JSON. See ``atomic_write_text``."""
    return atomic_write_text(path, json.dumps(obj, indent=2) + "\n")


def _violations_log_path() -> str:
    return str(okuro_home() / "profile-violations.jsonl")


# Map detector violation strings to a stable bucket key (the prefix the
# detectors themselves use) plus a short corrective directive. The directive
# is what the agent sees — a literal "don't do X" derived from the detector
# that just caught the agent doing X. Reusing detector vocabulary keeps the
# feedback loop tight: the agent sees the same name in instructions, in the
# per-turn context, and (eventually) in the block-mode reason text.
_BUCKET_DIRECTIVES: dict[str, str] = {
    "show_ids": "no commit/memory IDs in backticks; no UUIDs in body",
    "long_paragraph": "no 5+ sentence prose; use tables/bullets",
    "items_per_level": "cap any single list block at 7 items",
    "section_numbering": "don't number headings (## 1. / ### 2))",
    "avoid_preamble": "don't open with 'Sure'/'Of course'/'Let me'",
    "avoid_question_restatement": "don't open by restating the request",
    "codebase_intel_bypass": "call cortex_scope before claiming code is absent; an empty scoped result is not proof it's missing",
    "reply_volume": "cut prose length; move detail to a table or an artifact",
}


# DETECTOR VALIDITY — one registry, read by EVERY consumer.
#
# WHY IT EXISTS. `avoid_preamble` was excluded from block mode on 2026-07-29
# with a written rationale (below), and the exclusion reached exactly one
# consumer: the block-detector default. The ADVISORY failure-modes block —
# which is injected into every turn and into every provider's instruction file
# — kept promoting it, so the detector the system had just judged invalid was
# the loudest thing an agent read each turn. Measured: `avoid_preamble ×13` at
# the top of a live turn-context block.
#
# CLASS: a judgement recorded at one consumer instead of at the fact. Same
# shape as the tool_routing rule that reached 2 of 4 surfaces (WP1). The fix is
# that validity is now a property of the DETECTOR, and both consumers derive
# from it, so retiring the next detector cannot reach half the system.
#
#   advise — worth showing an agent as a recurring failure mode.
#
# NO `block` FIELD SINCE 2026-11-28. It said which detectors the forced
# rewrite could refuse a reply on. Nothing has refused a reply since the
# profile Stop hook retired (2026-11-24; ingest detection is log-only), and
# the owner removed the dead switch with it (batch 2 item 9 = A, todo
# 64a75ef8). The per-detector blocking evidence (rates, kill criteria) is in
# git history at the commit before the removal.
_DETECTOR_VALIDITY: dict[str, dict] = {
    "show_ids":            {"advise": True},
    "long_paragraph":      {"advise": True},
    "items_per_level":     {"advise": True},
    # The detector reads `_strip_fences(last_text)`: on RAW text
    # `^#{1,6}\s*\d+[.)]\s` matched a Python comment inside a fence
    # (`# 1. claim the task`) exactly as it matched `## 1. Foo`.
    "section_numbering":   {"advise": True},
    # INVALIDATED AS A SIGNAL. The regex matches an OPENING WORD, so it fires
    # on proof-announcing openers ("Measured:", "Let me check whether...") at a
    # 0.8% base rate, and it fired ZERO times on all seven replies the user
    # actually identified as failures. A detector that cannot see the failure
    # it is named for must not be the headline an agent reads every turn — it
    # trains avoidance of a word while the real defect (reply volume) goes
    # unmeasured.
    "avoid_preamble":      {"advise": False,
                            "why": "matches an opening word, not the failure; "
                                   "0 hits on the 7 labelled bad replies"},
    "avoid_question_restatement": {"advise": True},
    "codebase_intel_bypass":      {"advise": True},
    # Counts PROSE chars (code fences and table rows excluded), so a
    # table-heavy answer — the format the profile asks for — is never counted.
    "reply_volume":        {"advise": True},
}


def detector_validity(bucket: str) -> dict:
    """Validity record for a detector bucket. Unknown buckets advise."""
    return _DETECTOR_VALIDITY.get(bucket, {"advise": True})


def _bucket_for_violation(violation: str) -> str:
    """Return the stable bucket key for a violation string, or '' if unknown.

    Detector strings have the shape ``"<key>=<bool> but <reason>"`` or
    ``"<key>: <detail>"``. The bucket key is the first identifier — that's
    also the only stable surface across detector wording changes.
    """
    if not isinstance(violation, str):
        return ""
    head = violation.strip().split(None, 1)[0] if violation.strip() else ""
    head = head.rstrip(":").split("=", 1)[0]
    return head if head in _BUCKET_DIRECTIVES else ""


def _recent_violation_counts(
    log_path: str | None = None,
    *,
    window_seconds: int = 7 * 24 * 3600,
    now: float | None = None,
) -> Counter[str]:
    """Tally violations by bucket within the trailing ``window_seconds``.

    Best-effort read: missing file, malformed lines, or unknown buckets are
    silently dropped. The renderer treats an empty counter as "no failure
    modes worth surfacing" and emits no block at all.

    The special key ``"__turns__"`` carries the number of evaluated turns in
    the window — the DENOMINATOR. Without it a count is unreadable: "13" is a
    crisis at 30 turns and noise at 3,000, and the block was printing bare
    counts.
    """
    path = log_path or _violations_log_path()
    counts: Counter[str] = Counter()
    if not os.path.isfile(path):
        return counts

    cutoff = (now if now is not None else time.time()) - window_seconds

    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                ts = rec.get("ts")
                if not isinstance(ts, str):
                    continue
                try:
                    rec_epoch = calendar.timegm(
                        time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
                    )
                except Exception:
                    continue
                if rec_epoch < cutoff:
                    continue
                # Every in-window TURN record is one evaluated turn, whether or
                # not it carried a violation. A record carrying "detector" is
                # NOT a turn: it is one detector's finding on a turn another
                # record already counted (the codebase-intel Stop hook logs only
                # on a hit; ingest logs one when the profile hook already
                # recorded the turn). Counting it as a turn inflated the
                # denominator by one per finding.
                if "detector" not in rec:
                    counts["__turns__"] += 1
                vlist = rec.get("violations")
                if not isinstance(vlist, list):
                    continue
                seen_per_record: set[str] = set()
                for v in vlist:
                    bucket = _bucket_for_violation(v)
                    if not bucket:
                        continue
                    seen_per_record.add(bucket)
                # One record may contain multiple violations of the same
                # bucket (e.g. two different show_ids strings). We only
                # count each bucket once per record so the count reflects
                # turns-affected, not detector firings — closer to the
                # signal the agent should care about.
                for bucket in seen_per_record:
                    counts[bucket] += 1
    except Exception:
        return counts
    return counts


def build_recent_failure_modes_block(
    *,
    top_n: int = 4,
    log_path: str | None = None,
    window_seconds: int = 7 * 24 * 3600,
    now: float | None = None,
    audience: str = "agent",
) -> str:
    """Render a compact block listing the top-N recurring failure modes.

    Returns ``""`` when nothing recent triggered a detector — the consumer
    decides whether to omit the section or render an empty placeholder.

    ``audience`` decides whether the counts are printed, and it is the whole
    point of this parameter:

    - ``"agent"`` (default) — buckets and their corrective directives, ordered
      most-repeated first, WITHOUT counts, denominators or percentages. A rate
      three words from "do not repeat" argues that the violation is rare and
      therefore tolerable; calibrating an imperative is precisely what an agent
      must not do. Frequency survives as ORDER.
    - ``"maintainer"`` — the same rows carrying ``×count/turns (rate%)``. This
      is the owner's before/after instrument and the ONLY place these detector
      rates are rendered: ``compliance_scorecard`` covers protocol adherence
      (bootstrap / report / cortex / memory / progress), never the profile
      detectors. Deleting the numbers outright would have destroyed the
      measurement, which is why they moved channel instead.

    The denominator itself is NOT optional in either mode's computation — clean
    turns still count toward ``__turns__``. A log of only violating turns makes
    every rate 100% by construction, which is the defect the denominator was
    added to fix; that fix is untouched, it simply stopped being agent-facing.
    """
    counts = _recent_violation_counts(
        log_path=log_path,
        window_seconds=window_seconds,
        now=now,
    )
    turns = counts.pop("__turns__", 0)
    # Detectors judged invalid are not advised. The judgement lives in
    # _DETECTOR_VALIDITY, so a retirement reaches this consumer and the
    # block-mode default together — the whole point of the registry.
    counts = Counter({
        b: n for b, n in counts.items() if detector_validity(b).get("advise")
    })
    if not counts:
        return ""

    top = counts.most_common(top_n)
    days = max(1, window_seconds // (24 * 3600))

    if audience == "maintainer":
        header = f"Frequent failure modes (last {days}d) — DO NOT repeat:"
        if turns:
            header = (
                f"Frequent failure modes (last {days}d, {turns} turns "
                f"evaluated) — DO NOT repeat:"
            )
        lines = [header]
        for bucket, count in top:
            directive = _BUCKET_DIRECTIVES.get(bucket, "")
            suffix = f" — {directive}" if directive else ""
            # Rate, not a bare count. "13" is a crisis at 30 turns and noise at
            # 3,000, and this block once printed only the numerator.
            rate = f" ×{count}"
            if turns:
                rate = f" ×{count}/{turns} ({100.0 * count / turns:.1f}%)"
            lines.append(f"- {bucket}{rate}{suffix}")
        return "\n".join(lines)

    # audience == "agent": order carries the frequency, nothing else does.
    lines = [
        f"Your own violations from the last {days}d, most repeated first. "
        f"Do not repeat them:"
    ]
    for bucket, _count in top:
        directive = _BUCKET_DIRECTIVES.get(bucket, "")
        suffix = f" — {directive}" if directive else ""
        lines.append(f"- {bucket}{suffix}")
    return "\n".join(lines)


def _rule_text(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("rule", "label", "title", "name", "description"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def _flatten_rule_items(items: Any) -> list[str]:
    if isinstance(items, (list, tuple)):
        out: list[str] = []
        for item in items:
            out.extend(_flatten_rule_items(item))
        return out
    if isinstance(items, dict):
        text = _rule_text(items)
        if text:
            return [text]
        out = []
        for value in items.values():
            out.extend(_flatten_rule_items(value))
        return out
    if isinstance(items, str) and items.strip():
        return [items.strip()]
    return []


def _contains_any(text: str, needles: tuple[str, ...]) -> bool:
    lower = text.lower()
    return any(needle in lower for needle in needles)


# The hard answer-first line every communication directive closes on. This is
# structural contract text (the single most load-bearing rule), not a profile
# rule — it renders identically regardless of profile so the model always sees
# the same final instruction. Everything ABOVE it is dynamic from the profile.
COMM_DIRECTIVE_CLOSER = "First token = the answer."


def _cap_first(text: str) -> str:
    text = text.strip()
    return text[:1].upper() + text[1:] if text else text


# ---------------------------------------------------------------------------
# Response length, as a NUMBER the agent can actually follow
# ---------------------------------------------------------------------------
#
# `communication.response_length` was a bare word — "concise" — and the gate
# that enforced it counted characters against a hardcoded 2000 that no layer
# ever told the agent. So the instruction was qualitative and the refusal was
# quantitative: told to be shorter, never told shorter THAN WHAT, and the only
# way to learn the number was to cross it and be blocked into a re-emit.
#
# The owner, 2026-09-09: "the setting in okuro about answer length should have a
# character value that can be followed. Answering then stoping then rewriting
# the answer via the stop-hook is stupid."
#
# Same class this session has been closing all along: a rule whose precise form
# lives in the enforcement layer and whose vague form lives in the instruction
# layer. One definition now, and the budget is STATED wherever the rule is.
#
# Counts PROSE only — code fences and table rows are excluded by the detector,
# so a long table never eats the budget. That is deliberate: tables are the
# format this user asked for, and a budget that punished them would push the
# reply back toward the prose it exists to prevent.
RESPONSE_LENGTH_BUDGETS: dict[str, int] = {
    "terse": 800,
    "brief": 1200,
    "concise": 2000,
    "balanced": 3000,
    "moderate": 3000,
    "detailed": 4500,
    "thorough": 4500,
    "comprehensive": 6000,
}

#: Used when `response_length` is set to something not in the map. Matches the
#: previous hardcoded gate threshold, so an unknown word never tightens the
#: budget silently — it lands exactly where the gate already was.
DEFAULT_RESPONSE_BUDGET = 2000


def response_budget(profile: dict | None = None) -> int:
    """The prose-character budget this profile's `response_length` means."""
    if profile is None:
        # Same loader every other reader here uses. An earlier draft called a
        # `_load_profile()` that does not exist -- it raised only on the
        # no-argument path, and the one test covering that path SKIPS when
        # $OKURO_HOME points at a test sandbox, so the suite stayed green over
        # a NameError. Caught by calling it for real.
        try:
            from okuro.yu.profile import get_profile_raw
            profile = get_profile_raw()
        except Exception:
            return DEFAULT_RESPONSE_BUDGET
    comm = (profile or {}).get("communication") or {}
    rl = comm.get("response_length")
    if isinstance(rl, str):
        return RESPONSE_LENGTH_BUDGETS.get(rl.strip().lower(), DEFAULT_RESPONSE_BUDGET)
    return DEFAULT_RESPONSE_BUDGET


def presentation_directive(profile: dict | None) -> str:
    """ONE positive line for the recurring channels (output style, per-turn
    hook) from the owner's ``presentation`` — the full block lives in the
    behavioural contract (sections.build_presentation_block). ``""`` when the
    profile has none. Decisions shown by seeing win the line: that rule fires
    at the moment a turn poses a choice, which is exactly when it is needed."""
    try:
        from okuro.sense.bootstrap.sections import owner_presentation
        from okuro.peer.profile_v2 import registry as R
    except Exception:
        return ""
    pres = owner_presentation((profile or {}).get("presentation")) if isinstance(
        profile, dict) else {}
    kinds = pres.get("decide_by_seeing") or []
    if kinds:
        named = [k for k in R.DECISION_KIND_VALUES if k in kinds]
        listed = ", ".join(named[:-1]) + (" or " if len(named) > 1 else "") + named[-1]
        return ("When asking the user to decide on " + listed + ": show each option as a "
                "sample of its real outcome, side by side — the decided part hi-fi, the rest "
                "a grey wireframe, plain everyday words")
    modality = pres.get("modality")
    if modality in R.PRESENTATION_MODALITY_LINES:
        return R.PRESENTATION_MODALITY_LINES[modality].rstrip(".")
    return ""


def build_comm_directive(profile: dict | None = None) -> str:
    """Render the communication protocol as ONE positive imperative checklist.

    Single source of truth for BOTH the Claude Code system-tier output-style
    body AND the per-turn hook payload (``build_profile_turn_context``). One
    builder means the two channels can never drift.

    Contract:
      * Positive / imperative phrasing only. Bullets are derived from the
        profile's POSITIVE fields (``communication.patterns``,
        ``format_preferences.preferred``, ``response_length``) — never the
        avoid / pet-peeve / hate lists. Negations ("no preamble") get
        under-weighted; the positive form ("lead with the answer") does not.
      * At most 7 bullets.
      * Always closes with the hard answer-first line so recency lands on the
        single most load-bearing rule.

    Dynamic from the profile — no baked rule prose in the bullets. Returns
    ``""`` only when there is no profile at all (caller omits the block).
    """
    if profile is None:
        try:
            from okuro.yu.profile import get_profile_raw
            profile = get_profile_raw()
        except Exception:
            profile = None
    if not isinstance(profile, dict) or not profile:
        return ""

    comm = profile.get("communication") if isinstance(profile.get("communication"), dict) else {}
    fmt = comm.get("format_preferences") if isinstance(comm.get("format_preferences"), dict) else {}

    bullets: list[str] = []
    seen: set[str] = set()

    def _add(text: str) -> None:
        text = " ".join(text.split()).rstrip(".")
        key = text.lower()
        if not text or key in seen or len(bullets) >= 7:
            return
        seen.add(key)
        bullets.append(_cap_first(text))

    # 1. Positive behavioural rules (patterns) — "lead with answer" leads.
    for rule in _flatten_rule_items(comm.get("patterns")):
        _add(rule)

    # 2. Preferred formats, collapsed into one imperative bullet.
    preferred = _flatten_rule_items(fmt.get("preferred", fmt.get("prefer")))
    if preferred:
        _add("Use " + ", ".join(preferred) + " over prose")

    # 3. Response length.
    rl = comm.get("response_length")
    if isinstance(rl, str) and rl.strip():
        budget = RESPONSE_LENGTH_BUDGETS.get(rl.strip().lower())
        if budget:
            # POSITIVE phrasing, pinned by test_comm_directive: this list is
            # the directive layer and a negation here reads as a prohibition
            # the agent then has to invert before acting on it.
            _add(
                "Keep replies " + rl.strip() + " — up to "
                + str(budget) + " characters of PROSE "
                "(code blocks and table rows are free)"
            )
        else:
            _add("Keep replies " + rl.strip())

    # 4. Presentation — how to SHOW (the full block is in the contract).
    pres_line = presentation_directive(profile)
    if pres_line:
        _add(pres_line)

    lines = ["Communication protocol — apply to EVERY reply:"]
    lines.extend(f"- {b}" for b in bullets)
    lines.append(COMM_DIRECTIVE_CLOSER)
    return "\n".join(lines)


def extract_profile_compliance_rules() -> dict[str, Any]:
    """Pull the profile subset used by the compliance detectors.

    Reads the active profile via ``okuro.yu.profile.get_profile_raw()`` and
    projects out the keys the hook understands. Any read failure (no DB,
    empty profile, schema drift) returns ``{"enabled": False}`` so the
    hook becomes a no-op rather than misfiring on malformed inputs.
    """
    try:
        from okuro.yu.profile import get_profile_raw
        profile = get_profile_raw()
    except Exception:
        return {"enabled": False}

    if not isinstance(profile, dict) or not profile:
        return {"enabled": False}

    ui = profile.get("ui_adaptations") or {}
    info = ui.get("information") if isinstance(ui, dict) else {}
    layout = ui.get("layout") if isinstance(ui, dict) else {}
    comm = profile.get("communication") or {}
    fmt = comm.get("format_preferences") if isinstance(comm, dict) else {}

    info = info if isinstance(info, dict) else {}
    layout = layout if isinstance(layout, dict) else {}
    fmt = fmt if isinstance(fmt, dict) else {}

    avoid_list = fmt.get("avoid") if isinstance(fmt.get("avoid"), list) else []
    raw_preferred = fmt.get("preferred", fmt.get("prefer"))
    preferred_list = raw_preferred if isinstance(raw_preferred, list) else []
    pattern_list = comm.get("patterns") if isinstance(comm.get("patterns"), list) else []
    pet_peeves = comm.get("pet_peeves") if isinstance(comm.get("pet_peeves"), list) else []

    profile_text = " ".join(
        _flatten_rule_items(avoid_list)
        + _flatten_rule_items(preferred_list)
        + _flatten_rule_items(pattern_list)
        + _flatten_rule_items(pet_peeves)
    )

    avoid_long = any("long paragraph" in item.lower() for item in _flatten_rule_items(avoid_list))
    avoid_preamble = _contains_any(
        profile_text,
        (
            "lead with answer",
            "lead with the answer",
            "no preamble",
            "avoid preamble",
            "filler",
        ),
    )
    avoid_restatement = _contains_any(
        profile_text,
        (
            "restating the question",
            "restate the question",
            "restating",
            "repeat the question",
        ),
    )

    # NO REFUSAL FIELDS. The rules carried `mode` (env OKURO_PROFILE_HOOK_MODE)
    # and `block_detectors` (env OKURO_PROFILE_HOOK_BLOCK_DETECTORS, or the
    # profile's `communication.enforce_rewrite`) for the forced rewrite: the
    # Stop hook refusing a finished reply. That hook retired 2026-11-24 and
    # nothing read either field since; the owner removed the switch
    # 2026-11-28 (batch 2 item 9 = A, todo 64a75ef8). Detection and the
    # violations log are unchanged.
    return {
        "enabled": True,
        "section_numbering": info.get("section_numbering"),
        "show_ids": info.get("show_ids"),
        "items_per_level": layout.get("items_per_level"),
        "avoid_long_paragraphs": avoid_long,
        "avoid_preamble": avoid_preamble,
        "avoid_question_restatement": avoid_restatement,
        "max_sentences_per_paragraph": 4,
        "long_paragraph_min_chars": 400,
        # Provisional, log-only. Derived from the one labelled session where
        # the user named seven replies as failures: their prose length ran
        # 2,032-3,560 chars and NO existing detector fired on any of them.
        # DERIVED from response_length, not hardcoded. The number the gate
        # counts against is now the same number the agent is told, so crossing
        # it is a mistake the agent can see coming instead of one it can only
        # discover by being refused.
        "reply_volume_min_chars": response_budget(profile),
        "violations_log_path": _violations_log_path(),
    }


#: The anchor the packet stamps on the full contract and the per-turn block
#: cites. One literal, so the pointer cannot name a section that moved.
COMM_ANCHOR = "§COMM"

#: Hard cap on the compact block. The per-turn channel fires before EVERY
#: draft, so its cost is paid once per turn for the life of the session — the
#: opposite of the packet, which is paid once. Anything that does not change
#: what the next reply looks like does not belong here.
_COMPACT_MAX_RULES = 5
_COMPACT_MAX_CHARS = 620


def build_comm_compact(profile: dict | None = None, *, pointer: bool = True) -> str:
    """The COGNITIVE contract, compressed for the per-turn channel.

    WHY THIS EXISTS, measured 2026-09-09 by null test: ``build_comm_directive``
    reads ONE of thirteen profile sections and never touches
    ``cognitive_style``. Feeding it the real profile, a profile with
    cognitive_style deleted, and a profile with the neurotype INVERTED
    ("prefers long prose, enjoys repetition, wants open questions") produced
    byte-identical output. So the two channels that fire on every turn — the
    system-prompt output style and this pre-draft hook — carried a generic
    style guide, while everything that actually describes the user reached the
    bootstrap packet ONCE and was never repeated.

    That is the wrong way round. The packet is read once and competes with
    ~23k chars; the per-turn block is the only channel that can shape a reply
    before it is drafted. The deepest part of the profile was in the weakest
    place.

    WHAT COMPRESSES. The packet's Behavioral Contract renders each rule with
    its RATIONALE ("monotropic attention locks onto one thread; overflow breaks
    focus"). The rationale is what makes a rule persuasive on first read and
    what makes it expensive on the fiftieth. This block keeps the rule and
    drops the rationale, then points at the anchor where the full form lives —
    so the model can re-read the reasoning without it being re-sent every turn.

    GENERIC BY CONSTRUCTION. Every line derives from the profile:
    ``cognitive_style.neurotype``, ``cognitive_style.implications``,
    ``communication.response_length`` and ``communication.anger_protocol``.
    A user with no ``cognitive_style`` gets the formatting rules alone; a user
    with a different neurotype gets different rules. Nothing here is written
    for one person, which is the test ``test_comm_compact_is_generic`` pins.

    ``pointer`` — whether the closing line points at the full contract in the
    bootstrap packet. A session that never bootstrapped (the chat page / side
    panel, whose system prompt carries this block: ``chat_sessions``) passes
    ``pointer=False``: a pointer at a packet the reader does not hold sends it
    to fetch ~13k tokens it was spared. Default True = every other channel.
    """
    if profile is None:
        try:
            from okuro.yu.profile import get_profile_raw
            profile = get_profile_raw()
        except Exception:
            profile = None
    if not isinstance(profile, dict) or not profile:
        return ""

    cog = profile.get("cognitive_style") if isinstance(profile.get("cognitive_style"), dict) else {}
    comm = profile.get("communication") if isinstance(profile.get("communication"), dict) else {}

    # --- headline: who you are talking to, in one line -------------------
    bits: list[str] = []
    neuro = _flatten_rule_items(cog.get("neurotype"))
    if neuro:
        bits.append("/".join(neuro[:2]))
    rl = comm.get("response_length")
    if isinstance(rl, str) and rl.strip():
        # The BUDGET travels with the word. The per-turn block is the only
        # profile text present before the agent drafts, so if the number is
        # not here the agent cannot aim at it -- it can only be told, after
        # the fact, that it missed.
        budget = RESPONSE_LENGTH_BUDGETS.get(rl.strip().lower())
        bits.append(f"{rl.strip()} (max {budget} prose chars)" if budget else rl.strip())
    abstraction = cog.get("abstraction")
    if isinstance(abstraction, str) and abstraction.strip():
        bits.append(abstraction.strip())

    # --- the rules that change the SHAPE of a reply ----------------------
    # `implications` is the profile's own list of what the neurotype means in
    # practice. Rules are taken in declared order: the profile author put the
    # load-bearing ones first, and re-ranking here would silently override an
    # editorial decision made in the profile.
    rules: list[str] = []
    seen: set[str] = set()
    for text in _flatten_rule_items(cog.get("implications")):
        # Keep the RULE, drop a trailing rationale clause. The packet carries
        # the full sentence; this channel carries the instruction.
        rule = text.split(" — ")[0].split(" - ")[0].strip().rstrip(".")
        key = rule.lower()
        if not rule or key in seen:
            continue
        seen.add(key)
        rules.append(rule)
        if len(rules) >= _COMPACT_MAX_RULES:
            break

    # --- the conditional protocol, if the profile declares one -----------
    anger = comm.get("anger_protocol") if isinstance(comm.get("anger_protocol"), dict) else {}
    anger_line = ""
    trigger = anger.get("trigger")
    do_items = _flatten_rule_items(anger.get("do"))
    if isinstance(trigger, str) and trigger.strip() and do_items:
        anger_line = f"If frustrated ({trigger.strip()}): " + ", ".join(do_items[:3]) + "."

    # THE BLOCK MUST EARN ITS PLACE, because emitting it SUPPRESSES the full
    # directive in the per-turn channel. A profile with no cognitive_style but
    # a `response_length` produced a two-line stub — "Reader: concise." plus a
    # pointer — which replaced "lead with answer / consistent format / use
    # bullets and tables". That user got LESS than before the change.
    #
    # So the bar is COGNITIVE content: a neurotype or at least one implication.
    # `response_length` and `abstraction` decorate the headline; they cannot
    # justify the block on their own. Below the bar this returns "" and the
    # caller falls back to the directive, which is the right answer for a user
    # who never filled the section in.
    if not rules and not neuro:
        return ""

    lines = [f"{COMM_ANCHOR} — how this user needs to be answered"]
    if bits:
        lines.append("Reader: " + " · ".join(bits) + ".")
    for rule in rules:
        lines.append(f"- {rule}")
    if anger_line:
        lines.append(anger_line)
    if pointer:
        lines.append(
            f"Full contract with reasoning: {COMM_ANCHOR} in your bootstrap packet."
        )

    out = "\n".join(lines)
    if len(out) > _COMPACT_MAX_CHARS:
        out = out[: _COMPACT_MAX_CHARS - 3].rstrip() + "..."
    return out


#: The first line of the per-turn block. A caller that embeds the block once in
#: a system prompt (the chat prompt) says "every reply", not "this turn".
TURN_CONTEXT_HEADING = "Okuro user profile for this turn:"


def build_profile_turn_context(
    *, pointer: bool = True, heading: str = TURN_CONTEXT_HEADING
) -> str:
    """Render concise per-turn profile guidance for prompt-injection hooks.

    ``pointer`` / ``heading`` are for the one caller that is not a per-turn
    hook: the chat page / side panel puts this exact block in its system prompt
    at spawn (``chat_sessions.chat_system_prompt``) because those sessions do not
    bootstrap. They change the framing only — never the rules, which still come
    from the one set of builders below, so the two channels cannot drift.

    Splits the user's profile into two explicit blocks so anti-patterns
    (pet_peeves, avoid-rules, hates) cannot be misread as positive directives
    when injected into a model's pre-turn context. Layout::

        Okuro user profile for this turn:
        Do:
        - lead with answer
        - tables
        Avoid:
        - long paragraphs
        - preamble
    """
    try:
        from okuro.yu.profile import get_profile_raw
        profile = get_profile_raw()
    except Exception:
        return ""

    if not isinstance(profile, dict) or not profile:
        return ""

    comm = profile.get("communication") if isinstance(profile.get("communication"), dict) else {}
    fmt = comm.get("format_preferences") if isinstance(comm.get("format_preferences"), dict) else {}
    work = profile.get("work_style") if isinstance(profile.get("work_style"), dict) else {}

    do_candidates: list[str] = []
    do_candidates.extend(_flatten_rule_items(comm.get("patterns")))
    do_candidates.extend(_flatten_rule_items(fmt.get("preferred", fmt.get("prefer"))))

    # Order: structural avoid-rules first (most actionable per-turn — "no
    # long paragraphs", "no preamble"), then pet_peeves and hates which
    # are broader behavioral signals. The cap then keeps the structural
    # signals visible even when pet_peeves/hates lists are long.
    avoid_candidates: list[str] = []
    avoid_candidates.extend(_flatten_rule_items(fmt.get("avoid")))
    avoid_candidates.extend(_flatten_rule_items(comm.get("pet_peeves")))
    avoid_candidates.extend(_flatten_rule_items(work.get("hates")))

    def _dedupe(items: list[str], cap: int) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for item in items:
            text = " ".join(item.split()).rstrip(".")
            key = text.lower()
            if not text or key in seen:
                continue
            seen.add(key)
            out.append(text)
            if len(out) >= cap:
                break
        return out

    do_bullets = _dedupe(do_candidates, cap=4)
    # NOT cap=4. The profile carried five avoid items and the fifth --
    # "complicated language" -- was dropped before it ever reached a turn.
    # A cap that silently discards the newest entry makes a profile edit look
    # like it did not take. The whole list is short by construction; the 1400
    # char clamp below is the real budget and it reports nothing silently
    # either, because `Avoid:` is the last thing added before it.
    avoid_bullets = _dedupe(avoid_candidates, cap=8)

    # Communication directive: same source as the Claude Code output-style
    # body, appended LAST so recency lands on the answer-first contract.
    directive = build_comm_directive(profile)

    # The COGNITIVE half — who the reader is, not just how to format for them.
    compact = build_comm_compact(profile, pointer=pointer)

    # THE `Do:` BLOCK IS DROPPED WHEN THE DIRECTIVE IS PRESENT, because they
    # are the same content twice. Both read `communication.patterns` and
    # `format_preferences.preferred`: `Do:` rendered them as bare bullets and
    # `build_comm_directive` rendered them as imperatives, so this channel
    # opened and closed with "lead with answer / consistent format / bullets /
    # tables". Measured on the live profile: ~35 tokens of pure repetition, in
    # the one channel that pays its cost on EVERY turn — and repetition is the
    # user's own first-listed pet peeve. The freed budget is what pays for the
    # cognitive block; net cost is roughly flat.
    #
    # `Avoid:` stays. It is the only place the anti-patterns appear, and the
    # split exists so a pet peeve is never misread as a positive directive.
    if not do_bullets and not avoid_bullets and not directive and not compact:
        return ""

    lines = [heading]
    if compact:
        lines.append(compact)
        lines.append("")
    elif do_bullets:
        lines.append("Do:")
        lines.extend(f"- {b}" for b in do_bullets)
    if avoid_bullets:
        lines.append("Avoid:")
        lines.extend(f"- {b}" for b in avoid_bullets)

    failure_modes = build_recent_failure_modes_block()
    if failure_modes:
        lines.append("")
        lines.append(failure_modes)

    context = "\n".join(lines)
    if len(context) > 1400:
        context = context[:1397].rstrip() + "..."

    # Append AFTER truncation so the closing instruction is never clipped — it
    # must be intact and last, the final thing the model reads before drafting.
    #
    # WHEN THE COMPACT BLOCK IS PRESENT, ONLY THE CLOSER FOLLOWS. The full
    # directive re-states `patterns` + `preferred` + `response_length`, which
    # the compact block already carries as "structured output over prose" and
    # "needs short, focused communication blocks". Shipping both put the same
    # instruction in this channel three times (Do: bullets, compact rules,
    # directive bullets) — measured at 1185 chars, LARGER than the 1063 it
    # replaced, which is the opposite of the point.
    #
    # The closer survives alone because its value is positional, not
    # informational: it is the last line before drafting, and recency is what
    # makes "first token = the answer" land. The output style keeps the full
    # directive — that channel has no compact block to duplicate.
    if compact:
        # The presentation line rides with the closer (after the clamp, so it
        # is never clipped): the compact block carries no presentation, and
        # the directive that does is not sent on this path.
        pres_line = presentation_directive(profile)
        tail = ([f"- {pres_line}."] if pres_line else []) + [COMM_DIRECTIVE_CLOSER]
        context = context + "\n\n" + "\n".join(tail)
    elif directive:
        context = context + "\n\n" + directive if context else directive
    return context


# ---------------------------------------------------------------------------
# The detectors themselves, importable — for trace ingest (every provider)
# ---------------------------------------------------------------------------
#
# WHY A SECOND COPY EXISTS AT ALL. The Claude Stop hook (PROFILE_COMPLIANCE_HOOK
# in claude.py) is a self-contained script by design: it runs under
# /usr/bin/env python3 and imports nothing from okuro. So its detector body is
# a string, and nothing outside Claude Code could run it. Trace ingest
# (okuro.trace.detectors) runs the same detectors over every provider's stored
# replies, and needs them as a function.
#
# THIS IS A TRANSCRIPTION, NOT A REDESIGN. Every rule below is the hook's rule,
# in the hook's order, with the hook's strings (see _HOOK_FENCE_JOIN for the one
# defect both carried until 2026-11-28). Two copies of one rule drift, so the copy is
# pinned twice by tests/trace/test_ingest_detectors.py: a corpus parity test
# runs the real hook script and this function over the same texts, and a hash
# of the hook's detector section fails the moment the hook changes without
# this function changing with it. The class fix — the hook delegating to this
# function, as CODEBASE_INTEL_HOOK already delegates to _codebase_intel — is
# a claude.py change and belongs to the hook-retirement step (WP5).

_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")

_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)

#: What the hook's ``_strip_fences`` joins kept lines with: a newline, so
#: ``section_numbering``'s ``^…`` under re.M sees every line of the reply.
#: Until 2026-11-28 both copies joined with a backslash and an ``n`` (the hook
#: template is a RAW string, so its ``"\\n"`` was two characters): the stripped
#: prose was ONE line and a numbered heading below line 1 was invisible
#: (measured 2026-11-24: "Intro.\n\n## 1. Heading" logged no violation).
#: Fixed in both at once (todo 1c0d5257); ingest is the writer since the hook's
#: retirement (2026-11-24), the hook stays the reference it is pinned to.
_HOOK_FENCE_JOIN = "\n"

#: Escape hatches the hook honours before it logs anything — an escaped reply
#: produces no record at all, clean or not.
_ESCAPE_MARKERS = ("[verbose-ok]", "<no-compliance-check>")


def _is_list_line(line: str) -> bool:
    return bool(_LIST_LINE_RE.match(line))


def _hook_strip_fences(text: str) -> str:
    out: list[str] = []
    fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if not fence:
            out.append(line)
    return _HOOK_FENCE_JOIN.join(out)


def first_nonempty_line(text: str) -> str:
    """The hook's ``first_line``: the first non-blank line, stripped."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def detect_profile_violations(text: str, rules: dict) -> list[str] | None:
    """Run the Stop hook's profile detectors over one reply's text.

    Returns the violation strings (``[]`` for a clean reply), or ``None`` when
    the hook would not have evaluated the reply at all: no text, or an escape
    marker. ``None`` means "write no record", which is what the hook does —
    a clean record would add a turn the hook never counted.

    ``rules`` is the rules cache (``profile-hook-rules.json``) exactly as the
    hook reads it. Nothing here refuses a reply: a stored reply can no longer
    be refused, and the forced-rewrite switch was removed 2026-11-28.
    """
    if not text or not text.strip():
        return None
    if not isinstance(rules, dict) or not rules.get("enabled", True):
        return None
    if any(marker in text for marker in _ESCAPE_MARKERS):
        return None

    violations: list[str] = []
    first_line = first_nonempty_line(text)
    prose_text = _hook_strip_fences(text)

    # Numbered section headings ("## 1. Foo", "### 2) Bar").
    if rules.get("section_numbering") is False:
        if re.search(r"^#{1,6}\s*\d+[\.\)]\s", prose_text, re.M):
            violations.append(
                "section_numbering=false but heading like '## 1.' / '### 2)' detected"
            )

    # IDs in body — the UUID arm only (the bare-hex arm was retired 2026-07-19).
    if rules.get("show_ids") is False:
        if _UUID_RE.search(text):
            violations.append("show_ids=false but UUID present in body")

    # Contiguous list block longer than items_per_level.
    ipl = rules.get("items_per_level")
    if isinstance(ipl, int) and ipl > 0:
        run = max_run = 0
        for line in text.splitlines():
            if _is_list_line(line):
                run += 1
                max_run = max(max_run, run)
            else:
                run = 0
        if max_run > ipl:
            violations.append(
                "items_per_level=" + str(ipl) + " but list block has "
                + str(max_run) + " items"
            )

    # Long prose paragraphs — prose is a property of a LINE (see the hook).
    if rules.get("avoid_long_paragraphs"):
        max_sentences = int(rules.get("max_sentences_per_paragraph", 4))
        min_chars = int(rules.get("long_paragraph_min_chars", 400))
        fence = False
        for para in re.split(r"\n\s*\n", text):
            kept: list[str] = []
            in_list = False
            for line in para.splitlines():
                s = line.strip()
                if s.startswith("```"):
                    fence = not fence
                    in_list = False
                    continue
                if fence or not s:
                    continue
                if _is_list_line(line):
                    in_list = True
                    continue
                if in_list and line[:1] in " \t":
                    continue
                if s[0] in "|#>":
                    continue
                in_list = False
                kept.append(s)
            ps = " ".join(kept).strip()
            if not ps:
                continue
            sentence_count = len(re.findall(r"[.!?](?:\s|$)", ps))
            if sentence_count > max_sentences and len(ps) >= min_chars:
                violations.append(
                    "long_paragraph: " + str(sentence_count)
                    + "-sentence prose paragraph (" + str(len(ps))
                    + " chars; profile prefers tables/bullets)"
                )
                break

    if rules.get("avoid_preamble"):
        if re.match(
            r"(?i)^(sure|certainly|absolutely|of course|happy to|i['’]?d be happy to|"
            r"i can help|let me|great question|good question)\b",
            first_line,
        ):
            violations.append(
                "avoid_preamble=true but response starts with filler/preamble"
            )

    if rules.get("avoid_question_restatement"):
        if re.match(
            r"(?i)^(you asked|you want(?:ed)?|your request|the request|the question)\b",
            first_line,
        ):
            violations.append(
                "avoid_question_restatement=true but response opens by restating the request"
            )

    # Reply volume: PROSE chars, fences and table rows excluded.
    rv_min = int(rules.get("reply_volume_min_chars", 0) or 0)
    if rv_min > 0:
        prose = 0
        in_fence = False
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or s.startswith("|"):
                continue
            prose += len(s)
        if prose >= rv_min:
            violations.append(
                "reply_volume: " + str(prose) + " prose chars (excl. code fences "
                "and table rows; log-only threshold " + str(rv_min) + ")"
            )

    return violations


def read_profile_hook_rules(path: str | None = None) -> dict | None:
    """The rules cache as the hook reads it, or None when absent/unreadable.

    The hook soft-fails on a missing cache (no record at all); a caller that
    gets None must do the same rather than invent rules.
    """
    path = path or _rules_path()
    try:
        with open(path) as f:
            rules = json.load(f)
    except Exception:
        return None
    return rules if isinstance(rules, dict) else None


def write_profile_hook_rules() -> str:
    """Atomically write the compliance-rules cache to ``~/.okuro/profile-hook-rules.json``.

    Hooks no-op when the cache is missing, so a write failure here
    degrades gracefully (advisory absent, no false blocks).
    """
    rules = extract_profile_compliance_rules()
    return atomic_write_json(_rules_path(), rules)


def write_profile_turn_context() -> str:
    """Atomically write concise profile context for per-turn prompt hooks."""
    context = build_profile_turn_context()
    return atomic_write_text(
        _turn_context_path(),
        (context + "\n") if context else "",
    )


__all__ = [
    "COMM_DIRECTIVE_CLOSER",
    "TURN_CONTEXT_HEADING",
    "atomic_write_json",
    "atomic_write_text",
    "build_comm_directive",
    "build_profile_turn_context",
    "build_recent_failure_modes_block",
    "detect_profile_violations",
    "extract_profile_compliance_rules",
    "first_nonempty_line",
    "presentation_directive",
    "read_profile_hook_rules",
    "write_profile_hook_rules",
    "write_profile_turn_context",
]
