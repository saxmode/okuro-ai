# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The push-audit protocol, enforced instead of remembered.
# index:
#   imports
#   class ProtocolError
#   _VERDICT / _VERDICT_WORDS
#   def token_list_age_hours / def token_list_entries / def crm_tokens
#   def verdicts / def audit_artifact_for
#   def assert_protocol
# AGENT_HEADER_END -->
"""The push-audit protocol, enforced instead of remembered.

The protocol has existed since 2026-08-09 and lived only as a memory row.
A memory is read by an agent that then executes it from recollection, and
on 2026-09-19 the 3.1.1 release lost exactly the two steps that cost
something to perform:

  * the audit verdict reached an artifact AFTER the push instead of before,
    so no independent reader could have objected while objecting was still
    possible;
  * the three-layer token scan ran against a hand-typed list of terms
    instead of the generated one, so it tested the author's memory of what
    is sensitive rather than the store's answer.

Neither had a content consequence — the re-run found nothing — and that is
the point. A rule whose violation is invisible when the tree happens to be
clean will be violated again, and the next tree need not be clean.

BOTH ARE MACHINE-CHECKABLE, which is why they are here and not in a longer
memory. `release_commit` calls :func:`assert_protocol` before it touches the
worktree, so every caller crosses the same seam — the CLI, a future script,
an agent driving the package directly.

FAIL-CLOSED, deliberately, and the same way `gates.content` already is: a
check that cannot run is a finding, not a pass. An unreachable artifact
store means nobody can show the audit exists, and "nobody can show it" is
the condition this refuses on.

NO ENVIRONMENT OVERRIDE. `--no-smoke` exists on `export` because a skipped
smoke is still visible in the verdict and `commit` refuses such a verdict.
There is no equivalent here: an override would be indistinguishable from
the omission it excuses, which is the failure mode itself.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

#: How stale the generated token list may be when a release commit is written.
#: A day is the window in which a release is staged, gated and committed; a
#: list older than that describes a store that has since moved. Not a config
#: key on purpose — the number is part of the rule, and a tunable one invites
#: the tuning that empties it.
MAX_TOKEN_AGE_HOURS: float = 24.0

#: The line an audit artifact must carry to be an audit OF a given export.
#: Named after the line `publish.release_commit` writes into the commit
#: message, so the artifact and the commit name the same object and a reader
#: can join them without a convention to remember.
#:
#: THE COLON IS OPTIONAL, and that is a measurement rather than a courtesy:
#: the first audit written against this rule read "…, Source-sha 35413a2995da,
#: Eltern 3.1.0" inside a prose sentence, and a colon-strict pattern refused a
#: document that plainly named its export. A rule that fails on the honest
#: case teaches people to satisfy the pattern instead of writing the audit.
#: The load-bearing part is the phrase plus the sha, not the punctuation.
_SOURCE_SHA_LINE = re.compile(r"Source-sha[:\s]\s*([0-9a-f]{7,40})", re.I)

#: How many recent reports to open looking for the audit. The audit is written
#: minutes before the commit, so the answer is always in the newest handful;
#: the bound exists so a missing artifact costs a bounded read, not a scan of
#: the whole store.
_SEARCH_DEPTH = 40

#: A verdict an audit STATES: the word ``verdict`` (``Verdict:``,
#: ``Push-audit-verdict:``, ``## Verdict`` over a paragraph, ``**Verdict:**``)
#: then, after at most eight non-letters, one of :data:`_VERDICT_WORDS`.
#: Measured 2026-11-25 (audit e46e16aa, S1): any report naming the sha was
#: accepted — a "VERDICT: FAIL — do NOT push" report and an unrelated freeze
#: note both passed. Now the newest audit's verdict decides, and only PASS
#: lets a release commit be written.
_VERDICT = re.compile(r"\bverdict\b[^A-Za-z]{0,8}(no[- ]go|[A-Za-z]+)", re.I)

#: The words that make a ``verdict`` mention a verdict. Anything else after
#: the word is prose ("the verdict is …") and states nothing.
_VERDICT_WORDS = frozenset({
    "PASS", "FAIL", "FAILED", "CONDITIONAL", "BLOCK", "BLOCKED", "BLOCKER", "HOLD",
    "NO-GO", "REFUSE", "REFUSED", "REJECT", "REJECTED", "PARTIAL", "WARN", "PENDING",
})


class ProtocolError(RuntimeError):
    """A push-audit protocol step is missing. Carries the remedy in its text."""


def token_list_age_hours(home: Path | None = None) -> float | None:
    """Hours since the generated token list was last refreshed.

    ``None`` when the list does not exist at all — a different failure from
    a stale one, and the caller says so differently.
    """
    tokens = _token_list(home)
    if not tokens.is_file():
        return None
    age = datetime.now(timezone.utc).timestamp() - tokens.stat().st_mtime
    return age / 3600.0


def _token_list(home: Path | None) -> Path:
    from okuro.db.engine import okuro_home

    return (Path(home) if home else okuro_home()) / "guard" / "tokens.txt"


def token_list_entries(home: Path | None = None) -> list[str]:
    """The tokens the generated list holds — comments and blank lines are not
    tokens. A file that exists but holds none tests as little as no file:
    measured 2026-11-25 (audit e46e16aa, S1), an EMPTY tokens.txt touched a
    minute earlier passed the mtime-only check."""
    path = _token_list(home)
    if not path.is_file():
        return []
    entries = (raw.split("#", 1)[0].strip().lower() for raw in path.read_text(encoding="utf-8").splitlines())
    return [e for e in entries if e]


def crm_tokens() -> list[str]:
    """What the CRM yields NOW (okuro.cli.guard_content.generate_tokens) — the
    list the written one must hold. Module-level so tests can stand in."""
    from okuro.cli.guard_content import generate_tokens

    return generate_tokens()


def verdicts(body: str) -> list[str]:
    """Every verdict ``body`` states, upper-cased, in order (``NO-GO`` for
    either spelling)."""
    out = []
    for m in _VERDICT.finditer(body or ""):
        word = re.sub(r"[\s-]+", "-", m.group(1).upper())
        if word in _VERDICT_WORDS:
            out.append(word)
    return out


def audit_artifact_for(source_sha: str, *, depth: int = _SEARCH_DEPTH) -> dict | None:
    """The newest current report whose body names this ``Source-sha`` AND
    states a verdict (:func:`verdicts`), or ``None``.

    A report naming the sha with no verdict at all — a freeze note, a run
    log — is not an audit and is passed over. A superseded version is not
    read: what replaced it speaks for it. Whether the verdict found is PASS
    is :func:`assert_protocol`'s decision, not this lookup's — so a newer
    FAIL is found, and refuses, before an older PASS can be.

    Matches on the PREFIX both ways: the commit records twelve characters
    where a scan may have written the full forty, and refusing over a
    truncation would teach people to paste the long form rather than to
    write the audit.
    """
    from okuro.sense.artifacts import artifact_get, artifact_list

    wanted = source_sha.strip().lower()
    if not wanted:
        return None
    for row in artifact_list(kind="report", limit=depth, include_superseded=False):
        full = artifact_get(row["id"], include_body=True) or {}
        body = full.get("body") or ""
        for found in _SOURCE_SHA_LINE.findall(body):
            found = found.lower()
            if (found.startswith(wanted) or wanted.startswith(found)) and verdicts(body):
                return full
    return None


def assert_protocol(source_sha: str, *, home: Path | None = None) -> None:
    """Refuse unless both machine-checkable protocol steps were performed:

    * the generated token list exists, is under a day old, holds at least
      one token, and holds every token the CRM yields now;
    * the newest finished audit report naming ``Source-sha`` states a
      verdict, and every verdict it states is PASS.

    Raises :class:`ProtocolError` naming the exact command that fixes it.
    Silent on success — a gate that congratulates itself is noise in a log
    that already prints nine ticks.
    """
    age = token_list_age_hours(home)
    if age is None:
        raise ProtocolError(
            "no generated token list — the content scan would test nothing. "
            "Run: python -m okuro.cli.guard_content refresh"
        )
    if age > MAX_TOKEN_AGE_HOURS:
        raise ProtocolError(
            f"the generated token list is {age:.0f}h old (limit "
            f"{MAX_TOKEN_AGE_HOURS:.0f}h) — it describes a store that has "
            "since moved. Run: python -m okuro.cli.guard_content refresh"
        )
    listed = token_list_entries(home)
    if not listed:
        raise ProtocolError(
            "the generated token list holds no token — the content scan would "
            "test nothing. Run: python -m okuro.cli.guard_content refresh"
        )
    try:
        expected = crm_tokens()
    except Exception as exc:  # CRM unreadable — fail closed
        raise ProtocolError(
            f"cannot read the CRM to hold the token list against it ({exc}). "
            "A check that cannot run is a finding, not a pass."
        ) from exc
    missing = set(expected) - set(listed)
    if missing:
        raise ProtocolError(
            f"the token list holds {len(listed)} token(s) but the CRM yields "
            f"{len(expected)} — {len(missing)} are not in it, so it describes a "
            "store that has since moved. Run: python -m okuro.cli.guard_content refresh"
        )

    try:
        audit = audit_artifact_for(source_sha)
    except Exception as exc:  # store unreachable — fail closed, like gates.content
        raise ProtocolError(
            f"cannot read the artifact store to verify the push audit ({exc}). "
            "A check that cannot run is a finding, not a pass."
        ) from exc

    if audit is None:
        raise ProtocolError(
            f"no push-audit artifact names Source-sha {source_sha[:12]} and states "
            "a verdict. The protocol puts the verdict in front of an independent "
            "reader BEFORE the commit, not after the push. Write it with "
            "artifact_write(kind='report', ...) and include the lines "
            f"'Source-sha: {source_sha[:12]}' and 'Verdict: PASS' in the body."
        )
    if (audit.get("status") or "final") != "final":
        raise ProtocolError(
            f"the newest push audit naming Source-sha {source_sha[:12]} "
            f"({str(audit.get('id'))[:8]}) is unfinished (status {audit.get('status')}) — "
            "an audit still being written has not decided anything."
        )
    stated = verdicts(audit.get("body") or "")
    if any(v != "PASS" for v in stated):
        raise ProtocolError(
            f"the newest push audit naming Source-sha {source_sha[:12]} "
            f"({str(audit.get('id'))[:8]}) states {', '.join(dict.fromkeys(stated))} — "
            "only an audit whose every verdict is PASS lets a release commit be "
            "written. Fix what it found and have it re-audited."
        )
