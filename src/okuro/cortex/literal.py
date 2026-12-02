# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Literal (ripgrep / Python) code search that excludes exactly what the cortex index excludes.
# index:
#   imports
#   LINE_EXCERPT_CHARS, EXCERPT_CONTEXT_CHARS | def excerpt
#   def matcher_for
#   def py_grep
#   def search
# AGENT_HEADER_END -->
"""Literal code search under cortex's exclusion rules.

cortex_search_code used to run ``rg <query> <root>`` raw: rg applies
.gitignore only inside git checkouts and knows nothing of cortex's rules, so
outside a checkout it walked straight into node_modules (27,190 of 133,750
files searched on 2026-10-06 were ones the index excludes). One rule applied
on one retrieval path and not the other. Every literal-search surface (MCP tool, legacy stdio server, HTTP
API) now calls :func:`search`, which asks the same
:class:`~okuro.cortex.exclusions.ExclusionMatcher` the indexer walks with.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Optional

from .exclusions import ExclusionMatcher, build_matcher, rg_exclusion_args, rg_keep_args

HAS_RG = shutil.which("rg") is not None

_FALLBACK_MAX_FILE_BYTES = 1_000_000

#: A matched line longer than this is DATA, not code — minified JS, a base64
#: image inside a self-contained research page. Measured 2026-11-25: one such
#: line was 27,912,167 chars, and returning it whole made a single
#: cortex_search_code reply big enough for Claude Code to drop the okuro
#: connection. Real source lines sit far below this.
LINE_EXCERPT_CHARS = 2_000

#: Chars kept on each side of the match when a line is cut to an excerpt.
EXCERPT_CONTEXT_CHARS = 200


def excerpt(text: str, start: int, end: int) -> dict:
    """``{text}`` for a normal line; for a line over :data:`LINE_EXCERPT_CHARS`,
    the match with :data:`EXCERPT_CONTEXT_CHARS` either side, marked with
    ``excerpt: True`` and the full ``line_chars``. ``start``/``end`` are CHAR
    offsets of the first match in ``text``."""
    if len(text) <= LINE_EXCERPT_CHARS:
        return {"text": text}
    lo = max(0, start - EXCERPT_CONTEXT_CHARS)
    hi = min(len(text), end + EXCERPT_CONTEXT_CHARS)
    cut = ("…" if lo > 0 else "") + text[lo:hi] + ("…" if hi < len(text) else "")
    return {"text": cut, "excerpt": True, "line_chars": len(text)}


def _char_span(text: str, byte_start: int, byte_end: int) -> tuple[int, int]:
    """rg reports submatch offsets in UTF-8 BYTES; the excerpt cuts chars."""
    raw = text.encode("utf-8", "surrogatepass")
    start = len(raw[:byte_start].decode("utf-8", "ignore"))
    return start, start + len(raw[byte_start:byte_end].decode("utf-8", "ignore"))


def matcher_for(base: Path, anchor: Optional[Path] = None) -> ExclusionMatcher:
    """The matcher that decides for paths under ``base``.

    ``anchor`` is the tree the caller scoped to (a registered root, a worktree).
    Without one, the registered root owning ``base`` is used — the matcher the
    indexer built for that root — unless ``base`` itself lies in an excluded
    part of it: a path the caller named explicitly is searched as its own tree.
    """
    if anchor is None:
        anchor = base
        try:
            from .roots import registered_roots

            owners = [
                Path(str(r.path)) for r in registered_roots()
                if base == Path(str(r.path)) or base.is_relative_to(Path(str(r.path)))
            ]
        except Exception:  # noqa: BLE001 — no registry: the scope is its own tree
            owners = []
        if owners:
            owner = max(owners, key=lambda p: len(p.parts))
            m = build_matcher(owner)
            scope_dir = base.parent if base.is_file() else base
            if scope_dir == owner or m.reaches(scope_dir.relative_to(owner)):
                return m
    return build_matcher(anchor)


def py_grep(query: str, base: Path, max_matches: int,
            matcher: ExclusionMatcher) -> list[dict]:
    """Python fallback for ``rg --json``, walking as the indexer walks."""
    import os

    try:
        pattern = re.compile(query)
    except re.error:
        pattern = re.compile(re.escape(query))

    def _files():
        if base.is_file():
            yield base
            return
        for dirpath, dirnames, filenames in os.walk(base, onerror=lambda _e: None):
            dirnames[:] = matcher.prune_dirs(dirpath, dirnames)
            for fn in filenames:
                yield Path(dirpath) / fn

    matches: list[dict] = []
    for fp in _files():
        if len(matches) >= max_matches:
            break
        if not _admitted(fp, matcher):
            continue
        try:
            if fp.stat().st_size > _FALLBACK_MAX_FILE_BYTES:
                continue
            with open(fp, "r", errors="ignore") as f:
                for i, line in enumerate(f, 1):
                    hit = pattern.search(line)
                    if hit:
                        matches.append({"path": str(fp), "line": i,
                                        **excerpt(line.rstrip("\n"), *hit.span())})
                        if len(matches) >= max_matches:
                            break
        except (OSError, UnicodeDecodeError):
            continue
    return matches


def _admitted(fp: Path, matcher: ExclusionMatcher) -> bool:
    try:
        rel = fp.relative_to(matcher.root)
    except ValueError:
        return True  # outside the matcher's tree: nothing here to decide on
    return matcher.admits(rel)


def search(query: str, base: Path, want: int, *,
           anchor: Optional[Path] = None, timeout: float = 30) -> list[dict]:
    """Up to ``want`` literal matches under ``base`` that cortex does not exclude.

    Each match is ``{path, line, text}``; a line over
    :data:`LINE_EXCERPT_CHARS` comes back as an excerpt around the first match
    with ``excerpt: True`` and ``line_chars`` (:func:`excerpt`). rg is told to skip the denied
    directory names up front (cheap); every hit is then checked against the
    matcher, so the deny-spec and keep-list answer exactly as they do for the
    index. A second pass reaches keep-listed files rg's own .gitignore
    handling would skip. Raises ``subprocess.TimeoutExpired`` on
    an rg timeout so a caller can report it.
    """
    if want <= 0:
        return []
    matcher = matcher_for(base, anchor)
    if not HAS_RG:
        return py_grep(query, base, want, matcher)

    # -m/--max-count is PER FILE, not a total: the count is kept here.
    got: list[dict] = []
    seen: set = set()
    for extra in ([], rg_keep_args()):
        if len(got) >= want:
            break
        cmd = ["rg", "--json", "-m", str(want), *rg_exclusion_args(), *extra,
               "--", query, str(base)]
        for line in _rg_lines(cmd, timeout):
            if len(got) >= want:
                break
            try:
                obj = json.loads(line)
                if obj.get("type") != "match":
                    continue
                d = obj["data"]
                p = d["path"]["text"]
                key = (p, d["line_number"])
                if key in seen or not _admitted(Path(p), matcher):
                    continue
                seen.add(key)
                text = d["lines"]["text"].rstrip("\n")
                subs = d.get("submatches") or [{"start": 0, "end": 0}]
                start, end = _char_span(text, subs[0]["start"], subs[0]["end"])
                got.append({"path": p, "line": d["line_number"],
                            **excerpt(text, start, end)})
            except (json.JSONDecodeError, KeyError):
                continue
    return got


def _rg_lines(cmd: list[str], timeout: float):
    """rg's JSON lines, one at a time, never its whole output at once.

    ``rg --json`` ignores ``--max-columns`` and prints every matched line in
    full (measured with ripgrep 15.1.0: a 27.9 MB line came back whole), so
    reading all of stdout first held every such line in memory together.
    Streaming holds one. Stops rg as soon as the caller stops reading. Raises
    ``subprocess.TimeoutExpired`` when rg runs past ``timeout``.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True)
    timed_out = threading.Event()

    def _expire() -> None:
        timed_out.set()
        proc.kill()

    timer = threading.Timer(timeout, _expire)
    timer.start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            yield line
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
    if timed_out.is_set():
        raise subprocess.TimeoutExpired(cmd, timeout)
