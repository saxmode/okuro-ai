# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE reader of what KIND of model something is (text, image,
#          video, audio, 3d, vision, embedding … or unknown), with the
#          evidence it came from. One ladder, strongest first: what the
#          caller knows · the publisher's own tag / the unit's pipeline
#          manifest · a family rule that names a kind · okuro's mode
#          classifier · weaker reads (stored kind, folder, a text family by
#          default, a GGUF attention header) · "unknown", never a silent
#          "text". The order is MEASURED (see kind_of_release).
# index: UNKNOWN | BASIS_* | class Kind | release_record | kind_of_release |
#        kind_of_unit | audit_releases | audit_units
# AGENT_HEADER_END -->
"""What kind of model is this — one answer, evidence first, the name last.

Before this module every surface answered the question its own way: the
catalog from the source's tag (unknown when the tag is unknown), a pull from
the catalog entry (refusing to guess a bucket), the inventory from the family
rule or the folder (``text`` when neither said), and the fit tool from the NAME
alone with the same ``text`` default. Measured 2026-10-20 over the 1,293
discovery rows: the name says the wrong kind for 916 of them (71%), every one
of them as ``text``, so an image model was sized as a chat model with a KV
cache. The facts were on the rows the whole time.

The rule here is the one the catalog (D2) and the pull placement (W8) already
follow: what the evidence does not say is ``unknown``, and a caller that gets
``unknown`` says so instead of computing as if the model were a chat model.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Iterable, Optional

log = logging.getLogger("okuro.ai_models.facts")

UNKNOWN = "unknown"

#: Where a kind came from, strongest first. Plain words: they are shown to the
#: owner and to agents next to the number they explain.
BASIS_GIVEN = "given by the caller"
BASIS_RECORD = "the discovery record"
BASIS_MANIFEST = "the unit's pipeline manifest"
BASIS_FAMILY = "okuro's family rule"
BASIS_MODES = "okuro's mode classifier"
BASIS_UNIT = "the unit's folder and family"
BASIS_HEADER = "the GGUF header"
BASIS_NAME = "the name"
BASIS_NONE = "no evidence"

_NOT_A_KIND = {"", "none", "unknown", "null"}


@dataclass(frozen=True)
class Kind:
    """A model's kind and the evidence for it."""

    modality: str
    basis: str
    detail: str = ""

    @property
    def known(self) -> bool:
        return self.modality != UNKNOWN

    @property
    def guessed(self) -> bool:
        """True when only the name's family default said it — a reading, not a
        fact."""
        return self.basis == BASIS_NAME

    def words(self) -> str:
        """``image (from the discovery record: Hugging Face tag text-to-image)``."""
        if not self.known:
            return f"kind unknown ({self.detail or BASIS_NONE})"
        how = f"{self.basis}: {self.detail}" if self.detail else self.basis
        return f"{self.modality} (from {how})"

    def to_dict(self) -> dict:
        return {"modality": self.modality, "basis": self.basis,
                "detail": self.detail, "guessed": self.guessed}


def _kind(value: Any) -> Optional[str]:
    v = str(value or "").strip().lower()
    return None if v in _NOT_A_KIND else v


# --- releases (discovery candidates, catalog ids, HF names) -----------------


def _record_rows(ref: str) -> list[dict]:
    """Discovery rows for a reference, exact catalog id first.

    ``huggingface:Org/Repo`` matches its row; a bare ``Org/Repo`` matches it
    under any source prefix; a bare display name matches the rows that carry
    it. Several rows may come back (one repo under two sources, one name with
    several publishers) — :func:`release_record` only uses them when they agree.
    """
    ref = str(ref or "").strip()
    if not ref:
        return []
    try:
        from okuro.db import get_db

        db = get_db()
        cols = "catalog_id, display_name, modality, pipeline_tag"
        rows = db.fetchall(f"SELECT {cols} FROM model_discoveries WHERE catalog_id = ?",
                           (ref,))
        if not rows and ":" not in ref.split("/")[0]:
            rows = db.fetchall(
                f"SELECT {cols} FROM model_discoveries WHERE catalog_id LIKE ?",
                (f"%:{ref}",))
        if not rows and "/" not in ref:
            rows = db.fetchall(
                f"SELECT {cols} FROM model_discoveries WHERE display_name = ?", (ref,))
        return [dict(r) for r in rows]
    except Exception as exc:  # noqa: BLE001 — no store: no record, not an error
        log.debug("no discovery record for %s: %r", ref, exc)
        return []


def _row_kind(row: dict) -> tuple[Optional[str], str]:
    """``(kind, detail)`` a discovery row states, from its modality column or,
    when that is empty, from the source's pipeline tag it keeps."""
    tag = str(row.get("pipeline_tag") or "")
    m = _kind(row.get("modality"))
    if m:
        return m, (f"Hugging Face tag {tag}" if tag else f"stored as {m}")
    if tag:
        from okuro.ai_models.catalog import _HF_PIPELINE_MAP

        mapped = _HF_PIPELINE_MAP.get(tag)
        if mapped:
            return mapped[0], f"Hugging Face tag {tag}"
    return None, ""


def release_record(ref: str, *, tagged: Optional[bool] = None) -> Optional[Kind]:
    """The kind the discovery record states for ``ref``, or None.

    ``tagged=True`` keeps only rows whose kind stands on the publisher's own
    pipeline tag; ``False`` only rows without one (a kind okuro stored from its
    classifier or a source's type field); None takes both. Rows that disagree
    with each other are no answer: picking one would be a guess with a
    record's name on it.
    """
    found: dict[str, str] = {}
    for row in _record_rows(ref):
        if tagged is not None and bool(row.get("pipeline_tag")) != tagged:
            continue
        m, detail = _row_kind(row)
        if m:
            found.setdefault(m, detail)
    if len(found) != 1:
        return None
    (m, detail), = found.items()
    return Kind(m, BASIS_RECORD, detail)


def _name_kind(name: str) -> Kind:
    """The kind the NAME suggests — the last rung, labelled as a reading.

    A family rule that declares a kind says it; a known family that declares
    none is a text family by lineage's own rule (the media rules all declare
    one). A name no rule knows says nothing, and that is ``unknown``.
    """
    from okuro.ai_models import lineage as L

    p = L.parse(str(name or ""))
    if p.modality:
        return Kind(p.modality, BASIS_FAMILY, f"family {p.family}")
    if p.family:
        m = L.modality_for_family(p.family) or UNKNOWN
        return Kind(m, BASIS_NAME,
                    f"family {p.family}, which declares no kind of its own")
    return Kind(UNKNOWN, BASIS_NONE, "no record, and no family rule matches the name")


def kind_of_release(candidate: Any, *, modality: Optional[str] = None) -> Kind:
    """What kind of model a release is.

    ``candidate`` is a catalog id, an HF name, a discovery row or anything with
    ``catalog_id`` / ``display_name`` / ``modality`` (+ ``pipeline_tag``).

    Order, and why (measured 2026-10-20 on this host's 1,293 discovery rows):

    1. ``modality`` — a kind the caller KNOWS (research, the owner). Only the
       explicit argument: a kind a row merely carries is a record (2 or 4);
    2. the PUBLISHER tag — on the row the caller passes or on the stored
       record. Where it and a family rule disagree (14 rows) the tag is right
       about 12 times: TRELLIS makes 3D, the Foley models make sound, SAM-3D
       makes 3D, though their names match an image, video or vision family;
    3. a family rule that names a kind;
    4. a kind a row carries or the record stores WITHOUT a publisher tag
       (okuro's classifier, a source's type field) — the rule beat it on
       HunyuanVideo 1.5;
    5. the name's family with no kind of its own (a text family by lineage's
       rule), labelled a reading;
    6. unknown. A caller's "unknown" is not evidence.
    """
    if isinstance(candidate, dict):
        carried = {"modality": candidate.get("modality"),
                   "pipeline_tag": candidate.get("pipeline_tag")}
        cid = str(candidate.get("catalog_id") or candidate.get("display_name") or "")
        name = str(candidate.get("display_name") or cid)
    else:
        carried = {"modality": getattr(candidate, "modality", None),
                   "pipeline_tag": getattr(candidate, "pipeline_tag", None)}
        cid = str(getattr(candidate, "catalog_id", None) or candidate or "")
        name = str(getattr(candidate, "display_name", None) or cid)

    given = _kind(modality)
    if given:
        return Kind(given, BASIS_GIVEN)
    row_kind, row_detail = _row_kind(carried)
    if row_kind and carried["pipeline_tag"]:
        return Kind(row_kind, BASIS_RECORD, row_detail)
    refs = list(dict.fromkeys(r for r in (cid, name) if r))
    for ref in refs:
        rec = release_record(ref, tagged=True)
        if rec:
            return rec
    by_name = _name_kind(name or cid)
    if by_name.basis == BASIS_FAMILY:
        return by_name
    if row_kind:
        return Kind(row_kind, BASIS_RECORD, row_detail)
    for ref in refs:
        rec = release_record(ref, tagged=False)
        if rec:
            return rec
    return by_name


# --- installed units ----------------------------------------------------------


def _modes_kind(unit: dict) -> Optional[Kind]:
    """The kind okuro's mode classifier settled for an installed unit."""
    if str(unit.get("mode_state") or "") != "classified":
        return None
    raw = unit.get("modes")
    try:
        ids = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except (TypeError, ValueError):
        return None
    if not ids:
        return None
    from okuro.ai_models.modes import modality_of

    m = _kind(modality_of(ids))
    return Kind(m, BASIS_MODES, ", ".join(map(str, ids[:3]))) if m else None


def _header_kind(unit: dict) -> Optional[Kind]:
    """A GGUF whose header declares an attention / KV layout is an
    autoregressive model — a text LLM unless something above said otherwise.
    Reads the metadata header only, never the weights."""
    if str(unit.get("format") or "").lower() != "gguf":
        return None
    try:
        from okuro.ai_models import lineage as L
        from okuro.ai_models.gguf_header import attention_dims

        path = unit.get("primary_file") or L.enrich_unit(dict(unit)).get("primary_file")
        dims = attention_dims(path) if path else None
    except Exception as exc:  # noqa: BLE001 — unreadable header: no evidence
        log.debug("no GGUF header for %s: %r", unit.get("unit_id"), exc)
        return None
    if dims and dims.get("n_layers") and (dims.get("n_kv_heads") or dims.get("kv_layout")):
        return Kind("text", BASIS_HEADER, f"architecture {dims.get('arch')}")
    return None


def kind_of_unit(unit: dict, *, parsed: Any = None) -> Kind:
    """What kind of model an installed unit is.

    Order, and why (measured 2026-10-20 on this host's 467 units):

    1. the unit's pipeline manifest (diffusers ``model_index.json``) — a file
       that states what the pipeline is;
    2. a family rule that names a kind — where it and the classifier disagree
       (9 units) the rule is right 7 times: the YuE stages make music though
       their tag says text-generation, an avatar folder holding Whisper still
       makes video;
    3. okuro's mode classifier, once it has settled;
    4. the unit's folder and family (lineage.unit_kind: a component's folder,
       a text family before the store folder — a text LLM filed under
       ``image/`` stays text, the measured bug in fitting._modality_for);
    5. a GGUF header that declares an attention/KV layout → text;
    6. unknown.
    """
    from okuro.ai_models import lineage as L

    try:
        manifest = _kind(L._pipeline_kind(unit))
    except Exception:  # noqa: BLE001 — unreadable manifest: no evidence
        manifest = None
    if manifest:
        return Kind(manifest, BASIS_MANIFEST, "model_index.json")
    try:
        if parsed is None and not unit.get("family"):
            # the lineage pass has not written this row yet: read its names
            parsed = L.unit_parse(unit)
    except Exception as exc:  # noqa: BLE001
        log.debug("unit_parse failed for %s: %r", unit.get("unit_id"), exc)
    family = unit.get("family") or getattr(parsed, "family", None)
    declared = None
    if family:
        declared = _kind(getattr(parsed, "modality", None)) or _declared_kind(family)
        if declared:
            return Kind(declared, BASIS_FAMILY, f"family {family}")
    by_modes = _modes_kind(unit)
    if by_modes:
        return by_modes
    try:
        k = _kind(L.unit_kind(unit, parsed))
    except Exception as exc:  # noqa: BLE001 — unreadable row: no evidence
        log.debug("unit_kind failed for %s: %r", unit.get("unit_id"), exc)
        k = None
    if k == "text" and family and not declared:
        # lineage's text-family default, the same reading a release gets
        return Kind("text", BASIS_NAME, f"family {family}, which declares no kind of its own")
    if k:
        return Kind(k, BASIS_UNIT, str(unit.get("rel_path") or ""))
    by_header = _header_kind(unit)
    if by_header:
        return by_header
    return Kind(UNKNOWN, BASIS_NONE,
                "no manifest, no family rule, no classified modes, no kind folder "
                "and no model header")


def _declared_kind(family: str) -> Optional[str]:
    """The kind a family rule (or a kind-changing specialisation) NAMES — None
    for a family that names none. Unlike ``lineage.modality_for_family`` this
    never answers the text-family default: that is a weaker rung."""
    from okuro.ai_models import lineage as L

    base = str(family).split("-")[0]
    for rule in L._FAMILY_RULES:
        if (rule.slug == family or rule.slug.split("-")[0] == base) and rule.modality:
            return rule.modality
    for spec in str(family).split("-"):
        if spec in L._SPECIALISATION_MODALITY:
            return L._SPECIALISATION_MODALITY[spec]
    return None


# --- the conformance check over okuro's own corpus ------------------------------


def audit_releases(rows: Optional[Iterable[dict]] = None) -> dict:
    """Every discovery row through the SAME call the fit tool makes with a bare
    reference, compared with the row's own kind.

    ``disagree`` — a row whose kind stands on the publisher's tag but resolves
    to something else — must be empty. ``overridden`` lists the rows where a
    family rule outranks a kind the record stored WITHOUT a publisher tag (rung
    3 over rung 4 of :func:`kind_of_release`): deliberate, and shown so a wrong
    rule can be seen. ``rows`` defaults to the whole ``model_discoveries`` table.
    """
    if rows is None:
        from okuro.db import get_db

        rows = [dict(r) for r in get_db().fetchall(
            "SELECT catalog_id, display_name, modality, pipeline_tag FROM model_discoveries")]
    out = {"rows": 0, "agree": 0, "unknown": 0, "disagree": [], "overridden": []}
    for r in rows:
        out["rows"] += 1
        want, _ = _row_kind(r)
        got = kind_of_release(str(r.get("catalog_id") or ""))
        row = {"catalog_id": r.get("catalog_id"), "record": want,
               "resolved": got.modality, "basis": got.basis, "detail": got.detail}
        if want is None:
            out["unknown"] += 1
        elif got.modality == want:
            out["agree"] += 1
        elif not r.get("pipeline_tag") and got.basis == BASIS_FAMILY:
            out["overridden"].append(row)
        else:
            out["disagree"].append(row)
    return out


def audit_units(rows: Optional[Iterable[dict]] = None) -> dict:
    """Installed units: how many get each kind and from which evidence.

    ``{units, by_kind: {kind: n}, by_basis: {basis: n}, unknown: [rel_path]}``.
    """
    if rows is None:
        from okuro.db import get_db

        rows = [dict(r) for r in get_db().fetchall(
            "SELECT * FROM model_units WHERE status != 'missing'")]
    by_kind: dict[str, int] = {}
    by_basis: dict[str, int] = {}
    unknown: list[str] = []
    n = 0
    for u in rows:
        n += 1
        k = kind_of_unit(u)
        by_kind[k.modality] = by_kind.get(k.modality, 0) + 1
        by_basis[k.basis] = by_basis.get(k.basis, 0) + 1
        if not k.known:
            unknown.append(str(u.get("rel_path") or u.get("unit_id") or ""))
    return {"units": n, "by_kind": by_kind, "by_basis": by_basis, "unknown": unknown}


__all__ = [
    "UNKNOWN", "BASIS_GIVEN", "BASIS_RECORD", "BASIS_MANIFEST", "BASIS_FAMILY",
    "BASIS_MODES", "BASIS_UNIT", "BASIS_HEADER", "BASIS_NAME", "BASIS_NONE",
    "Kind", "release_record", "kind_of_release", "kind_of_unit",
    "audit_releases", "audit_units",
]
