# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Quote check — is an owner_quote really in the owner's own messages
#   of the conversation where it was recorded? Marks quote_status found /
#   not_found / unchecked on memories, artifacts and thoughts (migration 291).
# index: constants | def quoted_words | def matches | def check_row | def run
# AGENT_HEADER_END -->
"""An owner_decision's proof is his verbatim words — so they are checked.

Owner decision 2026-11-28, option A: the writing agent types the quote in, and
until now nothing compared it with what he actually said. This pass reads the
human turns of the quote's conversation (the okuro session that recorded it ->
sessions.provider_session_id -> the trace store's input-side turns, author
``human`` only) and looks for his words there.

  found      his words are in one of his own messages
  not_found  the transcript covers the time of the write and they are not
  unchecked  everything else: the transcript is not ingested that far yet, or
             okuro does not know the conversation (Codex/Gemini under the
             relay forward no conversation id). Honest "not yet known".

Every reader prints the result through okuro.sense.provenance.label. The
daemon runs ``run`` every 15 minutes, after the 10-minute trace ingest.
"""

from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

#: (table, id column, timestamp column) of every store that carries quotes.
TABLES = (("agent_memory", "id", "created_at"),
          ("artifacts", "id", "created_at"),
          ("thoughts", "id", "created_at"))

_QUOTE_PAIRS = (('"', '"'), ("“", "”"), ("«", "»"), ("„", "“"))
_WORD = re.compile(r"[\w']+", re.UNICODE)
#: Below this many words a quote must appear verbatim (after normalising);
#: from here on, this share of its words in one message counts as found —
#: an agent's copy may differ from the message in punctuation or a filler word.
_MIN_WORDS_FOR_OVERLAP = 4
_OVERLAP = 0.85


def quoted_words(owner_quote: str | None) -> str:
    """The owner's own words inside an owner_quote.

    Convention: '"<his words>" — <where/when>'. The first quoted span wins;
    without quote marks, the text before the first ' — ' (or the whole).
    """
    q = (owner_quote or "").strip()
    for left, right in _QUOTE_PAIRS:
        i = q.find(left)
        if i >= 0:
            j = q.find(right, i + 1)
            if j > i + 1:
                return q[i + 1:j].strip()
    return q.split(" — ", 1)[0].strip()


def _tokens(text: str) -> list[str]:
    return [t.lower() for t in _WORD.findall(text or "")]


def matches(words: str, message: str) -> bool:
    """Whether ``words`` are in ``message`` — verbatim for a short quote, by
    word overlap for a longer one."""
    w = _tokens(words)
    m = _tokens(message)
    if not w or not m:
        return False
    if " ".join(w) in " ".join(m):
        return True
    if len(w) < _MIN_WORDS_FOR_OVERLAP:
        return False
    have = set(m)
    return sum(1 for t in w if t in have) / len(w) >= _OVERLAP


def _iso(ts: str | None) -> str:
    """A comparable 'YYYY-MM-DDTHH:MM:SS' for SQLite and ISO timestamps."""
    return (ts or "").replace(" ", "T")[:19]


def _conversation(db, session_id: str | None) -> str | None:
    if not session_id:
        return None
    row = db.fetchone("SELECT provider_session_id FROM sessions WHERE session_id = ?",
                      (session_id,))
    return (row["provider_session_id"] if row else None) or None


def check_row(db, owner_quote: str | None, quote_session_id: str | None,
              written_at: str | None, *, turns_of=None) -> str:
    """found / not_found / unchecked for one quote (see the module docstring)."""
    words = quoted_words(owner_quote)
    if not words:
        return "unchecked"
    conversation = _conversation(db, quote_session_id)
    if not conversation:
        return "unchecked"
    if turns_of is None:
        from okuro.sense.interaction.turns import iter_session_turns as turns_of
    turns = [t for t in turns_of(conversation) if t.get("author") == "human"]
    if any(matches(words, t.get("text") or "") for t in turns):
        return "found"
    # Not found is only a verdict once the transcript reaches past the write;
    # before that his message may simply not be ingested yet.
    latest = max((_iso(t.get("ts")) for t in turns_of(conversation)), default="")
    if latest and latest >= _iso(written_at):
        return "not_found"
    return "unchecked"


def run(limit: int = 200, *, turns_of=None) -> dict:
    """Check every unchecked quote. Returns counts per table and outcome."""
    from okuro.db import get_db

    db = get_db()
    out: dict = {}
    for table, id_col, ts_col in TABLES:
        counts = {"found": 0, "not_found": 0, "unchecked": 0}
        try:
            rows = db.fetchall(
                f"SELECT {id_col} AS id, owner_quote, quote_session_id, {ts_col} AS written_at "
                f"FROM {table} WHERE quote_status = 'unchecked' "
                f"AND owner_quote IS NOT NULL AND owner_quote != '' LIMIT ?",
                (int(limit),))
        except Exception as exc:  # noqa: BLE001 — store without migration 291
            log.debug("quote_check: %s unreadable: %s", table, exc)
            continue
        for r in rows:
            status = check_row(db, r["owner_quote"], r["quote_session_id"],
                               r["written_at"], turns_of=turns_of)
            counts[status] += 1
            if status != "unchecked":
                db.execute(f"UPDATE {table} SET quote_status = ? WHERE {id_col} = ?",
                           (status, r["id"]))
        db.conn.commit()
        out[table] = counts
    return out
