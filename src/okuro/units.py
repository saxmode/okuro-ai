# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE GB of everything an owner reads about a download or allows for
#          one (owner ruling 2026-10-12): decimal, 10^9 bytes — what model
#          sources and step titles say ("15.69 GB"). Every owner-facing GB
#          text, every owner number turned into a byte cap and every size
#          compared against one goes through here; a guard test
#          (tests/test_units_gb_guard.py) refuses a stray 1024**3 in those paths.
#          Records written before the ruling counted GB as 1024**3 bytes: they
#          carry no GB_UNIT stamp and are read in what they meant, so a run in
#          flight keeps its exact byte cap.
# index: GB / MB | gb_of | bytes_of | gb_text | size_text | GB_UNIT / stamped |
#        is_legacy | gb_in | from_gib
# AGENT_HEADER_END -->
"""Decimal GB for owner-facing download sizes, permissions and byte caps.

Storage and VRAM pages (sysinfo storage, the model inventory, VRAM fit) keep
their own GiB convention (``ai_models/store_scan.py``) — they are about the
disk and the GPU, not about what the owner allowed to download.
"""

from __future__ import annotations

from typing import Any, Optional

#: one owner-facing gigabyte
GB = 10 ** 9
MB = 10 ** 6
#: what a "GB" meant in a record written before 2026-10-12 (and still means on
#: the storage / VRAM pages): 1024**3 bytes
_LEGACY_GB = 1 << 30

#: the stamp a record of owner GB numbers carries once written in decimal GB
GB_UNIT = "gb_unit"
DECIMAL = "decimal"


def gb_of(n_bytes: Any) -> float:
    """Bytes -> decimal GB."""
    return float(n_bytes) / GB


def bytes_of(gb: Any) -> int:
    """Decimal GB -> bytes (a byte cap from an owner number)."""
    return int(round(float(gb) * GB))


def from_gib(gib: Any) -> float:
    """A number counted in 1024**3-byte units (VRAM / storage figures, legacy
    records) -> decimal GB."""
    return float(gib) * _LEGACY_GB / GB


def gb_text(n_bytes: Any) -> str:
    """"15.7 GB", "12 GB" — one decimal, a trailing .0 dropped."""
    return f"{gb_of(n_bytes):.1f}".rstrip("0").rstrip(".") + " GB"


def size_text(n_bytes: Any) -> str:
    """A landed size: "15.7 GB", or "62 MB" below 0.1 GB; "" when unreadable."""
    try:
        n = float(n_bytes)
    except (TypeError, ValueError):
        return ""
    return f"{n / GB:.1f} GB" if n >= 0.1 * GB else f"{n / MB:.0f} MB"


def stamped(record: dict) -> dict:
    """``record`` marked as holding decimal GB numbers."""
    return {**record, GB_UNIT: DECIMAL}


def is_legacy(record: Optional[dict]) -> bool:
    """A record of okuro-written GB numbers without the stamp: written before
    2026-10-12, when a GB was 1024**3 bytes."""
    return isinstance(record, dict) and record.get(GB_UNIT) != DECIMAL


def gb_in(record: Optional[dict], key: str, value: Any = None) -> Optional[float]:
    """``record[key]`` (or ``value``, a number that came from ``record``) in
    decimal GB — a legacy record's number converted by what it meant. None
    when missing or not a number."""
    v = (record or {}).get(key) if value is None else value
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return from_gib(f) if is_legacy(record) else f


__all__ = ["DECIMAL", "GB", "GB_UNIT", "MB", "bytes_of", "from_gib", "gb_in", "gb_of", "gb_text",
           "is_legacy", "size_text", "stamped"]
