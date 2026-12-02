# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Who a prism motion deck is for — turn one recipient (okuro-people person,
#   optionally the channel it is sent through) into the reader's recipient.txt, the
#   reader's operations and per-topic knowledge from people (reader.json), the brand
#   that styles the deck and the design kit generated from that brand.
# index: Recipient | normalize | resolve_person | reader_text | reader_operations | source_topics | reader_topics |
#   brand_for | write_kit_for_brand | write_reader
# AGENT_HEADER_END -->
"""A recipient is ``{"person_id": ..., "channel_id": ...?}`` — the contract of the
people-NG RecipientPicker. A channel carries the sender's hat, the recipient's hat,
the register, the language and the brand (``okuro.peer.channels.channel_resolve``);
a bare person takes the brand of their primary hat's company, the same chain the
channel resolver ends in.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Recipient:
    person_id: str
    channel_id: str = ""

    def key(self) -> dict[str, str]:
        return {"person_id": self.person_id, "channel_id": self.channel_id}


def normalize(readers: list | None = None, recipients: list | None = None) -> list[Recipient]:
    """Readers given as names/ids and recipients given as picker objects, as one list."""
    out: list[Recipient] = []
    for r in recipients or []:
        if isinstance(r, dict) and str(r.get("person_id") or "").strip():
            out.append(Recipient(str(r["person_id"]).strip(), str(r.get("channel_id") or "").strip()))
        elif isinstance(r, str) and r.strip():
            out.append(Recipient(r.strip()))
    out += [Recipient(str(r).strip()) for r in readers or [] if str(r).strip()]
    seen, uniq = set(), []
    for r in out:
        if (r.person_id, r.channel_id) not in seen:
            seen.add((r.person_id, r.channel_id))
            uniq.append(r)
    return uniq


def _person_text(person: str) -> str:
    from okuro.peer.persons import person_get
    text = person_get(person)
    if text.startswith("Person not found"):
        raise ValueError(f"reader {person!r} is not in okuro-people")
    return text


def _channel_block(ch: dict[str, Any]) -> str:
    sender, rec = ch.get("sender") or {}, ch.get("recipient") or {}
    hat, brand, req = rec.get("hat") or {}, ch.get("brand") or {}, ch.get("role_requirements") or {}
    lines = [
        "## Channel — how this deck reaches the reader",
        f"- From: {sender.get('label', '?')} ({sender.get('role', '?')} at {sender.get('company_name', '?')})",
        f"- To: the reader as {hat.get('role', '?')} at {hat.get('company_name', '?')}" if hat else "- To: the reader, privately",
        f"- Relation: {ch.get('relation_label') or 'not set'}",
        f"- Register: {ch.get('register') or 'not set'}",
        f"- Language: {ch.get('language') or 'not set on the channel (decide it; see the method)'}",
        f"- Brand: {brand.get('brand_id') or 'none'} (rule: {brand.get('rule', 'none')})",
    ]
    if req:
        lines.append(f"- What this role needs: decides {req.get('decides', '?')}; information need: "
                     f"{req.get('information_need', '?')}; format: {req.get('format', '?')}")
    for w in ch.get("warnings") or []:
        lines.append(f"- Note: {w.get('message', w)}")
    for why in ch.get("why") or []:
        lines.append(f"- Why: {why}")
    return "\n".join(lines)


def reader_text(r: Recipient, channel: dict[str, Any] | None) -> str:
    """The reader file. ``channel`` is an AgentResolve (agent_view.agent_resolve),
    never the owner-level channel_resolve."""
    text = ("READER, from okuro-people. What is recorded is shown as recorded; anything not stated here is "
            "unknown, not a default. Nothing about this person may appear on screen or in speech.\n\n"
            + _person_text(r.person_id))
    if channel:
        text += "\n\n" + _channel_block(channel)
    return text


def _primary_brand(person_id: str) -> tuple[str, str]:
    from okuro.db import get_db
    row = get_db().fetchone(
        "SELECT c.brand_id, c.name FROM affiliations a JOIN companies c ON c.id = a.company_id "
        "WHERE a.person_id = ? AND a.status = 'active' ORDER BY a.is_primary DESC LIMIT 1", (person_id,))
    if not row or not row["brand_id"]:
        return "", "no channel picked; the reader's primary company has no brand bound"
    return row["brand_id"], f"no channel picked; the brand of the reader's primary company ({row['name']})"


def brand_for(r: Recipient, channel: dict[str, Any] | None) -> tuple[str, str]:
    """(brand_id or "", why)."""
    if channel:
        b = channel.get("brand") or {}
        return b.get("brand_id") or "", f"from the channel (rule: {b.get('rule', 'none')})"
    return _primary_brand(r.person_id)


def _logo(brand_id: str, background: str) -> Path | None:
    """The brand's SVG logo meant for this background (bg_target dark|light|both)."""
    from okuro.brand_assets.storage import list_assets
    from okuro.stage.brandkit import _luminance
    want = "dark" if _luminance(background) < .5 else "light"
    logos = [a for a in list_assets(brand_id=brand_id, kind="logo") if a.mime == "image/svg+xml"]
    for target in (want, "both"):
        for a in logos:
            if a.bg_target == target and Path(a.path).is_file():
                return Path(a.path)
    return None


def write_kit_for_brand(brand_id: str, out_dir: Path) -> tuple[Path | None, str]:
    """Generate the reader's design kit from the brand's design profile. (kit dir or None, rules text)."""
    from okuro.stack import resolve_brand
    from okuro.stage.brandkit import palette_tokens, write_kit
    brand = resolve_brand(brand_id) if brand_id else None
    if not brand:
        return None, ""
    design = (brand.get("slots") or {}).get("design") or {}
    design = design[0] if isinstance(design, list) and design else design
    profile = design.get("data") if isinstance(design, dict) else None
    rules = brand.get("description") or ""
    if not profile:
        return None, rules
    bg = palette_tokens(profile)["--bg"]
    kit = write_kit(out_dir, name=brand_id, label=brand.get("name") or brand_id, profile=profile, rules=rules,
                    logo_svg=_logo(brand_id, bg), logo_label=brand.get("name") or brand_id)
    return kit, rules


def reader_operations(person_id: str) -> dict[str, Any]:
    """What people says this reader asks for, as operations (people owns every rule: prism only asks).
    Frozen into the run at open, so every build of a run reads the same reader."""
    from okuro.peer.cognitive_profile import reader_operations_for_llm
    return reader_operations_for_llm(person_id) or {"ops": [], "fixed": [], "max_words": None}


def source_topics(text: str) -> list[str]:
    """The topics a source names itself: its numbered section headings ("3. OPTIONS, EFFORT ..."), without the
    parenthesised asides. People's text scan finds ~1/3 of a document's topics (its own measure); a source that
    names its sections says what the deck's topics are."""
    import re
    return [re.sub(r"\s*\(.*?\)", "", m.group(1)).strip()
            for m in re.finditer(r"^\d{1,2}\.\s+(\S.+)$", text, re.M)]


def reader_topics(person_id: str, text: str) -> list[dict[str, Any]]:
    """Per topic of ``text``: how deep, how much jargon, explain or skip, and on what basis — people's reader view.
    The source's own section topics when it names at least two; else people's scan of the text."""
    from okuro.peer.reader_view import reader_view
    keep = ("topic", "label", "basis", "depth", "jargon", "mode", "confidence")
    heads = source_topics(text)
    view = reader_view(person_id, topics=heads) if len(heads) >= 2 else reader_view(person_id, text=text)
    return [{k: t.get(k) for k in keep} for t in (view or {}).get("topics", [])]


def write_reader(rdir: Path, r: Recipient, *, run_kit: str = "") -> dict[str, Any]:
    """Write recipient.txt, reader.json (the reader's operations from people), and brand.txt + kit/ when
    the reader's brand has a design profile, into the reader folder; return the reader's run.json entry."""
    channel = None
    if r.channel_id:
        from okuro.peer.agent_view import agent_resolve
        from okuro.peer.channels import channel_resolve
        # recipient.txt is read by the authoring agent and a model fact-check:
        # the AGENT level of the channel (AgentResolve — no purpose, no owner-hat
        # notes, no profile counts, the container without its value-built
        # reasons via agent_view.agent_why; PEOPLE-NG G1, review m-1 class).
        channel = agent_resolve(channel_resolve(r.channel_id))
        person = (channel.get("recipient") or {}).get("person") or {}
        if person.get("id") and person["id"] != r.person_id:
            raise ValueError(f"channel {r.channel_id} goes to {person['id']}, not {r.person_id}")
    (rdir / "deck").mkdir(parents=True, exist_ok=True)
    (rdir / "recipient.txt").write_text(reader_text(r, channel))
    (rdir / "reader.json").write_text(json.dumps({"operations": reader_operations(r.person_id), "topics": []},
                                                 indent=1, ensure_ascii=False))
    brand_id, why = brand_for(r, channel)
    kit = None
    if not run_kit and brand_id:
        kit, rules = write_kit_for_brand(brand_id, rdir / "kit")
        if rules or kit:
            (rdir / "brand.txt").write_text(
                f"BRAND {brand_id} — {why}.\nThe deck's design kit is generated from this brand"
                + (" (kit/)." if kit else "; the brand has no design profile, so okuro's neutral kit is used.")
                + "\nThe brand's own rules, binding for colour, type and logo:\n\n" + rules.strip() + "\n")
    return {**r.key(), "brand_id": brand_id, "brand_why": why, "kit": str(kit) if kit else "",
            "language": (channel or {}).get("language") or "", "register": (channel or {}).get("register") or ""}


def resolve_person(person: str) -> tuple[str, str]:
    """(person id, display name) for an id or an exact display name; refuses an unknown reader."""
    from okuro.db import get_db
    db = get_db()
    row = db.fetchone("SELECT id, display_name FROM persons WHERE id = ?", (person,)) or db.fetchone(
        "SELECT id, display_name FROM persons WHERE lower(display_name) = lower(?)", (person,))
    if not row:
        raise ValueError(f"reader {person!r} is not in okuro-people")
    return row["id"], row["display_name"] or row["id"]
