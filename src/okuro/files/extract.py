# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Turn one uploaded file into text UNITS with locators — pages of a
#   PDF, slides of a deck (with speaker notes), paragraphs of a document, two
#   minute windows of speech in a sound or video file, the caption of an
#   image. Everything is read from the stored original; nothing here writes to
#   the brain (an image's caption lands in the shared caption cache).
# index: kinds | class Unit | class Extraction | def kind_for | def document_title | def extract |
#        _utf8_safe | _dispatch | reader identity: def reader_for | def reader_stamp |
#        _read_text | _read_pdf | _out_of_memory | _pdf_unreadable | _damaged | _open_zip |
#        _check_expansion | _read_ooxml_slides | _read_ooxml_doc |
#        _read_odf | _convert_legacy | _transcribe | _read_image
# AGENT_HEADER_END -->
"""File → units.

Why units and not one blob of text: a hit in a 90-minute recording is useful
only with its timestamp, a hit in a deck only with its slide number. The unit
is what gets embedded, and its locator is what gets shown.

What reads what — all local, nothing leaves the machine (SYS-LAN), with ONE
exception named on its line:

    text      .md .txt .rst .org .csv .json .yaml .html …   stdlib
    document  .pdf                                          pypdf, pdfplumber as the per-page fallback
              .docx .odt                                    stdlib zipfile + xml (OOXML / ODF are zipped XML)
              .doc .rtf                                     LibreOffice headless → .docx, then as above
    slides    .pptx .odp                                    stdlib zipfile + xml, speaker notes included
              .ppt                                          LibreOffice headless → .pptx, then as above
    audio     .mp3 .wav .m4a .ogg .flac .opus .aac …        faster-whisper (the recogniser dictation uses)
    video     .mp4 .mkv .mov .webm .avi …                   ffmpeg → 16 kHz mono wav → faster-whisper
    image     .png .jpg .jpeg .webp .gif                    okuro.vision.describe_image: this computer's
                                                            vision engine; with none, the bridge's cloud
                                                            vision route — the one reader that MAY leave
                                                            the machine (caption_images=false prevents it)

python-pptx / python-docx are deliberately NOT used: the convention bans
Microsoft-format dependencies (memory 50b49e1c), and the formats are zipped
XML that the standard library opens fine. Reading them is allowed; producing
them is not — this module only reads.
"""

from __future__ import annotations

import html
import io
import logging
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from xml.etree import ElementTree as ET

from okuro.units import GB, MB

log = logging.getLogger(__name__)


class ExtractError(RuntimeError):
    """The file could not be read into text. The message names what is missing."""


class ReadDeferred(ExtractError):
    """Not read because THIS read ran out of budget (the caption cap was
    reached) — not the reader's verdict. The store stamps it ``<reader>@deferred``,
    never equal to a real stamp, so the next read with budget takes it up.
    A CHOICE (captioning off, cloud not opted into) is a verdict for these
    inputs and is a plain ExtractError: the stamp's environment carries the
    policy, so changing it is what re-triggers the read."""


# --- kinds -----------------------------------------------------------------

_TEXT_EXT = {".md", ".markdown", ".txt", ".text", ".rst", ".org", ".csv", ".tsv",
             ".json", ".yaml", ".yml", ".toml", ".html", ".htm", ".xml", ".log"}
_PDF_EXT = {".pdf"}
_DOC_OOXML_EXT = {".docx"}
_DOC_ODF_EXT = {".odt"}
_DOC_LEGACY_EXT = {".doc", ".rtf"}
_SLIDES_OOXML_EXT = {".pptx"}
_SLIDES_ODF_EXT = {".odp"}
_SLIDES_LEGACY_EXT = {".ppt"}
_AUDIO_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".oga", ".flac", ".opus", ".aac", ".wma", ".aiff", ".aif"}
_VIDEO_EXT = {".mp4", ".m4v", ".mkv", ".mov", ".webm", ".avi", ".mpg", ".mpeg", ".wmv", ".ts"}
#: The bridge's vision seam accepts exactly these (okuro.bridge.vision.IMAGE_SUFFIXES).
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_IMAGE_MIME = {"image/png", "image/jpeg", "image/webp", "image/gif"}

_ARCHIVE_EXT = {".zip"}

KINDS = ("text", "document", "slides", "audio", "video", "image", "archive", "folder")
#: Kinds that hold other files instead of text; the store expands them.
CONTAINER_KINDS = ("archive", "folder")

#: One speech unit covers this many seconds — about 300 words, one embed chunk.
SPEECH_WINDOW_S = 120.0

#: LibreOffice gets this long to convert one legacy file.
_SOFFICE_TIMEOUT_S = 180


def kind_for(filename: str, mime: Optional[str] = None) -> Optional[str]:
    """The unit kind a file will be read as, or None when nothing here reads it."""
    ext = Path(filename or "").suffix.lower()
    if ext in _ARCHIVE_EXT:
        return "archive"
    if ext in _TEXT_EXT:
        return "text"
    if ext in _PDF_EXT | _DOC_OOXML_EXT | _DOC_ODF_EXT | _DOC_LEGACY_EXT:
        return "document"
    if ext in _SLIDES_OOXML_EXT | _SLIDES_ODF_EXT | _SLIDES_LEGACY_EXT:
        return "slides"
    if ext in _AUDIO_EXT:
        return "audio"
    if ext in _VIDEO_EXT:
        return "video"
    if ext in _IMAGE_EXT:
        return "image"
    m = (mime or "").lower()
    if m.startswith("text/"):
        return "text"
    if m == "application/pdf":
        return "document"
    if m.startswith("audio/"):
        return "audio"
    if m.startswith("video/"):
        return "video"
    if m in _IMAGE_MIME:
        return "image"
    return None


def supported_extensions() -> list[str]:
    return sorted(_TEXT_EXT | _PDF_EXT | _DOC_OOXML_EXT | _DOC_ODF_EXT | _DOC_LEGACY_EXT
                  | _SLIDES_OOXML_EXT | _SLIDES_ODF_EXT | _SLIDES_LEGACY_EXT
                  | _AUDIO_EXT | _VIDEO_EXT | _IMAGE_EXT | _ARCHIVE_EXT)


# --- reader identity ---------------------------------------------------------
#
# A stored read result must know WHICH reader produced it, or nothing can tell
# that a failed read is worth another try once the reader changed. The stamp is
# per reader: the source of okuro's modules on that read path, the installed
# versions of its libraries, and the one environment fact that decides whether
# it can read at all (a vision engine, LibreOffice, the speech recogniser).
#
# Source is hashed ONCE, at import: the stamp describes the code this process
# runs, not what a deploy has since put on disk. extract.py is part of every
# reader, so an edit to any reader marks every failed file stale — accepted:
# re-reads are capped, and a per-function hash would break on every refactor.

_COMMON_MODULES = ("okuro.files.extract", "okuro.resonance.ingest")   # read + evidence write
_READERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # reader: (extra okuro modules, distributions)
    "text": ((), ()),
    "pdf": ((), ("pypdf", "pdfplumber")),
    "ooxml": ((), ()),
    "odf": ((), ()),
    "legacy": ((), ()),
    "speech": (("okuro.voice.whisper_cpu",), ("faster-whisper",)),
    "image": (("okuro.vision.describe",), ()),
}


def _source_digest(module: str) -> str:
    import hashlib
    import importlib.util

    try:
        spec = importlib.util.find_spec(module)
        data = Path(spec.origin).read_bytes() if spec and spec.origin else b""
    except Exception:  # noqa: BLE001 — an unreadable module is "unknown", not a crash
        data = b""
    return hashlib.sha256(data).hexdigest()[:16]


def _dist_version(dist: str) -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(dist)
    except PackageNotFoundError:
        return "absent"


_CODE: dict[str, str] = {m: _source_digest(m) for m in
                         {*_COMMON_MODULES, *(m for mods, _ in _READERS.values() for m in mods)}}
_LIBS: dict[str, str] = {d: _dist_version(d) for _, dists in _READERS.values() for d in dists}


def reader_for(filename: str, mime: Optional[str] = None) -> Optional[str]:
    """The reader :func:`extract` will use — the same dispatch, no read."""
    kind = kind_for(filename, mime)
    if kind is None or kind in CONTAINER_KINDS:
        return None
    ext = Path(filename).suffix.lower()
    if kind in ("text", "image"):
        return kind
    if ext in _PDF_EXT or (kind == "document" and ext not in _DOC_OOXML_EXT | _DOC_ODF_EXT | _DOC_LEGACY_EXT):
        return "pdf"
    if ext in _DOC_OOXML_EXT | _SLIDES_OOXML_EXT:
        return "ooxml"
    if ext in _DOC_ODF_EXT | _SLIDES_ODF_EXT:
        return "odf"
    if ext in _DOC_LEGACY_EXT | _SLIDES_LEGACY_EXT:
        return "legacy"
    return "speech"


def _environment(reader: str) -> str:
    """The fact that decides whether this reader can read at all, right now."""
    try:
        if reader == "image":
            from okuro.vision.describe import _cloud_provider, _local_engine, cloud_captions_allowed

            cloud = _cloud_provider() if cloud_captions_allowed() else None
            return f"vision={_local_engine() or 'none'}|cloud={cloud[0] if cloud else 'none'}"
        if reader == "legacy":
            return f"soffice={bool(shutil.which('soffice') or shutil.which('libreoffice'))}"
        if reader == "speech":
            from okuro.voice import whisper_cpu

            return f"whisper={bool(whisper_cpu.is_available())}"
    except Exception as exc:  # noqa: BLE001 — unknown environment is its own state
        return f"env-error={type(exc).__name__}"
    return ""


def reader_stamp(filename: str, mime: Optional[str] = None) -> Optional[str]:
    """``"<reader>@<12 hex>"`` — changes when the read path's code, its libraries
    or its environment change. None for containers and unreadable types."""
    import hashlib

    reader = reader_for(filename, mime)
    if reader is None:
        return None
    mods, dists = _READERS[reader]
    parts = [f"{m}={_CODE.get(m, '')}" for m in (*_COMMON_MODULES, *mods)]
    parts += [f"{d}={_LIBS.get(d, '')}" for d in dists]
    parts.append(_environment(reader))
    return f"{reader}@{hashlib.sha256('|'.join(parts).encode()).hexdigest()[:12]}"


# --- result shape ----------------------------------------------------------

@dataclass
class Unit:
    locator: Optional[str]      # 'page 3' · 'slide 7' · '00:12:00' · None
    text: str


@dataclass
class Extraction:
    kind: str
    extractor: str               # which reader produced this
    extractor_version: str
    units: list[Unit] = field(default_factory=list)
    meta: dict = field(default_factory=dict)   # pages / slides / duration_s / language

    @property
    def text(self) -> str:
        """The whole document as one markdown body, locators as headings."""
        parts = []
        for u in self.units:
            parts.append(f"## {u.locator}\n\n{u.text}" if u.locator else u.text)
        return "\n\n".join(parts).strip()


# --- dispatch --------------------------------------------------------------

# --- the document's own title (todo a82de6e2) -----------------------------
#
# Readers put what the FILE says its title is in ``meta``: ``title`` from the
# format's metadata (PDF /Title, OOXML docProps/core.xml and ODF meta.xml
# dc:title, HTML <title>), ``heading`` from its first heading (markdown ``#``,
# HTML <h1>). files.store names a file from these at ingest, the filename only
# when neither is a real title. A path was the title before — corpus ingest
# wrote '<source>/<folder> — <filename>' and the Files list cut it apart with
# display heuristics (lib/file-display.ts).

#: What a tool writes when the author wrote no title — never the document's name.
_PLACEHOLDER_TITLES = frozenset({
    "untitled", "untitled document", "no title", "title", "document", "new document",
    "presentation", "powerpoint presentation", "slide 1",
})
_TOOL_PREFIX_RE = re.compile(r"^(microsoft (word|powerpoint|excel)|untitled)\s*-\s*|^pii\s*:",
                             re.IGNORECASE)
_FILENAME_LIKE_RE = re.compile(
    r"\.(pdf|docx?|pptx?|odt|odp|rtf|tex|dvi|ps|indd|indb|qxd|qxp|vp|fm|txt|md|html?)$",
    re.IGNORECASE)
_LETTERS_RE = re.compile(r"[^\W\d_]{2}")
#: A typesetter's job id: one token with a digit or an underscore (HEDP_A_965823_O,
#: JMR6A), or any run of five digits (RSW347850 137..160) — measured 2026-11-28
#: in the PDF /Title of 7 of the 123 corpus papers that carry one.
_PRODUCTION_ID_RE = re.compile(r"^\S*[\d_]\S*$|\d{5}")
#: files.store keeps a title to this length.
TITLE_MAX = 200


def _plausible_title(raw: object) -> Optional[str]:
    t = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not 3 <= len(t) <= TITLE_MAX or t.lower() in _PLACEHOLDER_TITLES:
        return None
    if (_TOOL_PREFIX_RE.match(t) or _FILENAME_LIKE_RE.search(t) or _PRODUCTION_ID_RE.search(t)
            or not _LETTERS_RE.search(t)):
        return None   # a tool's stamp, a filename, a job id or a date — not a name
    return t


#: Words that say nothing about WHICH work a file is — they never count as a shared word.
_NAME_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "into", "onto", "that", "this", "these", "those",
    "are", "was", "were", "its", "our", "your", "their", "about", "over", "under", "via",
    "per", "not", "but", "than", "then", "how", "why", "what", "who", "when", "where",
    "does", "can", "all", "any", "out", "upon", "between", "among", "final", "draft", "copy",
})
_NAME_WORD_RE = re.compile(r"[^\W\d_]{3,}")
#: A filename names the work only with at least this many words of its own — a
#: '<year>_<author>_<title-slug>.pdf' does ('2025-02_google_accelerating-scientific-
#: discovery-with-co-scientist.pdf': 5), a 'notes-07.md' or 'page.html' does not, and
#: there the found title is the only name the file has.
_NAMING_WORDS = 3


def _name_words(text: str) -> set[str]:
    return {w for w in _NAME_WORD_RE.findall(text.lower()) if w not in _NAME_STOPWORDS}


def _shares_a_word(title_words: set[str], name_words: set[str]) -> bool:
    """One word in common, or one the start of the other (goal / goals, achieve /
    achievement) when the shorter has four letters or more."""
    for a in title_words:
        for b in name_words:
            short, long_ = sorted((a, b), key=len)
            if a == b or (len(short) >= 4 and long_.startswith(short)):
                return True
    return False


def _fits_the_filename(title: str, filename: Optional[str]) -> bool:
    """False when the filename names the work and the title shares no word with it.

    A tool's working stamp passes every check above: the co-scientist paper's PDF
    /Title is '[CoS] Nature revision AAP' (todo 13190310). The filename the owner
    saved it under names the paper, the stamp names nothing in it, so the stamp is
    not the paper's name. A title that shares a word stays even when it is not the
    filename's work: 2006_gollwitzer_implementation-intentions-….pdf really holds
    Toli, Webb & Hardy (2015) 'Does forming implementation intentions help people
    with mental health problems to achieve goals? …' (its page 1, read 2026-11-28),
    and that metadata title is the right one — the filename is what is wrong.
    """
    if not filename:
        return True
    name = _name_words(Path(filename).stem)
    if len(name) < _NAMING_WORDS:
        return True
    return _shares_a_word(_name_words(title), name)


def document_title(ex: Extraction, *, filename: Optional[str]) -> Optional[str]:
    """The title a document carries itself — its metadata title, else its first
    heading — or None when it has neither, or only a placeholder, or only titles
    that share no word with a ``filename`` that names the work (the caller then
    falls back to the filename's title). ``filename`` is required so no caller can
    skip the check by accident; pass None only where there is no filename."""
    for key in ("title", "heading"):
        if (title := _plausible_title(ex.meta.get(key))) and _fits_the_filename(title, filename):
            return title
    return None


def extract(path: Path, *, filename: str, mime: Optional[str] = None) -> Extraction:
    """Read ``path`` (the stored original) as ``filename`` says it should be read.

    ``path`` is the blob — its name is a hash — so the kind comes from
    ``filename`` and ``mime``, never from the path.

    Every reader's output passes :func:`_utf8_safe` here, once, so no reader
    can hand the store text it refuses to write.
    """
    out = _dispatch(path, filename=filename, mime=mime)
    replaced = 0
    for u in out.units:
        safe = _utf8_safe(u.text)
        replaced += safe.count("�") - u.text.count("�")
        u.text = safe
    if replaced:
        # a repair, not a silent loss: the count is stored with the file
        out.meta["unicode_replaced"] = replaced
        log.warning("%s: %d unencodable character(s) replaced with U+FFFD", filename, replaced)
    return out


def _utf8_safe(text: str) -> str:
    """Make ``text`` encodable as UTF-8 without losing what can be kept.

    A PDF with a broken ToUnicode map can make pypdf emit UTF-16 surrogates —
    a pair in reverse order for a math glyph (Stanford AI Index 2026, page
    135: ``\\udf0f\\ud835``). UTF-8 refuses them, and the store refused the
    WHOLE document over two characters. Round-tripping through UTF-16 joins
    any well-ordered pair into its real character and turns each lone half
    into U+FFFD.
    """
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _dispatch(path: Path, *, filename: str, mime: Optional[str]) -> Extraction:
    kind = kind_for(filename, mime)
    if kind in CONTAINER_KINDS:
        raise ExtractError(f"'{filename}' is a container — okuro.files.store expands it")
    if kind is None:
        raise ExtractError(
            f"no reader for '{filename}' — supported: {', '.join(supported_extensions())}")
    ext = Path(filename).suffix.lower()
    if kind == "text":
        return _read_text(path, ext)
    if kind == "image":
        return _read_image(path, filename)
    if ext in _PDF_EXT or (kind == "document" and ext not in _DOC_OOXML_EXT | _DOC_ODF_EXT | _DOC_LEGACY_EXT):
        return _read_pdf(path)
    try:
        if ext in _DOC_OOXML_EXT:
            return _read_ooxml_doc(path)
        if ext in _SLIDES_OOXML_EXT:
            return _read_ooxml_slides(path)
        if ext in _DOC_ODF_EXT | _SLIDES_ODF_EXT:
            return _read_odf(path, kind)
        if ext in _DOC_LEGACY_EXT | _SLIDES_LEGACY_EXT:
            target = "pptx" if kind == "slides" else "docx"
            with tempfile.TemporaryDirectory(prefix="okuro-files-") as tmp:
                converted = _convert_legacy(path, filename, target, Path(tmp))
                out = _read_ooxml_slides(converted) if kind == "slides" else _read_ooxml_doc(converted)
            out.extractor = f"soffice+{out.extractor}"
            return out
    except _DAMAGED_ZIPPED_XML as exc:
        raise ExtractError(_damaged(ext.lstrip("."), exc)) from exc
    return _transcribe(path, kind, ext)


# --- text ------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")


_HTML_TITLE_RE = re.compile(r"(?is)<title\b[^>]*>(.*?)</title>")
_HTML_H1_RE = re.compile(r"(?is)<h1\b[^>]*>(.*?)</h1>")
_MD_HEADING_RE = re.compile(r"^#[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_MARKDOWN_EXT = frozenset({".md", ".markdown"})


def _html_text(fragment: str) -> str:
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", fragment))).strip()


def _read_text(path: Path, ext: str) -> Extraction:
    raw = path.read_bytes().decode("utf-8", errors="replace")
    meta: dict = {}
    if ext in (".html", ".htm"):
        if m := _HTML_TITLE_RE.search(raw):
            meta["title"] = _html_text(m.group(1))
        if m := _HTML_H1_RE.search(raw):
            meta["heading"] = _html_text(m.group(1))
        raw = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
        raw = html.unescape(_TAG_RE.sub(" ", raw))
        raw = _WS_RE.sub(" ", raw)
    elif ext in _MARKDOWN_EXT and (m := _MD_HEADING_RE.search(raw)):
        meta["heading"] = m.group(1).strip()
    text = raw.strip()
    units = [Unit(None, text)] if text else []
    return Extraction("text", "stdlib", "1", units, {"chars": len(text), **meta})


# --- pdf -------------------------------------------------------------------

#: pdfplumber's default x_tolerance (3) glues words on tight academic fonts
#: ("Kojimaetal.,2022"); 1.5 keeps the spaces. Measured 2026-10-13.
_PLUMBER_X_TOLERANCE = 1.5
#: a page whose alphabetic tokens average longer than this has lost its
#: spaces (English prose averages ~5); the other reader is tried.
_GLUED_AVG_TOKEN_LEN = 9.0


def _avg_token_len(text: str) -> float:
    toks = re.findall(r"[A-Za-z]+", text)
    return sum(map(len, toks)) / len(toks) if toks else 0.0


def _looks_glued(text: str) -> bool:
    return _avg_token_len(text) > _GLUED_AVG_TOKEN_LEN


def _pick_page_text(primary: str, fallback: Callable[[], str]) -> tuple[str, bool]:
    """The page text to keep: ``primary`` unless it is empty or has lost its
    word spacing, then the fallback reader's text (if that one is better).
    Returns ``(text, used_fallback)``."""
    primary = (primary or "").strip()
    if primary and not _looks_glued(primary):
        return primary, False
    alt = (fallback() or "").strip()
    if not alt:
        return primary, False
    if primary and _avg_token_len(alt) >= _avg_token_len(primary):
        return primary, False          # the fallback is no better: keep what we had
    return alt, True


def _read_pdf(path: Path) -> Extraction:
    """pypdf first — it keeps the reading order of two-column pages and the
    spaces between words; pdfplumber (tighter x_tolerance) fills a page pypdf
    leaves empty or glued. Measured 2026-10-13 on a two-column paper:
    pdfplumber default 65 % dictionary words with interleaved columns, pypdf
    92 % in reading order."""
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover — a dependency of the install
        raise ExtractError("pdfplumber is not installed") from exc
    primary: list[str] = []
    primary_name = "pdfplumber"
    pdf_title = ""
    try:
        import pypdf

        reader = pypdf.PdfReader(str(path))
        primary = [(pg.extract_text() or "") for pg in reader.pages]
        primary_name = "pypdf"
        primary_version = getattr(pypdf, "__version__", "?")
        try:
            pdf_title = str((reader.metadata or {}).get("/Title") or "").strip()
        except Exception:  # noqa: BLE001 — a broken info dict costs the title, never the read
            pdf_title = ""
    except MemoryError:
        raise                    # the reader's limit, not the file's fault
    except Exception as exc:  # noqa: BLE001 — pypdf is optional; pdfplumber reads everything
        log.info("pypdf could not read %s (%s); pdfplumber reads it", path.name, exc)
    units: list[Unit] = []
    fell_back = 0
    try:
        with pdfplumber.open(str(path)) as pdf:
            n = len(pdf.pages)
            for i, page in enumerate(pdf.pages, start=1):
                first = primary[i - 1] if i - 1 < len(primary) else ""
                text, used = _pick_page_text(
                    first, lambda pg=page: pg.extract_text(x_tolerance=_PLUMBER_X_TOLERANCE) or "")
                fell_back += int(used)
                if text:
                    units.append(Unit(f"page {i}", text))
    except MemoryError:
        raise
    except Exception as exc:  # noqa: BLE001 — pdfminer's errors carry no usable sentence
        if _out_of_memory(exc):
            raise MemoryError(str(exc)) from exc   # pdfplumber wraps it; unwrap
        raise ExtractError(_pdf_unreadable(path, exc)) from exc
    if primary_name == "pypdf":
        name = "pypdf+pdfplumber" if fell_back else "pypdf"
        version = primary_version
    else:
        name, version = "pdfplumber", getattr(pdfplumber, "__version__", "?")
    meta = {"pages": n, "pdfplumber_pages": fell_back}
    if pdf_title:
        meta["title"] = pdf_title
    return Extraction("document", name, version, units, meta)


def _out_of_memory(exc: BaseException) -> bool:
    """Whether a MemoryError sits anywhere in ``exc``'s chain or arguments —
    pdfplumber re-raises pdfminer's as ``PdfminerException(e)``."""
    seen: set[int] = set()
    todo: list[object] = [exc]
    while todo:
        e = todo.pop()
        if not isinstance(e, BaseException) or id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, MemoryError):
            return True
        todo += [e.__cause__, e.__context__, *e.args]
    return False


def _pdf_unreadable(path: Path, exc: Exception) -> str:
    """The sentence for a PDF neither reader could open. pdfminer raises a
    password-protected file with an EMPTY message, so the cause is asked of
    pypdf: encrypted with a non-empty user password, or damaged. A PDF with
    only an owner password opens with the empty one and never reaches here."""
    try:
        import pypdf

        reader = pypdf.PdfReader(str(path))
        if reader.is_encrypted and reader.decrypt("") == pypdf.PasswordType.NOT_DECRYPTED:
            return "the PDF is password-protected — it cannot be read without its password"
    except Exception:  # noqa: BLE001 — pypdf cannot open it either: damaged
        pass
    detail = str(exc).strip() or type(exc).__name__
    return f"the PDF could not be read — it is damaged or not a PDF ({detail[:200]})"


# --- OOXML (docx / pptx) ---------------------------------------------------

_NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")


def _paragraph_texts(root: ET.Element, p_tag: str, t_tag: str) -> list[str]:
    out: list[str] = []
    for p in root.iter(p_tag):
        s = "".join(t.text or "" for t in p.iter(t_tag)).strip()
        if s:
            out.append(s)
    return out


#: A zipped-XML file whose members together inflate past this is refused
#: unread — from the archive's own table of sizes, which also bounds what
#: zipfile will hand back for each member.
_ZIP_MAX_EXPANDED_BYTES = 1 * GB
#: ... and so is one member inflating more than this many times its stored
#: size, once it is past the floor. Office XML compresses about 5-20 times;
#: a bomb, about a thousand.
_ZIP_MAX_RATIO = 100
_ZIP_RATIO_FLOOR_BYTES = 1 * MB

#: What a damaged zipped-XML file raises from the standard library.
_DAMAGED_ZIPPED_XML = (ET.ParseError, zipfile.BadZipFile, zlib.error, EOFError,
                       NotImplementedError)


def _damaged(what: str, exc: BaseException) -> str:
    if isinstance(exc, ET.ParseError):
        line, column = getattr(exc, "position", (0, 0))
        why = f"its XML breaks off at line {line}, column {column}"
    elif isinstance(exc, NotImplementedError):
        why = "it uses a compression method okuro cannot read"
    else:
        why = "the archive is cut off or corrupt"
    return f"the {what} file could not be read — it is damaged ({why})"


def _open_zip(path: Path, what: str) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(str(path))
    except zipfile.BadZipFile as exc:
        raise ExtractError(f"not a {what} file (not a zip container)") from exc
    try:
        _check_expansion(z, what)
    except ExtractError:
        z.close()
        raise
    return z


def _check_expansion(z: zipfile.ZipFile, what: str) -> None:
    """Refuse before any member is decompressed: encrypted, or a bomb."""
    members = z.infolist()
    if any(m.flag_bits & 0x1 for m in members):
        raise ExtractError(f"the {what} is password-protected — it cannot be read without "
                           f"its password")
    total = sum(m.file_size for m in members)
    if total > _ZIP_MAX_EXPANDED_BYTES:
        raise ExtractError(f"the {what} expands to {total} bytes, over the "
                           f"{_ZIP_MAX_EXPANDED_BYTES} limit — refused before reading")
    for m in members:
        stored = max(m.compress_size, 1)
        if m.file_size > _ZIP_RATIO_FLOOR_BYTES and m.file_size > _ZIP_MAX_RATIO * stored:
            raise ExtractError(
                f"the {what} expands {m.file_size // stored}x ({m.filename} inflates to "
                f"{m.file_size} bytes from {m.compress_size}) — refused before reading, "
                f"as an archive bomb")


#: Dublin Core title — OOXML docProps/core.xml and ODF meta.xml both use it.
_DC_TITLE = "{http://purl.org/dc/elements/1.1/}title"


def _zip_dc_title(z: zipfile.ZipFile, member: str) -> dict:
    """``{"title": ...}`` from a package's metadata part, or {} — a missing or
    unreadable part costs the title, never the read."""
    try:
        root = ET.fromstring(z.read(member))
    except (KeyError, ET.ParseError):
        return {}
    el = root.find(f".//{_DC_TITLE}")
    title = "".join(el.itertext()).strip() if el is not None else ""
    return {"title": title} if title else {}


def _read_ooxml_doc(path: Path) -> Extraction:
    with _open_zip(path, "docx") as z:
        try:
            root = ET.fromstring(z.read("word/document.xml"))
        except KeyError as exc:
            raise ExtractError("docx without word/document.xml") from exc
        meta = _zip_dc_title(z, "docProps/core.xml")
    paras = _paragraph_texts(root, f"{_NS_W}p", f"{_NS_W}t")
    text = "\n\n".join(paras)
    units = [Unit(None, text)] if text else []
    return Extraction("document", "ooxml", "1", units, {"paragraphs": len(paras), **meta})


def _read_ooxml_slides(path: Path) -> Extraction:
    units: list[Unit] = []
    with _open_zip(path, "pptx") as z:
        names = z.namelist()
        slides = sorted(
            ((int(m.group(1)), n) for n in names if (m := _SLIDE_RE.match(n))),
            key=lambda x: x[0],
        )
        for idx, name in slides:
            root = ET.fromstring(z.read(name))
            body = _paragraph_texts(root, f"{_NS_A}p", f"{_NS_A}t")
            notes = _slide_notes(z, name, names)
            parts = body[:]
            if notes:
                parts.append("Notes: " + " ".join(notes))
            text = "\n".join(parts).strip()
            if text:
                units.append(Unit(f"slide {idx}", text))
        meta = _zip_dc_title(z, "docProps/core.xml")
    return Extraction("slides", "ooxml", "1", units, {"slides": len(slides), **meta})


def _slide_notes(z: zipfile.ZipFile, slide_name: str, names: list[str]) -> list[str]:
    """Speaker notes reached through the slide's own relationships file."""
    rels = f"ppt/slides/_rels/{Path(slide_name).name}.rels"
    if rels not in names:
        return []
    try:
        root = ET.fromstring(z.read(rels))
    except ET.ParseError:
        return []
    for rel in root.iter(f"{_NS_REL}Relationship"):
        target = rel.get("Target") or ""
        if "notesSlide" in target:
            notes_name = str(Path("ppt/slides") / target).replace("\\", "/")
            notes_name = _normpath(notes_name)
            if notes_name in names:
                nroot = ET.fromstring(z.read(notes_name))
                return _paragraph_texts(nroot, f"{_NS_A}p", f"{_NS_A}t")
    return []


def _normpath(p: str) -> str:
    parts: list[str] = []
    for seg in p.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg and seg != ".":
            parts.append(seg)
    return "/".join(parts)


# --- ODF (odt / odp) -------------------------------------------------------

_NS_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_NS_DRAW = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"
_NS_PRES = "{urn:oasis:names:tc:opendocument:xmlns:presentation:1.0}"


def _odf_paragraphs(el: ET.Element) -> list[str]:
    out: list[str] = []
    for p in el.iter():
        if p.tag in (f"{_NS_TEXT}p", f"{_NS_TEXT}h"):
            s = "".join(p.itertext()).strip()
            if s:
                out.append(s)
    return out


def _read_odf(path: Path, kind: str) -> Extraction:
    with _open_zip(path, "OpenDocument") as z:
        try:
            root = ET.fromstring(z.read("content.xml"))
        except KeyError as exc:
            raise ExtractError("OpenDocument without content.xml") from exc
        meta = _zip_dc_title(z, "meta.xml")
    if kind == "slides":
        units: list[Unit] = []
        pages = list(root.iter(f"{_NS_DRAW}page"))
        for i, page in enumerate(pages, start=1):
            notes_el = page.find(f"{_NS_PRES}notes")
            notes = _odf_paragraphs(notes_el) if notes_el is not None else []
            if notes_el is not None:
                page.remove(notes_el)
            body = _odf_paragraphs(page)
            parts = body[:]
            if notes:
                parts.append("Notes: " + " ".join(notes))
            text = "\n".join(parts).strip()
            if text:
                units.append(Unit(f"slide {i}", text))
        return Extraction("slides", "odf", "1", units, {"slides": len(pages), **meta})
    paras = _odf_paragraphs(root)
    text = "\n\n".join(paras)
    return Extraction("document", "odf", "1", [Unit(None, text)] if text else [],
                      {"paragraphs": len(paras), **meta})


# --- legacy binary office formats → OOXML via LibreOffice -----------------

def _convert_legacy(path: Path, filename: str, target: str, tmp: Path) -> Path:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ExtractError(
            f"'{Path(filename).suffix}' needs LibreOffice (soffice) to convert to .{target}; "
            "it is not installed")
    # The blob has no extension; LibreOffice picks the import filter from it.
    src = tmp / Path(filename).name
    shutil.copyfile(path, src)
    try:
        subprocess.run(
            [soffice, "--headless", "--norestore", "--convert-to", target,
             "--outdir", str(tmp), str(src)],
            check=True, capture_output=True, timeout=_SOFFICE_TIMEOUT_S,
            env={"HOME": str(tmp), "PATH": "/usr/bin:/bin:/usr/local/bin"},
        )
    except subprocess.TimeoutExpired as exc:
        raise ExtractError(f"LibreOffice took longer than {_SOFFICE_TIMEOUT_S}s converting '{filename}'") from exc
    except subprocess.CalledProcessError as exc:
        raise ExtractError(f"LibreOffice could not convert '{filename}': "
                           f"{(exc.stderr or b'').decode(errors='replace')[:300]}") from exc
    out = src.with_suffix(f".{target}")
    if not out.exists():
        raise ExtractError(f"LibreOffice produced no .{target} for '{filename}'")
    return out


# --- speech (audio / video) ------------------------------------------------

def _hms(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _window_segments(segments, window_s: float = SPEECH_WINDOW_S) -> list[Unit]:
    """Recognised segments → units of ~window_s, locator = window start."""
    units: list[Unit] = []
    cur: list[str] = []
    cur_start = 0.0
    for seg in segments:
        text = (getattr(seg, "text", "") or "").strip()
        if not text:
            continue
        start = float(getattr(seg, "start", 0.0) or 0.0)
        if cur and start - cur_start >= window_s:
            units.append(Unit(_hms(cur_start), " ".join(cur)))
            cur = []
        if not cur:
            cur_start = start
        cur.append(text)
    if cur:
        units.append(Unit(_hms(cur_start), " ".join(cur)))
    return units


def _audio_track(path: Path, tmp: Path) -> Path:
    """Video (or any container) → 16 kHz mono wav, the recogniser's native input."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ExtractError("video needs ffmpeg to pull out the sound track; it is not installed")
    out = tmp / "audio.wav"
    try:
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
             "-f", "wav", str(out)],
            check=True, capture_output=True, timeout=3600,
        )
    except subprocess.CalledProcessError as exc:
        raise ExtractError(f"ffmpeg could not read the file: "
                           f"{(exc.stderr or b'').decode(errors='replace')[:300]}") from exc
    if not out.exists() or out.stat().st_size < 100:
        raise ExtractError("the file has no sound track")
    return out


def _transcribe(path: Path, kind: str, ext: str) -> Extraction:
    from okuro.voice import whisper_cpu

    if not whisper_cpu.is_available():
        raise ExtractError("speech recognition needs faster-whisper; it is not installed")
    try:
        import faster_whisper
        version = getattr(faster_whisper, "__version__", "?")
    except Exception:  # noqa: BLE001
        version = "?"
    with tempfile.TemporaryDirectory(prefix="okuro-files-") as tmp:
        src = _audio_track(path, Path(tmp)) if kind == "video" else path
        model = whisper_cpu._get_model()
        segments, info = model.transcribe(str(src), beam_size=1, vad_filter=True)
        units = _window_segments(segments)
    meta = {
        "duration_s": round(float(getattr(info, "duration", 0) or 0), 1) or None,
        "language": getattr(info, "language", None),
    }
    extractor = "ffmpeg+faster-whisper" if kind == "video" else "faster-whisper"
    return Extraction(kind, extractor, version, units, meta)


__all__ = ["KINDS", "CONTAINER_KINDS", "Unit", "Extraction", "ExtractError", "kind_for", "extract",
           "supported_extensions", "SPEECH_WINDOW_S"]


# --- image -----------------------------------------------------------------

#: Why an image has no caption, as the file row's error. Each names the way out.
_NO_CAPTION = {
    "disabled": "image captioning was off for this ingest (caption_images=false) — "
                "file_rebuild mode=reextract captions it",
    "deferred": "caption deferred: this ingest reached its cap of {cap} new captions — "
                "file_rebuild mode=reextract captions it",
    "unavailable": "nothing here can look at an image: no local vision engine and no "
                   "cloud CLI that reads images",
    "failed": "caption failed: {error}",
}


def _read_image(path: Path, filename: str) -> Extraction:
    """One unit, locator ``image``: the caption from :mod:`okuro.vision`.

    The ingest's :class:`~okuro.vision.CaptionRun` (bound by the store) is the
    budget; a direct call without one gets a fresh default run. Cached by the
    image's bytes, so a re-extract of an unchanged image makes no call. No
    caption → ExtractError, so the row lands as ``failed`` with the reason and
    is captioned by a later re-extract — never with an invented caption.
    """
    from okuro.vision import CaptionRun, current_run

    run = current_run() or CaptionRun()
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ExtractError(f"cannot read the image: {exc}") from exc
    r = run.caption(data, filename=filename)
    if r.caption is None:
        if r.state == "deferred" and run.reason:
            # policy (e.g. a cloud route not opted into): a verdict for these inputs
            raise ExtractError(f"caption deferred: {run.reason} — estimate first "
                               f"(estimate_captions=true), then ingest or reextract with it")
        why = _NO_CAPTION.get(r.state, "no caption")
        # only a reached cap is this read's shortfall; 'disabled' is a choice
        err = ReadDeferred if r.state == "deferred" else ExtractError
        raise err(why.format(cap=run.cap, error=(run.errors[-1] if run.errors else "unknown")))
    return Extraction("image", f"vision:{r.provider or 'unknown'}", r.model or "",
                      [Unit("image", r.caption)],
                      {"sha256": r.sha256, "caption": r.state, "chars": len(r.caption)})
