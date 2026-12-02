# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The two questions a Try asks after the licence (owner, 2026-10-15:
#          "asks the user after clicking 'try' what quality should be used and
#          if downloads should be auto-approved"). Quality: up to three
#          choices derived from the model's REAL files (the release manifest,
#          judgement.model_variants: one set per model a release ships, the
#          newest version first) and this machine's fit — smallest that runs
#          well here · balanced (recommended) · best quality that fits this
#          machine — plain words on the face, quant / precision only in the
#          detail line. Downloads: "Download without asking, up to <the chosen
#          quality's size>" (recommended) or "Ask me before every download" —
#          the existing Try permission (download_allowed_gb -> pre_consent).
#          Names no model or family: every fact comes from the files.
# index: QUALITY_LABELS | SPEED_WORDS | choices | chosen | allow_gb |
#        _release_files (stored manifest, fetched once when missing) |
#        _fit_speed (fitting.fit_release per variant) | _pick
# AGENT_HEADER_END -->
"""What a Try asks after the licence: which quality, and may it download
without asking.

The server owns every fact; the page lays the choices out one question at a
time. A choice is stored on the onboarding request (``quality``) and the
onboarding prompt tells the research step to pull exactly its files — or say
why it could not.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Optional

from okuro.units import GB, gb_of, gb_text

#: Option id -> the words on its face.
QUALITY_LABELS = {
    "small": "Smallest that runs well here",
    "balanced": "Balanced",
    "best": "Best quality that fits this machine",
    "only": "The one version there is",
}

#: The shadow Try sheet (identity S1): a variant's state -> what the owner
#: can do with it, and the words on its face. Only an ABSENT variant is a
#: download; a copy on the cold store is copied from there (the owner's tap)
#: and a parked one is brought back — never downloaded again (owner rule).
PRESENCE_OFFER = {"here": None, "cold": "copy", "parked": "bring_back", "absent": "download"}
PRESENCE_WORDS = {
    "here": ("Already on this computer", "here"),
    "cold": ("On the cold store — copy it from there", "on the cold store, copy it from there"),
    "parked": ("Parked — bring it back", "parked, bring it back"),
}

#: fitting's speed classes in the owner's words; "no" = does not fit.
SPEED_WORDS = {
    "fast": "Runs at full speed here",
    "usable": "Runs at usable speed here",
    "slow": "Runs slowly here",
    "no": "Too big to run well on this machine",
}

#: Files the detail line names; the rest are counted ("and N more files").
DETAIL_FILES = 2

QUALITY_QUESTION = "Which quality should okuro download?"
DOWNLOAD_QUESTION = "May okuro download it without asking?"
ASK_LABEL = "Ask me before every download"
ASK_NOTE = "okuro asks you at each download, with its size."
#: What the permission covers (owner decisions P1 = A, P2 = A).
COVERS = ("Covers the download and the draft Module okuro makes for it. Anything "
          "bigger asks you. Going live always asks you after the test.")


def allow_gb(n_bytes: int) -> float:
    """The permission for a download of ``n_bytes``: its decimal GB rounded UP
    to one decimal (7.03 GB -> 7.1), so the byte cap never stops the very
    files it was given for."""
    return math.ceil(n_bytes / (GB / 10)) / 10


def _release_files(db, catalog_id: str, *, network: bool,
                   fetch: Optional[Callable[[str], Any]] = None) -> list[tuple[str, int, str]]:
    """``[(path, bytes, role)]`` of the release as its source lists it — the
    stored manifest (model_release_files); fetched once and stored when okuro
    has none younger than its cache age and ``network`` allows it."""
    from . import reconcile as R

    if network:
        try:
            fresh = R.cached_manifest(db, catalog_id)
        except Exception:  # noqa: BLE001 — a bad cache row is a miss
            fresh = None
        if fresh is None:
            try:
                from .identity import fetch_manifest

                m = (fetch or fetch_manifest)(catalog_id)
                if m is not None and m.ok:
                    R.save_manifest(db, m)
            except Exception:  # noqa: BLE001 — the stored list (if any) stays
                pass
    try:
        rows = db.fetchall("SELECT path, size_bytes, role FROM model_release_files "
                           "WHERE catalog_id = ?", (catalog_id,))
    except Exception:  # noqa: BLE001 — table predates 173
        return []
    from .judgement import default_files

    return default_files(catalog_id, [(str(r["path"]), int(r["size_bytes"] or 0),
                                       str(r["role"])) for r in rows])


def _fit_speed(row: dict) -> Callable[[dict], str]:
    """speed class of one variant on this machine (idle GPUs): fast | usable |
    slow, or "no" when no placement fits. The ONE fit function the discovery
    page uses (fitting.fit_release), on the variant's own size."""
    from .fitting import _GiB, detect_hardware, fit_release

    hw = detect_hardware()

    def speed(v: dict) -> str:
        best = fit_release({"catalog_id": row.get("catalog_id"),
                            "display_name": v["main"], "modality": row.get("modality")},
                           hw, size_gb=v["bytes"] / _GiB).get("best")   # the fit's GiB
        return str(best["speed_class"]) if best else "no"
    return speed


def _pick(vs: list[dict]) -> list[tuple[str, dict]]:
    """``[(id, variant)]`` — up to three different variants, smallest first.

    small: the smallest that runs at full speed (else the smallest that runs
    on the GPUs at all). best: the biggest that runs on the GPUs (full or
    usable speed) — a bigger file of the same model is a higher precision.
    balanced: the middle one between them, by size (of an even count the
    smaller middle) among those that run at full speed, else at all."""
    fits = [v for v in vs if v["speed"] in ("fast", "usable")]
    fast = [v for v in fits if v["speed"] == "fast"]
    if not fits:
        return [("small", vs[0])] if vs else []
    small = (fast or fits)[0]
    best = fits[-1]
    if best is small:
        return [("small", small)]
    between = [v for v in (fast or fits) if small["bytes"] < v["bytes"] < best["bytes"]]
    if not between:
        between = [v for v in fits if small["bytes"] < v["bytes"] < best["bytes"]]
    out = [("small", small)]
    if between:
        out.append(("balanced", between[(len(between) - 1) // 2]))
    out.append(("best", best))
    return out


def _option(oid: str, v: dict, *, recommended: bool, parts: Optional[dict] = None,
            model: Optional[str] = None) -> dict:
    """One quality choice. ``parts`` (file_set.official_parts) adds the files
    the model needs to RUN beside its own — the official workflow's text
    encoders and VAE that are not already where the runtime looks — to the
    size, the files and the permission, so one answer covers the whole set.
    ``model``: the release ships several models — the words that name this
    one lead the label ("2511 · fp8mixed 20.5 GB"), and the plain quality
    words move to ``quality``."""
    from . import file_set as FS

    files = [{"path": f["path"], "size_gb": round(gb_of(f["bytes"]), 2)} for f in v["files"]]
    fs = v["files"]
    names = ", ".join(f"{f['path']} ({gb_text(f['bytes'])})" for f in fs[:DETAIL_FILES])
    if len(fs) > DETAIL_FILES:
        names += f" and {len(fs) - DETAIL_FILES} more files"
    todo = FS.missing(parts, (f["path"] for f in fs))
    files += [{"path": p["path"], "catalog_id": p["catalog_id"], "part": p["directory"],
               "size_gb": round(gb_of(p["size_bytes"]), 2) if p["size_bytes"] else None}
              for p in todo]
    total = v["bytes"] + sum(p["size_bytes"] or 0 for p in todo)
    allow = allow_gb(total)
    unsized = sum(1 for p in todo if not p["size_bytes"])
    quality = QUALITY_LABELS[oid.split(":", 1)[0]]
    label = (" · ".join(x for x in (model, " ".join(
                 w for w in (v["precision"].lower(), gb_text(total)) if w)) if x)
             if model else quality)
    return {
        "id": oid,
        "label": label,
        "quality": quality,
        "model": model,
        "recommended": recommended,
        "size_gb": round(gb_of(total), 2),
        "size_text": gb_text(total),
        "speed": v["speed"],
        "speed_text": SPEED_WORDS.get(v["speed"], SPEED_WORDS["no"]),
        "detail": " · ".join(x for x in (v["precision"], names, FS.parts_note(parts, todo))
                             if x),
        "precision": v["precision"],
        "files": files,
        "allow_gb": allow,
        "allow_label": f"Download without asking, up to {allow:g} GB"
                       + (f" — {unsized} file{'s' if unsized != 1 else ''} with no listed "
                          f"size still ask{'s' if unsized == 1 else ''} you" if unsized else ""),
        "parts_unsized": unsized,
    }


def choices(catalog_id: str, *, db=None, network: bool = True,
            speed_fn: Optional[Callable[[dict], str]] = None,
            fetch: Optional[Callable[[str], Any]] = None,
            presence: Optional[dict] = None,
            row: Optional[dict] = None,
            files: Optional[list[tuple[str, int, str]]] = None) -> dict:
    """The Try's two questions for one discovery, in owner words.

    ``{catalog_id, ask_quality, quality: {question, options[{id, label,
    quality, model, recommended, size_gb, size_text, speed, speed_text,
    detail, precision, files[{path, size_gb}], allow_gb, allow_label}], basis},
    download:
    {question, ask_label, ask_note, recommended, covers, unknown?}}``. ``ask_quality``
    is False when the model comes in one version (nothing to choose: its one
    option still carries the size the download question offers) or okuro
    cannot read its files (``options`` empty: the download question then
    offers only "Ask me"). Raises KeyError for an unknown discovery.

    SHADOW (identity slice S1, design 246581d6): ``presence`` — the release's
    presence per variant (ai_models.presence.release_presence) — marks EVERY
    variant by its state and offers only the ABSENT ones as a download: one
    HERE reads " — here", one on the cold store " — on the cold store, copy it
    from there", a parked one " — parked, bring it back" (with the ledger unit
    in ``bring_back``). A marked variant is never recommended and never a
    download: okuro has no download chokepoint yet, so a cold or parked file
    offered as a download would fetch bytes the RAID already holds. Every
    option then carries ``presence`` (its state), ``offer`` (download | copy |
    bring_back | None) and ``here``. A release with its F16 here offers its
    Q4 / Q8. ``row`` / ``files`` stand in for the discovery row and the stored
    file list (a release okuro has no row for yet). Without ``presence`` the
    answer is the one the page gets today."""
    from . import judgement as J

    if db is None:
        from okuro.db import get_db

        db = get_db()
    if row is None:
        r = db.fetchone("SELECT * FROM model_discoveries WHERE catalog_id = ?", (catalog_id,))
        if r is None:
            raise KeyError(catalog_id)
        row = dict(r)
    if files is None:
        files = _release_files(db, catalog_id, network=network, fetch=fetch)
    sets = J.model_variants(files)
    state_of: Optional[dict[int, dict]] = None
    if presence is not None:
        from .presence import variant_key

        known = {v["key"]: v for s_ in presence.get("sets") or [] for v in s_["variants"]}
        state_of = {id(v): known.get(variant_key(v)) or {"state": "absent"}
                    for s_ in sets for v in s_["variants"]}
    vs = [v for s_ in sets for v in s_["variants"]]
    from . import file_set as FS

    try:
        parts = FS.official_parts(row, db=db, network=network, fetch=fetch) if vs else None
    except Exception:  # noqa: BLE001 — no parts answer is the old question, not an error
        parts = None
    # what has to sit in memory to run it: the variant AND every part it does
    # not fill itself
    speed = speed_fn or (_fit_speed(row) if vs else None)
    for v in vs:
        extra = FS.resident_bytes(parts, (f["path"] for f in v["files"]))
        v["speed"] = speed({**v, "bytes": v["bytes"] + extra}) if speed else "no"
    # ONE choice set per model the release ships, in model_variants' order
    # (the newest version of its main line first). The first set keeps the
    # plain ids and holds the recommendation — only when its line leads alone
    # (``lead``: more main files than any other line); two lines that tie get
    # no recommendation, the owner picks (S3: a stated rule, never bytes).
    # Another set's ids carry its model's words, and every label names its
    # model when there are several.
    many = len(sets) > 1
    options: list[dict] = []
    for n, s_ in enumerate(sets):
        offer = [v for v in s_["variants"]
                 if state_of is None or state_of[id(v)]["state"] == "absent"]
        picks = _pick(offer)
        if len(picks) == 1:
            picks = [("only", picks[0][1])]
        ids = [i for i, _ in picks]
        rec = None
        if n == 0 and (not many or s_.get("lead")):
            rec = ("balanced" if "balanced" in ids
                   else "best" if "best" in ids and dict(picks)["best"]["speed"] == "fast"
                   else ids[0] if ids else None)
        opts = [_option(i if n == 0 else f"{i}:{s_['label']}", v,
                        recommended=(i == rec), parts=parts,
                        model=s_["label"] if many else None) for i, v in picks]
        if state_of is not None:
            for o in opts:
                o.update(presence="absent", offer="download", here=False)
            count: dict[str, int] = {}
            for v in s_["variants"]:
                pv = state_of[id(v)]
                st = pv["state"]
                if st == "absent":
                    continue
                k = count.get(st, 0)
                count[st] = k + 1
                o = _option("only", v, recommended=False, parts=parts,
                            model=s_["label"] if many else None)
                words = " ".join(w for w in (v["precision"].lower(), gb_text(v["bytes"])) if w)
                face, tail = PRESENCE_WORDS[st]
                o.update(id=f"{st}{k}" if n == 0 else f"{st}{k}:{s_['label']}",
                         presence=st, offer=PRESENCE_OFFER[st], here=st == "here",
                         quality=face,
                         label=" · ".join(x for x in ((s_["label"] if many else None), words)
                                          if x) + f" — {tail}")
                if st == "parked" and pv.get("parked"):
                    o["bring_back"] = {"name": pv["parked"].get("name"),
                                       "rel": pv["parked"].get("rel")}
                opts.append(o)
        options += opts
    offered = [o for o in options if o.get("offer", "download") == "download"]
    out = {
        "catalog_id": catalog_id,
        "ask_quality": len(offered) > 1,
        "quality": {
            "question": QUALITY_QUESTION,
            "options": options,
            "basis": ("Sizes are the files the source lists; speed is okuro's estimate "
                      "for this machine. A bigger file of the same model keeps more "
                      "precision."
                      + (f" Sizes include {parts['basis']}, unless already here."
                         if parts else "")),
        },
        "download": {"question": DOWNLOAD_QUESTION, "ask_label": ASK_LABEL,
                     "ask_note": ASK_NOTE,
                     # a file whose size nobody lists cannot be covered by a cap
                     "recommended": ("allow" if offered and not any(
                         o["parts_unsized"] for o in offered if o["recommended"]) else "ask"),
                     "covers": COVERS},
    }
    if not options:
        out["download"]["unknown"] = ("okuro cannot read this model's files yet — it does "
                                      "not know the download size, so it asks you first.")
    elif not offered:
        marks = {o.get("presence") for o in options}
        out["download"]["here"] = (
            "Every version of it okuro can offer is already on this computer."
            if marks == {"here"} else
            "Nothing to download: every version of it is on this computer or on the "
            "cold store — copy it from there or bring it back.")
    return out


def chosen(catalog_id: str, quality: str, *, db=None,
           speed_fn: Optional[Callable[[dict], str]] = None,
           presence: Optional[dict] = None) -> dict:
    """The owner's quality choice as the onboarding request stores it:
    ``{choice, label, size_gb, precision, speed, files[{path, size_gb}]}``.
    Read from the STORED files (no network — the question fetched them).
    ValueError when ``quality`` is not one of the choices offered now — and,
    on the shadow sheet (``presence``), when it names a variant that is here,
    on the cold store or parked: those are never a download."""
    c = choices(catalog_id, db=db, network=False, speed_fn=speed_fn, presence=presence)
    opt = next((o for o in c["quality"]["options"] if o["id"] == quality), None)
    if opt is None:
        offered = ", ".join(o["id"] for o in c["quality"]["options"]) or "none"
        raise ValueError(f"quality {quality!r} is not offered for {catalog_id} "
                         f"(offered: {offered}) — open Try again")
    if opt.get("offer", "download") != "download":
        raise ValueError(f"{opt['label']}: not a download — "
                         + {"here": "it is already on this computer",
                            "cold": "copy it from the cold store",
                            "parked": "bring it back"}[opt["presence"]])
    return {k: opt[k] for k in ("label", "size_gb", "precision", "speed", "files")} | {
        "choice": opt["id"], "model": opt.get("model")}


__all__ = ["QUALITY_LABELS", "SPEED_WORDS", "QUALITY_QUESTION", "DOWNLOAD_QUESTION",
           "ASK_LABEL", "ASK_NOTE", "COVERS", "PRESENCE_OFFER", "PRESENCE_WORDS",
           "allow_gb", "choices", "chosen"]
