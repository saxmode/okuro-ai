# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Notices from root jobs (rkhunter, ClamAV — a root-side
#          tm_notice) reach the owner through okuro: root writes each notice
#          to its own spool (/var/spool/tm-notice, world-readable); okuro reads
#          it AS THE OWNER and hands it to okuro.notify.owner — one item, one
#          humanized push when it needs him. Read-only on the spool: a ledger
#          under OKURO_HOME remembers what was taken.
# index: SPOOL_DIR / def spool_dir / def to_notice / class Ledger / def collect
# AGENT_HEADER_END -->
"""The root → okuro handover for security notices.

Owner ruling 2026-11-12: only okuro talks to the owner. Root jobs cannot run
okuro (no session bus for its keyring, and root must never run code the owner
can write), so they spool a JSON notice and okuro picks it up from the owner's
side every minute (okuro.notify.owner.flush). No privilege crosses: root writes
only in its own directory, okuro only reads.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Optional

from .notice import NOTHING_TO_DO, OWNER, Notice, command_problems

log = logging.getLogger("okuro.notify.spool")

SPOOL_DIR = "/var/spool/tm-notice"
#: Where a security item's tap opens okuro: its own row in the Inbox.
INBOX_LINK = "/start/inbox?kind=notice"
_FIELDS = ("headline", "action", "severity", "source", "dedupe_key", "details", "why",
           "options", "recommended", "repeat_after_s", "link")


def spool_dir() -> Path:
    return Path(os.environ.get("OKURO_NOTICE_SPOOL") or SPOOL_DIR)


def to_notice(raw: dict) -> Notice:
    """A spooled notice as an OWNER notice. A text okuro would refuse (an old
    notice still naming a command) keeps its words in the details and gets an
    okuro action instead — a security notice is never dropped for its wording."""
    data = {k: raw[k] for k in _FIELDS if k in raw and raw[k] not in (None, "")}
    data.update(audience=OWNER, test=False)
    data.setdefault("link", INBOX_LINK)
    for key in ("action", "why"):
        if data.get(key) and command_problems(str(data[key])):
            data["details"] = (f"{data[key]}\n" + str(data.get("details") or "")).strip()
            data[key] = ("Ask an agent in okuro to handle it." if key == "action" else "")
    if data.get("options") and any(command_problems(str(o)) for o in data["options"]):
        data["options"] = []
    try:
        return Notice.from_dict(data)
    except ValueError:
        head = str(data.get("source") or "A security check")
        return Notice(headline=f"{head} reported something to look at"[:90],
                      action=data.get("action") or NOTHING_TO_DO,
                      severity=data.get("severity") or "warning", source=head,
                      dedupe_key=str(data.get("dedupe_key") or head), link=INBOX_LINK,
                      details=f"{raw.get('headline', '')}\n{data.get('details', '')}".strip())


class Ledger:
    """File names already taken (``OKURO_HOME/notify/spool-seen.json``)."""

    def __init__(self, path: Optional[Path] = None):
        if path is None:
            from okuro.db.engine import okuro_home

            path = okuro_home() / "notify" / "spool-seen.json"
        self.path = Path(path)

    def read(self) -> set[str]:
        try:
            return set(json.loads(self.path.read_text() or "[]"))
        except (OSError, ValueError, TypeError):
            return set()

    def write(self, names: set[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(sorted(names)))
        tmp.replace(self.path)


def collect(*, directory: Optional[Path] = None, ledger: Optional[Ledger] = None,
            deliver=None) -> list[dict]:
    """Take every new spooled notice once: ``deliver(notice)`` (default
    okuro.notify.owner.notify_owner). Returns ``{file, event|error}`` rows.
    Names no longer in the spool (root pruned them) leave the ledger."""
    if directory is None and os.environ.get("PYTEST_CURRENT_TEST") \
            and not os.environ.get("OKURO_NOTICE_SPOOL"):
        return []            # a test never takes the real spool's notices
    d = directory or spool_dir()
    try:
        names = sorted(p.name for p in d.iterdir()
                       if p.suffix == ".json" and not p.name.startswith(".") and not p.is_symlink())
    except OSError:
        return []
    led = ledger or Ledger()
    seen = led.read()
    new = [n for n in names if n not in seen]
    if not new and seen <= set(names):
        return []
    if deliver is None:
        from .owner import notify_owner as deliver
    out = []
    for name in new:
        try:
            raw = json.loads((d / name).read_text(encoding="utf-8"))
            res = deliver(to_notice(raw if isinstance(raw, dict) else {}))
            out.append({"file": name, "event": (res or {}).get("event")})
        except (OSError, ValueError, TypeError) as exc:
            log.warning("spooled notice %s unreadable: %s", name, exc)
            out.append({"file": name, "error": str(exc)[:200]})
        seen.add(name)
    with contextlib.suppress(OSError):
        led.write(seen & set(names))
    return out


__all__ = ["INBOX_LINK", "Ledger", "SPOOL_DIR", "collect", "spool_dir", "to_notice"]
