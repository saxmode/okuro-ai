# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE one reader of what format a run was ASKED for, in plain words:
#          "9 seconds", "9 seconds · 3 hops". Every page that shows a test or
#          verdict result (the Recipe compare view, the onboarding verdict card,
#          the review aid, a Made item) shows this label as the server gives it
#          and never builds one (model shelf M4a's single-source rule). It reads
#          only records: the run's ``user_params`` (the knobs of the Module's own
#          formats, as asked — make.format_params says which knobs those are and
#          make.format_word says the words) and, for a chained clip, the hop
#          count the Recipe's driver wrote into its own notes. Nothing is
#          written, nothing is guessed: a run that recorded no format and no hop
#          count has no label (None).
# index: HOPS | JOIN | values_label | hops_label | label
# AGENT_HEADER_END -->
"""What a run was asked for, in words.

A Recipe's driver may say how many hops it chained in its run notes
(``meta.run.driver.pre.notes``, free text a driver writes for the person who
reads the run: "3 hop(s) of 49 frames, …"). okuro reads that ONE sentence shape
(:data:`HOPS`) and nothing else from the notes; a driver that words it
differently simply has no hop count here — it is never inferred from the
seconds.
"""

from __future__ import annotations

import re
from typing import Any, Optional

#: A driver note that opens with its hop count: "3 hop(s) of 49 frames …",
#: "1 hop …", "6 hops …".
HOPS = re.compile(r"^\s*(\d+)\s+hops?\b", re.IGNORECASE)
#: Between the parts of a label.
JOIN = " · "


def values_label(values: Any, module_row: Optional[dict]) -> Optional[str]:
    """The Module's format knobs of ``values`` (``{knob: value}`` — a run's
    ``user_params``, a test item's ``format``) in words, in the Module row's
    order: "9 seconds". A knob the row does not name a format, or that has no
    value, is left out; None when nothing is left or the Module is unknown."""
    if not isinstance(values, dict) or not values or not module_row:
        return None
    from okuro.media.make import format_params, format_word

    params = format_params(module_row)
    parts = [format_word(name, values[name], spec, params=params)
             for name, spec in params.items() if values.get(name) not in (None, "")]
    return JOIN.join(parts) or None


def hops_label(run: Any) -> Optional[str]:
    """"3 hops" from the hop count the run's driver wrote into its notes
    (``run.driver.pre.notes``), None when it wrote none."""
    driver = run.get("driver") if isinstance(run, dict) else None
    pre = driver.get("pre") if isinstance(driver, dict) else None
    notes = pre.get("notes") if isinstance(pre, dict) else None
    for note in notes if isinstance(notes, list) else ():
        found = HOPS.match(note) if isinstance(note, str) else None
        if found:
            n = int(found.group(1))
            return f"{n} hop{'' if n == 1 else 's'}"
    return None


def label(run: Any, module_row: Optional[dict] = None) -> Optional[str]:
    """What this run (``meta.run``) was asked for: its Module's format values
    (``run.user_params``) then its hop count — "9 seconds · 3 hops". None when
    the record names neither: a result made at the Recipe's own default."""
    if not isinstance(run, dict):
        return None
    parts = [values_label(run.get("user_params"), module_row), hops_label(run)]
    return JOIN.join(p for p in parts if p) or None


__all__ = ["HOPS", "JOIN", "hops_label", "label", "values_label"]
