# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The Notice — ONE structured shape for every system message okuro
#          sends: headline (the answer, plain words) · action (what to do, or
#          "Nothing to do") · options · details (folded) · severity · audience
#          · dedupe_key · source · link (where a phone tap opens okuro) · why
#          (why it matters to the owner — the fact the phone sentence needs).
#          Validation refuses jargon, raw IDs, pids and unit names in the
#          headline, "urgent" without an action, a link off okuro, and — for
#          the owner — a shell command in the action or an option.
# index:
#   AUDIENCES / SEVERITIES / NOTHING_TO_DO
#   def headline_problems   (what makes a headline cryptic — the shared rule)
#   def command_problems    (what makes text a command — owner text never is)
#   def drop_commands       (details: keep the sentences that are not commands)
#   def has_action          (a real action, not "Nothing to do")
#   class Notice            (validated dataclass; to_dict / from_dict)
# AGENT_HEADER_END -->
"""The Notice: what a system message says, before any channel renders it.

Owner ruling 2026-10-04: nothing cryptic in a system message. Since
2026-11-12 the PHONE words are written by okuro.notify.humanize from these
fields (facts only, checked); every other channel still shows the fields. The rules live here as validation so
a template that breaks them fails its test, and a script calling
``okuro notify`` gets a clear refusal instead of a cryptic push.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Optional

OWNER, AGENT = "owner", "agent"
AUDIENCES = (OWNER, AGENT)

INFO, NORMAL, WARNING, URGENT = "info", "normal", "warning", "urgent"
#: Ordered low → high. ``urgent`` is for real problems only: something is
#: wrong and the owner has to act now (a malware hit, data at risk).
SEVERITIES = (INFO, NORMAL, WARNING, URGENT)

NOTHING_TO_DO = "Nothing to do."

HEADLINE_MAX = 90

#: A path inside okuro: one leading slash (``//host`` is another site), no
#: scheme, no whitespace, short enough for a push payload.
_LINK = re.compile(r"^/(?!/)[^\s\\]{0,300}$")

#: Internal words that must never reach a headline — each has a plain word in
#: :data:`okuro.notify.vocab.VOCAB`.
_JARGON = re.compile(
    r"\b(lease[ds]?|headroom|admissible|tenants?|intruders?|user_programs?|overcommit\w*|"
    r"evict\w*|ledger|blocked_by)\b", re.I)
_RAW = (
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "a raw ID"),
    (re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b", re.I), "a raw ID"),
    (re.compile(r"\bpids?\s*[:=]?\s*\d+", re.I), "a process id"),
    (re.compile(r"[\w@.:-]+\.(service|scope|slice|timer|socket)\b"), "a unit name"),
    (re.compile(r"\bgpu\d\b"), "an internal GPU name (write 'GPU 0')"),
)


#: Shell syntax and commands: the owner reads a notice on his phone, where no
#: command can run (owner ruling 2026-11-01: a notice he cannot act on does not
#: work). A command may live only in an agent-audience notice.
_COMMAND = (
    (re.compile(r"`"), "a backtick (command formatting)"),
    (re.compile(r"\|"), "a pipe"),
    (re.compile(r"(?<![\w/.-])--?[A-Za-z][\w-]*"), "a command-line flag"),
    (re.compile(r"\$[({A-Za-z_]"), "a shell variable"),
    (re.compile(r"\b(?:systemctl|journalctl|sudo|pkill|nvidia-smi|chmod|chown|curl|wget|grep)"
                r"\s+\S"), "a shell command"),
    (re.compile(r"\bkill\s+(?:-\w+\s+)?\d"), "a shell command"),
    (re.compile(r"\b(?:docker\s+(?:run|ps|rm|exec|compose|stop|start|logs|pull)|"
                r"git\s+(?:push|pull|commit|checkout|reset|stash|merge|rebase|clone|status|log|diff)|"
                r"npm\s+(?:run|install|ci)|pip3?\s+install)\b"), "a shell command"),
    (re.compile(r"\bokuro\s+(?:secret|gpu|models?|notify|wt|setup|migrate|doctor|daemon|service|"
                r"deploy|run|distill|repo|cortex)\b"), "an okuro command"),
)
_PATH = re.compile(r"(?:^|[\s(])(?:~/|/home/|/etc/|/var/|\./)\S")


def command_problems(text: str, *, paths: bool = True) -> list[str]:
    """Why ``text`` reads as a command to run (empty list = plain words).
    ``paths``: a file path counts too — true for an action (nothing on a phone
    opens one), false for details, which may name where a log lives."""
    t = str(text or "")
    out = [f"{what} ({m.group(0).strip()!r})" for rx, what in _COMMAND for m in [rx.search(t)] if m]
    if paths:
        m = _PATH.search(t)
        if m:
            out.append(f"a file path ({m.group(0).strip()!r})")
    return out


_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def drop_commands(text: str) -> str:
    """``text`` without the sentences that are commands — for details written
    for a desk (a health alert's detail) before they reach the owner."""
    lines = []
    for line in str(text or "").splitlines():
        if not command_problems(line, paths=False):
            lines.append(line)
            continue
        kept = [s for s in _SENTENCE.split(line) if not command_problems(s, paths=False)]
        if kept:
            lines.append(" ".join(kept))
    return "\n".join(lines).strip()


def has_action(action: str) -> bool:
    """A real action — not the "Nothing to do" family (``Nothing to do.``,
    ``Nothing to do now …``, ``Nothing to do, unless …``)."""
    return not str(action or "").strip().startswith(NOTHING_TO_DO.rstrip("."))


def headline_problems(text: str) -> list[str]:
    """Why ``text`` is not a plain headline (empty list = fine)."""
    t = str(text or "").strip()
    out = []
    if not t:
        out.append("headline is empty")
    if "\n" in t:
        out.append("headline has more than one line")
    if len(t) > HEADLINE_MAX:
        out.append(f"headline is longer than {HEADLINE_MAX} characters")
    m = _JARGON.search(t)
    if m:
        out.append(f"headline uses the internal word {m.group(0)!r}")
    for rx, what in _RAW:
        m = rx.search(t)
        if m:
            out.append(f"headline contains {what} ({m.group(0)!r})")
    return out


@dataclass
class Notice:
    """One system message. Build it with a template (``okuro.notify.templates``)
    or ``okuro notify``; render it with ``okuro.notify.render``."""

    headline: str
    action: str = NOTHING_TO_DO
    audience: str = OWNER
    severity: str = NORMAL
    source: str = "okuro"
    dedupe_key: str = ""
    options: list[str] = field(default_factory=list)
    recommended: Optional[int] = None
    details: str = ""
    #: Same key again within this window → not sent again (unless the
    #: headline changed or the severity went up).
    repeat_after_s: float = 3600.0
    #: A test or diagnostic post: never reaches an owner topic or the desktop
    #: (okuro.notify routes it to the test topic).
    test: bool = False
    #: Where a tap on the phone notification opens okuro: a path inside okuro
    #: ("/system/health"), never another site. Empty = okuro's start page.
    link: str = ""
    #: Why this matters to the owner, in plain words ("those repos stop getting
    #: new code"). The fact okuro.notify.humanize turns into the second half of
    #: the phone sentence — the writer may not invent it, so the source says it.
    why: str = ""

    def __post_init__(self) -> None:
        self.headline = str(self.headline or "").strip()
        self.action = str(self.action or "").strip() or NOTHING_TO_DO
        self.details = str(self.details or "").strip()
        self.why = " ".join(str(self.why or "").split())
        self.link = str(self.link or "").strip()
        if self.link and not _LINK.match(self.link):
            raise ValueError(f"link must be a path inside okuro (starts with one '/'), not {self.link!r}")
        self.options = [str(o).strip() for o in (self.options or []) if str(o).strip()]
        if self.audience not in AUDIENCES:
            raise ValueError(f"audience must be one of {AUDIENCES}, not {self.audience!r}")
        if self.severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}, not {self.severity!r}")
        problems = headline_problems(self.headline)
        if problems:
            raise ValueError("not a plain headline: " + "; ".join(problems)
                             + f" — {self.headline!r}")
        if self.severity == URGENT and self.action == NOTHING_TO_DO:
            raise ValueError("an urgent notice needs an action — with nothing to do it is not urgent")
        if self.audience == OWNER:
            for where, text in ([("action", self.action), ("why", self.why)]
                                + [("option", o) for o in self.options]):
                problems = command_problems(text)
                if problems:
                    raise ValueError(f"the owner's {where} names a command — "
                                     + "; ".join(problems) + " — say where in okuro to act "
                                     f"instead (a command may only go to agents): {text!r}")
        if self.recommended is not None and not 0 <= int(self.recommended) < len(self.options):
            raise ValueError("recommended must index into options")
        if not self.dedupe_key:
            self.dedupe_key = f"{self.source}:{self.headline}"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Notice":
        keys = cls.__dataclass_fields__.keys()
        return cls(**{k: v for k, v in (data or {}).items() if k in keys})


__all__ = ["AGENT", "AUDIENCES", "HEADLINE_MAX", "INFO", "NORMAL", "NOTHING_TO_DO", "Notice",
           "OWNER", "SEVERITIES", "URGENT", "WARNING", "command_problems", "drop_commands",
           "has_action", "headline_problems"]
