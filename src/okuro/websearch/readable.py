# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: HTML → readable text (title + main text) with the stdlib parser —
#   drops scripts, navigation, forms and HIDDEN elements, prefers <main> /
#   <article>, keeps headings and list structure as plain-text markers.
# index:
#   imports
#   constants
#   class _Extractor
#   def extract
# AGENT_HEADER_END -->
"""Readable text from an HTML page, dependency-free.

okuro's core dependencies carry no readability library, and web_fetch needs
only "what would a person read here": the title and the main text. The
stdlib ``html.parser`` is enough for that.

Hidden text is dropped on purpose. ``display:none`` / ``hidden`` /
``aria-hidden`` blocks are invisible to a person and are the classic carrier
for instructions aimed at an agent reading the page — a reader-mode view that
keeps them would hand an injection straight to the model.
"""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser
from typing import Optional

#: Subtrees whose text is never content.
_SKIP = frozenset({
    "script", "style", "noscript", "template", "svg", "canvas", "iframe",
    "object", "embed", "nav", "footer", "aside", "form", "button", "select",
    "option", "textarea", "dialog",
})
_SKIP_ROLES = frozenset({"navigation", "banner", "contentinfo", "search", "dialog", "menu"})
_BLOCK = frozenset({
    "p", "div", "section", "article", "main", "header", "br", "hr", "li", "ul",
    "ol", "dl", "dt", "dd", "table", "tr", "blockquote", "pre", "figure",
    "figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "address", "details",
    "summary",
})
_VOID = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_WS = re.compile(r"[ \t\r\f\v]+")


def _hidden(attrs: dict) -> bool:
    if "hidden" in attrs:
        return True
    if (attrs.get("aria-hidden") or "").strip().lower() == "true":
        return True
    return bool(_HIDDEN_STYLE.search(attrs.get("style") or ""))


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []  # (tag, opened a skip region)
        self.skip_depth = 0
        self.main_depth = 0
        self.all: list[str] = []
        self.main: list[str] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.og_title: Optional[str] = None
        self.description: Optional[str] = None
        self.h1: Optional[str] = None
        self._h1_buf: Optional[list[str]] = None

    # ── helpers ──
    def _emit(self, text: str) -> None:
        self.all.append(text)
        if self.main_depth:
            self.main.append(text)

    def handle_starttag(self, tag, attrs_list):
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        tag = tag.lower()
        if tag == "meta":
            prop = (attrs.get("property") or attrs.get("name") or "").lower()
            if prop == "og:title" and attrs.get("content"):
                self.og_title = attrs["content"]
            elif prop in ("description", "og:description") and attrs.get("content") and not self.description:
                self.description = attrs["content"]
            return
        if tag == "title":
            self.in_title = True
            return
        if tag in _VOID:
            if tag in ("br", "hr") and not self.skip_depth:
                self._emit("\n")
            return
        opens_skip = (
            tag in _SKIP
            or (attrs.get("role") or "").lower() in _SKIP_ROLES
            or _hidden(attrs)
        )
        if opens_skip:
            self.skip_depth += 1
        self.stack.append((tag, opens_skip))
        if self.skip_depth:
            return
        if tag in ("main", "article") or (attrs.get("role") or "").lower() == "main":
            self.main_depth += 1
            self.stack[-1] = (tag + "#main", opens_skip)
        if tag in _BLOCK:
            self._emit("\n")
        if re.fullmatch(r"h[1-6]", tag):
            self._emit("#" * int(tag[1]) + " ")
            if tag == "h1" and self.h1 is None:
                self._h1_buf = []
        elif tag == "li":
            self._emit("- ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self.in_title = False
            return
        if tag in _VOID:
            return
        # pop to the matching open tag (tolerates unclosed children)
        for i in range(len(self.stack) - 1, -1, -1):
            name, opened = self.stack[i]
            if name.split("#")[0] == tag:
                for name2, opened2 in self.stack[i:]:
                    if opened2:
                        self.skip_depth -= 1
                    if name2.endswith("#main"):
                        self.main_depth -= 1
                del self.stack[i:]
                break
        else:
            return
        if self.skip_depth:
            return
        if tag == "h1" and self._h1_buf is not None:
            self.h1 = " ".join("".join(self._h1_buf).split())
            self._h1_buf = None
        if tag in _BLOCK:
            self._emit("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.skip_depth:
            return
        if self._h1_buf is not None:
            self._h1_buf.append(data)
        self._emit(data)


def _tidy(chunks: list[str]) -> str:
    text = "".join(chunks)
    lines = []
    for raw in text.split("\n"):
        line = _WS.sub(" ", raw).strip()
        if line in ("-", "#", "##", "###", "####", "#####", "######"):
            continue
        if line or (lines and lines[-1]):
            lines.append(line)
    out: list[str] = []
    for i, line in enumerate(lines):
        if out and line and line == out[-1]:  # menus repeated for mobile
            continue
        # a list reads as a list: no blank line between two items
        if not line and out and out[-1].startswith("- ") and i + 1 < len(lines) \
                and lines[i + 1].startswith("- "):
            continue
        out.append(line)
    return "\n".join(out).strip()


def extract(html_text: str) -> tuple[str, str]:
    """``(title, text)`` of an HTML document."""
    parser = _Extractor()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:  # noqa: BLE001 — a broken page still yields what parsed
        pass
    main = _tidy(parser.main)
    body = main if len(main) >= 200 else _tidy(parser.all)
    if not body and parser.description:
        body = unescape(parser.description).strip()
    title = " ".join("".join(parser.title_parts).split()) or (parser.og_title or "").strip() or (parser.h1 or "")
    return unescape(title), body
