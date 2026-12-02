# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Licence handling option C (owner decision 776c7b47, rule 1d0f96a3).
#          What okuro SHOWS about a model's licence — the uploader's tag,
#          okuro's reading, the disclaimer and links to the original text;
#          for a derivative (LoRA, merge, quant: base_model set) its own
#          licence AND its base model's, strictest first — and the EVIDENCE
#          kept when the owner confirms "I have checked the licence myself"
#          at a Try: who, when, the licence id and URLs, and a snapshot of the
#          licence text with its sha256 at that moment.
# index:
#   DISCLAIMER / CONFIRM_LABEL / ENV_FETCH
#   def links | def base_links | def tag     (what a licence line links to)
#   def own_licence | def base_licence       (one row's two licences)
#   def view                                 (THE licence payload of a row)
#   def fetch_documents                      (licence text at this moment)
#   def record_acceptance                    (evidence rows, one per licence)
#   def evidence_for                         (evidence for requests, no text)
# AGENT_HEADER_END -->
"""Licence view + acceptance evidence for "New for you" and onboarding.

okuro never says a licence ALLOWS anything. It shows:

* **the tag** — what the uploader declared (``Licence tag: apache-2.0
  (declared by the uploader)``), or that nothing was declared;
* **okuro's reading** — :func:`licensing.reading`, always "likely …";
* **the disclaimer** — :data:`DISCLAIMER`, next to every licence line;
* **links** — the model's page on its source (``Source.licence_links``).

A Try is refused until the owner confirms they checked the licence
themselves (``judgement.decide``); the confirmation is stored here with a
snapshot of the licence text and its sha256. A snapshot that cannot be
fetched is stored AS that fact (``fetch_error``) — the confirmation is still
required and still recorded.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from typing import Any, Callable, Iterable, Optional

from . import licensing

DISCLAIMER = licensing.DISCLAIMER
#: The confirm button's words, on every surface that asks.
CONFIRM_LABEL = "I have checked the licence myself"
#: ``off`` = never fetch licence text (the test suite; an offline install).
#: The acceptance is still recorded, with the reason the text is missing.
ENV_FETCH = "OKURO_LICENCE_FETCH"

#: A licence file or model card bigger than this is cut (and the cut noted).
MAX_TEXT_BYTES = 1_000_000
_LICENCE_FILE = re.compile(r"(?i)^licen[cs]e(\.(md|txt|rst))?$")
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


# --- links and tags -----------------------------------------------------------------

def _split(catalog_id: Optional[str]):
    """``(the source adapter, repo)`` of a catalog id — the adapter None
    when no registered source has that name (``ai_models.sources``)."""
    from .sources import adapter

    cid = str(catalog_id or "")
    if ":" not in cid:
        return None, cid
    source, ref = cid.split(":", 1)
    return adapter(source), ref


def links(catalog_id: Optional[str], source_url: Optional[str] = None) -> list[dict]:
    """Where the owner reads the original licence for one model — the
    source adapter's page (``Source.licence_links``)."""
    src, ref = _split(catalog_id)
    if src is not None and ref:
        got = src.licence_links(ref)
        if got:
            return got
    if source_url:
        return [{"label": "Source page", "url": str(source_url)}]
    return []


def _bare_cid(repo: str) -> str:
    """A base model named as a bare repo id (``Org/Name``) is a repo of the
    source a bare id names (``sources.BARE``)."""
    from .sources import BARE

    return f"{BARE}:{repo}"


def base_links(base_model: Optional[str]) -> list[dict]:
    """A base model named as a bare repo id links to its page; a family
    name (Civitai's "SDXL 1.0") has no page okuro can name."""
    b = str(base_model or "").strip()
    if _REPO.match(b):
        page = links(_bare_cid(b))
        return [{**ln, "label": "Base model page — licence stated there"} for ln in page]
    return []


def tag(license_id: Optional[str], *, base: bool = False) -> str:
    """The uploader's declaration, never okuro's verdict."""
    lid = str(license_id or "").strip()
    who = "the base model's uploader" if base else "the uploader"
    if lid:
        return f"Licence tag: {lid} (declared by {who})"
    return f"Licence tag: none declared by {who}"


# --- one row's licences ---------------------------------------------------------------

#: A Civitai row's grant is read at scan time and kept only as the verdict
#: (``commercial_status``); judgement._licence trusts it the same way.
_STORED = ("commercial", "conditional", "non_commercial")


def _row_licence_id(row: dict) -> Optional[str]:
    lid = row.get("license_id")
    if lid:
        return lid
    ev = row.get("evidence")
    if isinstance(ev, str):
        try:
            ev = json.loads(ev)
        except (TypeError, ValueError):
            ev = None
    return (ev or {}).get("license_id") if isinstance(ev, dict) else None


def own_licence(row: dict) -> dict:
    """The model's OWN licence (never its base model's)."""
    lid = _row_licence_id(row)
    name = " ".join(str(x) for x in (row.get("display_name"), row.get("catalog_id")) if x)
    st = licensing.licence_state(lid, family=row.get("family"), name=name or None,
                                 territory=None)
    state, cap = st["state"], st.get("revenue_cap_usd")
    stored = row.get("commercial_status")
    if state == "unknown" and stored in _STORED:
        state = stored
    return {"role": "model", "subject": row.get("display_name") or row.get("catalog_id"),
            "license_id": lid, "tag": tag(lid), "state": state,
            "reading": licensing.reading(state, cap, lid), "known": state != "unknown",
            "links": links(row.get("catalog_id"), row.get("source_url"))}


def base_licence(base_model: str, base_licence_id: Optional[str] = None) -> dict:
    """The BASE model's licence: its own discovery row's licence id when okuro
    has one, else what its name says (``licensing`` recognises lines such as
    FLUX.1-dev). Unknown is said as unknown."""
    st = licensing.licence_state(base_licence_id, base_model=base_model, territory=None)
    state, cap = st["state"], st.get("revenue_cap_usd")
    reading = (licensing.reading(state, cap, base_licence_id) if state != "unknown" else
               licensing.READING + "the base model's licence is unknown — check it yourself")
    return {"role": "base", "subject": base_model, "license_id": base_licence_id,
            "tag": tag(base_licence_id, base=True), "state": state, "reading": reading,
            "known": state != "unknown", "links": base_links(base_model)}


def _strictness(state: str) -> int:
    try:
        return licensing.STRICTNESS.index(state)
    except ValueError:
        return licensing.STRICTNESS.index("unknown")


def base_licence_ids(db, base_models: Iterable[Optional[str]]) -> dict:
    """base model → the licence id on its own discovery row (one query)."""
    want = sorted({str(b) for b in base_models if b and _REPO.match(str(b))})
    if not want or db is None:
        return {}
    ids = [_bare_cid(b) for b in want]
    try:
        rows = db.fetchall(
            "SELECT catalog_id, license_id FROM model_discoveries WHERE catalog_id IN "
            f"({', '.join('?' for _ in ids)})", tuple(ids))
    except Exception:  # noqa: BLE001 — a missing table is "no base row"
        return {}
    return {dict(r)["catalog_id"].split(":", 1)[1]: dict(r).get("license_id")
            for r in rows if dict(r).get("license_id")}


def view(row: dict, *, state: Optional[str] = None, reason: Optional[str] = None,
         base_ids: Optional[dict] = None) -> dict:
    """THE licence payload of one row, on every surface.

    ``state`` / ``reason`` are the judged row's (ranking keeps using
    ``state``; ``reason`` is okuro's reading). ``licences`` lists the model's
    own licence and — for a derivative — its base model's, strictest first.
    ``gated`` is always True: every Try asks."""
    own = own_licence(row)
    base = row.get("base_model")
    lics = [own]
    if base:
        lics.append(base_licence(str(base), (base_ids or {}).get(str(base))))
        lics.sort(key=lambda x: _strictness(x["state"]))   # stable: model first on a tie
    state = state or own["state"]
    return {
        "state": state,
        "reason": reason or own["reading"],
        "gated": True,
        "tag": own["tag"],
        "disclaimer": DISCLAIMER,
        "confirm_label": CONFIRM_LABEL,
        "links": [ln for x in lics for ln in x["links"]],
        "derivative": bool(base),
        "licences": lics,
    }


# --- the licence text at this moment ------------------------------------------------

def _get_text(url: str, headers: Optional[dict] = None, timeout: int = 15) -> tuple[Optional[str], Optional[str]]:
    """``(text, error)`` — GET a text document, at most :data:`MAX_TEXT_BYTES`.

    For URLs a source adapter builds itself (its own host + the repo's own
    file); ``headers`` carries the token a gated repo needs — through THE
    one client (``source_http``), which keeps it on huggingface.co. A URL the
    model card supplies goes through :func:`_get_guarded_text` instead."""
    from .source_http import SourceHTTPError, client

    try:
        with client("licence-evidence", timeout=timeout).open(url, headers=headers) as resp:
            body = resp.read(MAX_TEXT_BYTES + 1)
    except SourceHTTPError as exc:
        if exc.status is not None:
            return None, f"HTTP {exc.status} from {url}"
        return None, f"could not fetch {url}: {exc}"
    except (OSError, ValueError) as exc:
        return None, f"could not fetch {url}: {exc}"
    return _cut(body), None


def _get_guarded_text(url: str, headers: Optional[dict] = None,
                      timeout: int = 15) -> tuple[Optional[str], Optional[str]]:
    """``(text, error)`` for a URL okuro did NOT choose — the card's
    ``license_link``, written by whoever published the model. Fetched through
    :mod:`okuro.net.guard`: a link to ``http://127.0.0.1:13333/…`` or the LAN
    is refused, not followed. No credential is sent to a third-party host."""
    from okuro.net.guard import UnsafeURL, guarded_get

    try:
        resp = guarded_get(url, max_bytes=MAX_TEXT_BYTES, oversize="truncate",
                           total_seconds=float(timeout))
    except UnsafeURL as exc:
        return None, f"could not fetch {url}: {exc}"
    if resp.status >= 400:
        return None, f"HTTP {resp.status} from {url}"
    return _cut(resp.body, cut=resp.truncated), None


def _cut(body: bytes, *, cut: bool = False) -> str:
    text = body[:MAX_TEXT_BYTES].decode("utf-8", errors="replace")
    if cut or len(body) > MAX_TEXT_BYTES:
        text += f"\n[okuro: cut at {MAX_TEXT_BYTES} bytes]"
    return text


def _doc(url: Optional[str], kind: str, text: Optional[str] = None,
         error: Optional[str] = None) -> dict:
    return {"url": url, "kind": kind, "text": text, "error": error}


def fetch_documents(catalog_id: str, *, get_json: Optional[Callable] = None,
                    get_text: Optional[Callable] = None) -> dict:
    """The licence document of one model, fetched NOW: ``{url, kind, text,
    error}``. ``kind``: ``licence-file`` (the repo's LICENSE), ``licence-link``
    (the card's ``license_link``), ``model-card`` (README — where an HF
    uploader declares the licence when there is no file), ``civitai-record``
    (the Civitai API record: licence and permission fields) or ``none``.
    Never raises; a failure is ``text=None`` with the reason in ``error``."""
    src, ref = _split(catalog_id)
    page = (links(catalog_id) or [{"url": None}])[0]["url"]
    if str(os.environ.get(ENV_FETCH, "")).strip().lower() in ("off", "0", "no", "false"):
        return _doc(page, "none", error=f"licence text not fetched ({ENV_FETCH}=off)")
    from .discovery import _get_json

    if src is not None and ref:
        # the source adapter knows where its licence lives (a repo's LICENSE
        # file, a record's permission fields …) — Source.licence_document
        return src.licence_document(ref, get_json=get_json or _get_json,
                                    get_text=get_text or _get_text,
                                    get_guarded_text=get_text or _get_guarded_text)
    return _doc(page, "none", error="no known source to fetch the licence from")


# --- acceptance evidence ---------------------------------------------------------------

def record_acceptance(db, row: dict, *, accepted_by: str, request_id: Optional[str],
                      licence: Optional[dict] = None,
                      fetch: Optional[Callable[[str], dict]] = None) -> dict:
    """Store the owner's confirmation for one Try: one row per licence shown
    (the model's own, and a derivative's base model when it names an HF
    repo), each with the licence text snapshot + sha256 or why it is
    missing. Returns ``{acceptance_id, accepted_by, accepted_at, documents}``
    (documents without their text)."""
    lic = licence or view(row, state=row.get("licence_state"),
                          reason=row.get("licence_reason"))
    fetch = fetch or fetch_documents
    aid = f"lic-{uuid.uuid4().hex[:12]}"
    for x in lic["licences"]:
        if x["role"] == "model":
            cid = row["catalog_id"]
        elif _REPO.match(str(x["subject"] or "")):
            cid = _bare_cid(str(x["subject"]))
        else:
            cid = None
        doc = (fetch(cid) if cid else
               _doc(None, "none", error="the base model is named by family only — "
                                        "no page okuro can fetch"))
        text = doc.get("text")
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else None
        db.execute(
            "INSERT INTO model_licence_acceptances (acceptance_id, catalog_id, request_id, "
            "role, subject, accepted_by, licence_state, licence_id, licence_tag, "
            "licence_urls, snapshot_url, snapshot_kind, snapshot_text, snapshot_sha256, "
            "fetch_error, disclaimer) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (aid, row["catalog_id"], request_id, x["role"], x["subject"], accepted_by,
             x["state"], x["license_id"], x["tag"], json.dumps([ln["url"] for ln in x["links"]]),
             doc.get("url"), doc.get("kind") or "none", text, sha, doc.get("error"),
             DISCLAIMER))
    got = evidence_for(db, acceptance_ids=[aid])
    first = got[0] if got else {}
    return {"acceptance_id": aid, "accepted_by": accepted_by,
            "accepted_at": first.get("accepted_at"), "documents": got}


_EVIDENCE_COLS = ("acceptance_id", "catalog_id", "request_id", "role", "subject",
                  "accepted_by", "accepted_at", "licence_state", "licence_id", "licence_tag",
                  "licence_urls", "snapshot_url", "snapshot_kind", "snapshot_sha256",
                  "fetch_error", "disclaimer")


def evidence_for(db, *, request_ids: Iterable[str] = (),
                 acceptance_ids: Iterable[str] = ()) -> list[dict]:
    """Evidence rows (never the snapshot text — ``snapshot_bytes`` says how
    much was kept), oldest first."""
    rids, aids = list(request_ids), list(acceptance_ids)
    if not rids and not aids:
        return []
    col, vals = ("request_id", rids) if rids else ("acceptance_id", aids)
    try:
        rows = db.fetchall(
            f"SELECT {', '.join(_EVIDENCE_COLS)}, length(snapshot_text) AS snapshot_bytes "
            f"FROM model_licence_acceptances WHERE {col} IN "
            f"({', '.join('?' for _ in vals)}) ORDER BY id", tuple(vals))
    except Exception:  # noqa: BLE001 — table predates migration 189
        return []
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["licence_urls"] = json.loads(d.get("licence_urls") or "[]")
        except (TypeError, ValueError):
            d["licence_urls"] = []
        out.append(d)
    return out


__all__ = [
    "DISCLAIMER", "CONFIRM_LABEL", "ENV_FETCH", "MAX_TEXT_BYTES", "links", "base_links",
    "tag", "own_licence", "base_licence", "base_licence_ids", "view", "fetch_documents",
    "record_acceptance", "evidence_for",
]
