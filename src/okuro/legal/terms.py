# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The terms of use okuro ships (terms.txt) and the record of the user
#   accepting them (~/.okuro/legal/terms-acceptance.jsonl). Read by the CLI
#   gate (cli/cmd_terms.py), the installers via `okuro terms`, and GET /api/terms.
# index:
#   class Terms | def parse | def current
#   def acceptance_log | def accepted | def is_accepted | def record
#   def env_preaccepted | def is_accept_answer | def status
# AGENT_HEADER_END -->
"""The terms of use, and whether this user accepted the current version.

THE OWNER DECISION THIS IMPLEMENTS (2026-10-12). okuro takes no
responsibility for what users or their AI agents do on their machine; use is
at the user's own risk, and explicit terms must be accepted at install. Agent
power and user convenience come first, so this module RESTRICTS NOTHING an
agent can do. It only records consent, and the install, update and first-run
paths refuse to proceed without it.

THE TEXT IS DATA. ``terms.txt`` beside this file is the one home of the
wording AND of its version: the ``Version:`` and ``Effective:`` header lines
are read here and by ``scripts/terms-gate.sh``, so a version bump is one edit
to one file. The text is a draft pending review by a Swiss lawyer.

THE RECORD IS APPEND-ONLY. Every acceptance is one JSON line in
``<okuro home>/legal/terms-acceptance.jsonl`` — version, effective date, the
SHA-256 of the exact text shown, UTC time, OS user, and the path it came
through. The newest line is the one that counts; older lines stay as history.
Nothing here is ever sent anywhere.

A NEW VERSION ASKS AGAIN. Acceptance is per version string, compared for
equality. A wording fix that does not bump ``Version:`` does not re-ask; the
recorded hash still shows which text was on screen.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from okuro.db.engine import okuro_home

TERMS_FILE = Path(__file__).with_name("terms.txt")

#: Non-interactive acceptance for every entry point (installers, `okuro init`,
#: the first-run launch). Same spelling the installers' --accept-terms sets.
ACCEPT_ENV = "OKURO_ACCEPT_TERMS"

#: What the user types. Compared case- and whitespace-insensitively.
ACCEPT_PHRASE = "I accept"

#: How many leading lines may hold the header fields.
_HEADER_LINES = 10


@dataclass(frozen=True)
class Terms:
    version: str
    effective: str
    text: str
    sha256: str


def parse(text: str) -> Terms:
    """Read the ``Version:`` / ``Effective:`` header out of a terms text."""
    fields: dict[str, str] = {}
    for line in text.splitlines()[:_HEADER_LINES]:
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("Version", "Effective"):
            fields.setdefault(key.strip(), value.strip())
    missing = [k for k in ("Version", "Effective") if not fields.get(k)]
    if missing:
        raise ValueError(f"terms text has no {' / '.join(missing)} header line")
    return Terms(
        version=fields["Version"],
        effective=fields["Effective"],
        text=text,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def current() -> Terms:
    """The terms this checkout ships."""
    return parse(TERMS_FILE.read_text(encoding="utf-8"))


def acceptance_log() -> Path:
    return okuro_home() / "legal" / "terms-acceptance.jsonl"


def accepted() -> dict | None:
    """The newest acceptance record, or None when there is none.

    An unreadable line is skipped rather than fatal: a torn write must not
    make every earlier acceptance disappear.
    """
    path = acceptance_log()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("version"):
            return rec
    return None


def is_accepted(version: str | None = None) -> bool:
    """True when the newest record accepted ``version`` (default: current)."""
    rec = accepted()
    if rec is None:
        return False
    return rec.get("version") == (version or current().version)


def _os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # no passwd entry, no LOGNAME — record that honestly
        return "unknown"


def record(via: str, *, method: str = "interactive", version: str | None = None) -> dict:
    """Append one acceptance of the CURRENT terms and return it.

    ``version`` guards the installers: they show the text, collect the answer,
    and record it later from the installed CLI. Passing the version they
    showed makes a mismatch an error instead of a record of text nobody saw.
    """
    terms = current()
    if version is not None and version != terms.version:
        raise ValueError(
            f"terms version {version!r} was shown, but this okuro ships version "
            f"{terms.version!r} — nothing was recorded"
        )
    rec = {
        "version": terms.version,
        "effective": terms.effective,
        "sha256": terms.sha256,
        "accepted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "by": _os_user(),
        "via": via,
        "method": method,
    }
    path = acceptance_log()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return rec


def env_preaccepted() -> bool:
    return os.environ.get(ACCEPT_ENV, "").strip().lower() in ("1", "true", "yes")


def is_accept_answer(answer: str | None) -> bool:
    return " ".join((answer or "").split()).lower() == ACCEPT_PHRASE.lower()


def status() -> dict:
    """Everything a surface needs: the text, its version, and the record."""
    terms = current()
    rec = accepted()
    return {
        "version": terms.version,
        "effective": terms.effective,
        "text": terms.text,
        "accepted": rec,
        "current": bool(rec and rec.get("version") == terms.version),
    }
