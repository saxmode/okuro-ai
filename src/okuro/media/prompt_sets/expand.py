# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Prompt → the exact prompts that will run (plan 98062cf7 §2 "How the
#          rules choose"; owner decisions ef96f7e6 Q1, 3abefaa2 Q6). Pure: no
#          database, no Module, no clock. count == len(rows), always.
# index:
#   MAX_ROWS          the most prompts one expansion writes
#   class TooManyPrompts  the Prompt would write more than MAX_ROWS
#   class Expansion   rows + per-set factors + nominal/excluded + cross/pair + notes
#   def expand        (Prompt, {list id: items}) -> Expansion
#   def join_together the words of a "together" pick (the study's join)
# AGENT_HEADER_END -->
"""Expand a Prompt into the exact rows that will run.

How the rules choose (the study's ``expand()``, index.html:329-352, plus the
owner's answers):

1. "every" sets multiply each other: one *combination* per item tuple, the
   first set in the words outermost.
2. Random sets are drawn ONCE per combination of the every-sets (Q1): an
   owl's one random scene is shared by its three style rows. "N random, each
   its own" multiplies inside that combination; two such sets cross.
3. Inside a combination the sets are read in this order: fixed, then the
   one-row random sets ("one random", "together") in word order, then the
   multi-row random sets ("N random, each its own", n > 1) in word order. So a
   one-row pick is "already in that prompt" for every row of the combination,
   whatever the word order.
4. Weights change random picks only ("every" and "fixed" ignore them).
5. Exclusions ("never X with Y"): a combination or row that holds both is not
   written; a random pick skips any item excluded by what is already in that
   prompt. Fewer items left than asked → the notes say "k of n left"; none
   left → that prompt is dropped and the notes say so. Empty never means all:
   an empty or missing list writes nothing.
6. The same pick seed always gives the same picks. Each combination uses a
   FIXED share of the pick stream (min(n, list size) draws per random set),
   whether or not an exclusion removed it or shrank a pool — so an exclusion
   changes only the prompts it touches, never another combination's picks.
   Without exclusions, and with the one-row sets before the multi-row set in
   the words (the study's presets), this is exactly the study's stream. Where
   the study's code differs — a one-row set after a multi-row set, or two
   multi-row sets — it re-draws per row; the owner's Q1 rule (once per
   combination) wins here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence, Union

from okuro.media.prompt_sets.model import Prompt, SetSpec, set_order
from okuro.media.prompt_sets.rng import Mulberry32

#: The most prompts one expansion writes. A guard against a Prompt whose
#: every-sets multiply into millions of rows, not an ask-first threshold
#: (every run asks first, owner decision 11a7699f).
MAX_ROWS = 10_000

Value = Union[str, list]


class TooManyPrompts(ValueError):
    """The Prompt would write more than ``MAX_ROWS`` prompts."""

    def __init__(self, nominal: int, limit: int, factors: list[dict]) -> None:
        super().__init__(f"this Prompt writes {nominal} prompts; the most is {limit}")
        self.nominal = nominal
        self.limit = limit
        self.factors = factors

    def detail(self) -> dict:
        return {"message": str(self), "nominal": self.nominal, "max": self.limit,
                "factors": self.factors}


@dataclass
class Expansion:
    """The exact rows a Prompt writes, and the numbers the count bar shows."""

    pick_seed: int
    rows: list[dict] = field(default_factory=list)
    factors: list[dict] = field(default_factory=list)
    nominal: int = 0
    cross: int = 1
    pair: int = 0
    notes: list[dict] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.rows)

    @property
    def excluded(self) -> int:
        return self.nominal - self.count

    def to_dict(self) -> dict:
        return {"count": self.count, "nominal": self.nominal, "excluded": self.excluded,
                "factors": self.factors, "cross": self.cross, "pair": self.pair,
                "pick_seed": self.pick_seed, "rows": self.rows, "notes": self.notes}


def join_together(picks: Sequence[str]) -> str:
    """The words of a "together" pick — the study's join (index.html:343)."""
    if len(picks) <= 1:
        return picks[0] if picks else ""
    return ", ".join(picks[:-1]) + " and " + picks[-1]


def _unique(items: Sequence[str]) -> list[str]:
    seen: dict[str, None] = {}
    for it in items:
        seen.setdefault(it, None)
    return list(seen)


def _holds(value: Optional[Value], item: str) -> bool:
    return value == item or (isinstance(value, list) and item in value)


def _items_of(value: Value) -> list[str]:
    return list(value) if isinstance(value, list) else [value]


class _Rules:
    """The exclusion pairs, both ways round: (set, item) → [(set, item) …]."""

    def __init__(self, prompt: Prompt) -> None:
        self.never: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for ex in prompt.exclusions:
            self.never.setdefault((ex.set, ex.item), []).append((ex.with_set, ex.with_item))
            self.never.setdefault((ex.with_set, ex.with_item), []).append((ex.set, ex.item))

    def clash(self, set_id: str, item: str, row: Mapping[str, Value]
              ) -> Optional[tuple[str, str]]:
        """The (set, item) already in ``row`` that ``item`` of ``set_id`` may never meet."""
        for other_set, other_item in self.never.get((set_id, item), ()):
            if _holds(row.get(other_set), other_item):
                return other_set, other_item
        return None

    def violation(self, row: Mapping[str, Value], among: Sequence[str]
                  ) -> Optional[tuple[str, str, str, str]]:
        """The first excluded pair held by ``row`` between sets of ``among``."""
        if not self.never:
            return None
        for set_id in among:
            for item in _items_of(row[set_id]):
                hit = self.clash(set_id, item, {k: row[k] for k in among if k != set_id})
                if hit:
                    return set_id, item, hit[0], hit[1]
        return None


def _pick(r: Mulberry32, pool: list[str], weights: Mapping[str, float], k: int) -> list[str]:
    """``k`` different items of ``pool``, one draw each, weighted; ``pool`` is consumed.

    Equal weights take the study's index (``floor(r() * len)``), so a Prompt
    without weights draws exactly the study's items.
    """
    out = []
    for _ in range(k):
        ws = [float(weights.get(it, 1.0)) for it in pool]
        if len(set(ws)) <= 1:
            j = int(r() * len(pool))
        else:
            u = r() * sum(ws)
            acc, j = 0.0, len(pool) - 1
            for i, w in enumerate(ws):
                acc += w
                if u < acc:
                    j = i
                    break
        out.append(pool.pop(j))
    return out


def _burn(r: Mulberry32, n: int) -> None:
    for _ in range(max(0, n)):
        r()


def expand(prompt: Prompt, lists: Mapping[str, Sequence[str]], *,
           max_rows: int = MAX_ROWS) -> Expansion:
    """Every prompt this Prompt writes, in order. ``lists``: list id → items."""
    order = set_order(prompt)
    out = Expansion(pick_seed=prompt.pick_seed)
    items: dict[str, list[str]] = {}
    sizes: list[int] = []

    for s in order:
        raw = lists.get(s.list)
        its = _unique(raw) if raw is not None else []
        items[s.id] = its
        size = len(its)
        sizes.append(size)
        if raw is None:
            factor = 0
            out.notes.append(_note("list_missing", s, text=f"{s.name}: its list is not there — nothing runs"))
        elif not its:
            factor = 0
            out.notes.append(_note("list_empty", s, text=f"{s.name}: the list is empty — nothing runs"))
        else:
            if len(its) < len(raw):
                out.notes.append(_note("list_repeats", s, text=(
                    f"{s.name}: {len(raw) - len(its)} repeated items counted once")))
            if s.rule == "every":
                factor = size
            elif s.rule == "random":
                factor = min(s.n, size)
            elif s.rule == "fixed":
                factor = 1 if s.fixed in its else 0
                if not factor:
                    out.notes.append(_note("fixed_missing", s, text=(
                        f"{s.name}: “{s.fixed}” is not in its list — nothing runs")))
            else:
                factor = 1
            if s.rule in ("random", "together") and s.n > size:
                out.notes.append(_note("list_short", s, asked=s.n, got=size, text=(
                    f"{s.name}: {s.n} asked, the list has {size}")))
        out.factors.append({"set": s.id, "name": s.name, "rule": s.rule, "n": s.n,
                            "list": s.list, "size": size, "factor": factor})

    out.nominal = _product(f["factor"] for f in out.factors)
    out.cross = _product(sizes)
    out.pair = max(sizes, default=0)
    if out.nominal == 0:
        return out
    if out.nominal > max_rows:
        raise TooManyPrompts(out.nominal, max_rows, out.factors)

    every = [s for s in order if s.rule == "every"]
    combos: list[dict] = [{}]
    for s in every:
        combos = [{**c, s.id: it} for c in combos for it in items[s.id]]

    plan = _Plan(order, items, _Rules(prompt), Mulberry32(prompt.pick_seed))
    for combo in combos:
        label = " · ".join(combo[s.id] for s in every)
        for values in plan.rows_of(combo, label, out.notes):
            out.rows.append({"index": len(out.rows), "values": values,
                             "words": _words(prompt, values)})
    return out


class _Plan:
    """The per-combination reading of the sets (steps 2-6 of the module doc)."""

    def __init__(self, order: list[SetSpec], items: Mapping[str, list[str]],
                 rules: _Rules, r: Mulberry32) -> None:
        self.order = order
        self.items = items
        self.rules = rules
        self.r = r
        self.every = [s.id for s in order if s.rule == "every"]
        self.fixed = [s for s in order if s.rule == "fixed"]
        one_row = [s for s in order if s.rule == "together" or (s.rule == "random" and s.n == 1)]
        multi = [s for s in order if s.rule == "random" and s.n > 1]
        self.random = one_row + multi
        self.multi_ids = {s.id for s in multi}
        # each combination's fixed share of the pick stream, per random set
        self.share = {s.id: min(s.n, len(items[s.id])) for s in self.random}

    def rows_of(self, combo: dict, label: str, notes: list[dict]) -> list[dict]:
        """The rows of one combination of the every-sets (none when it is dropped)."""
        row: dict[str, Value] = dict(combo)
        hit = self.rules.violation(row, self.every)
        for s in self.fixed:
            if hit:
                break
            clash = self.rules.clash(s.id, s.fixed, row)
            if clash:
                hit = (s.id, s.fixed, *clash)
            row[s.id] = s.fixed
        if hit:
            notes.append(_excluded(label, hit, row))
            _burn(self.r, sum(self.share.values()))
            return []

        picks: list[tuple[str, list[str]]] = []
        for i, s in enumerate(self.random):
            want = self.share[s.id]
            pool = [it for it in self.items[s.id] if not self.rules.clash(s.id, it, row)]
            k = min(want, len(pool))
            if k == 0:
                notes.append(_note("dropped", s, at=row, asked=want, got=0, text=_where(
                    label, f"no {s.name} left — this prompt is dropped")))
                _burn(self.r, sum(self.share[t.id] for t in self.random[i:]))
                return []
            got = _pick(self.r, pool, s.weights, k)
            _burn(self.r, want - k)
            if k < want:
                notes.append(_note("pool_short", s, at=row, asked=want, got=k, text=_where(
                    label, f"{s.name} — {k} of {want} left")))
            if s.id in self.multi_ids:
                picks.append((s.id, got))
            else:
                row[s.id] = got[0] if s.rule == "random" else got

        crossed = [row]
        for set_id, got in picks:
            crossed = [{**c, set_id: it} for c in crossed for it in got]
        among = [set_id for set_id, _ in picks]
        rows = []
        for c in crossed:
            bad = self.rules.violation(c, among) if len(among) > 1 else None
            if bad:
                notes.append(_excluded(label, bad, c))
                continue
            rows.append({s.id: c[s.id] for s in self.order})
        return rows


def _words(prompt: Prompt, values: Mapping[str, Value]) -> str:
    parts = []
    for seg in prompt.segments:
        if seg.set is None:
            parts.append(seg.text or "")
        else:
            v = values[seg.set]
            parts.append(join_together(v) if isinstance(v, list) else v)
    return "".join(parts)


def _product(nums) -> int:
    total = 1
    for n in nums:
        total *= n
    return total


def _where(label: str, text: str) -> str:
    return f"{label}: {text}" if label else text


def _note(kind: str, s: Optional[SetSpec], *, text: str, at: Optional[Mapping] = None,
          asked: Optional[int] = None, got: Optional[int] = None) -> dict:
    return {"kind": kind, "set": s.id if s else None, "at": dict(at or {}),
            "asked": asked, "got": got, "text": text}


def _excluded(label: str, hit: tuple[str, str, str, str], at: Mapping) -> dict:
    set_id, item, other_set, other_item = hit
    return {"kind": "excluded", "set": set_id, "at": dict(at), "asked": None, "got": None,
            "never": {"set": set_id, "item": item, "with_set": other_set, "with_item": other_item},
            "text": _where(label, f"excluded — never {item} with {other_item}")}
