# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The pick generator of Prompt Sets — a bit-exact port of the study's
#          mulberry32 (docs/research/prompt-sets-2026-10-18/index.html:262), so
#          a stored pick seed draws the same items forever, in any Python
#          version. random.Random is not used: its sampling methods may change
#          between Python versions, and a stored seed must not.
# index:
#   SEED_MAX      the largest pick seed (2^32 - 1)
#   class Mulberry32  callable: next float in [0, 1), same stream as the study
# AGENT_HEADER_END -->
"""Seeded pick generator (mulberry32), bit-exact with the study's ``rng()``."""

from __future__ import annotations

_M32 = 0xFFFFFFFF

#: A pick seed is a 32-bit unsigned integer (the study's ``seed >>> 0``).
SEED_MAX = _M32


def _imul(a: int, b: int) -> int:
    """JavaScript ``Math.imul`` on unsigned 32-bit operands, as unsigned 32 bits."""
    return (a * b) & _M32


class Mulberry32:
    """``Mulberry32(seed)()`` returns the next float in [0, 1).

    Every intermediate value is kept as unsigned 32 bits; JavaScript's signed
    int32 views of the same bits give identical results under ``>>>``, ``^``,
    ``|`` and addition mod 2^32, which is all the generator uses.
    """

    __slots__ = ("_a",)

    def __init__(self, seed: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise TypeError("a pick seed is an integer")
        if not 0 <= seed <= SEED_MAX:
            raise ValueError(f"a pick seed is between 0 and {SEED_MAX}")
        self._a = seed & _M32

    def __call__(self) -> float:
        self._a = (self._a + 0x6D2B79F5) & _M32
        t = self._a
        t = _imul(t ^ (t >> 15), t | 1)
        t = (t ^ ((t + _imul(t ^ (t >> 7), t | 61)) & _M32)) & _M32
        return ((t ^ (t >> 14)) & _M32) / 4294967296.0
