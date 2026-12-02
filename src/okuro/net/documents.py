# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The guarded fetch of a DOCUMENT — a PDF (or a docx/pptx/odt/odp)
#   streams through okuro.net.guard into a temp file under a document-sized
#   cap, then okuro.files.extract reads it into text with page markers and
#   provenance (raw sha256, size, type, pages, reader stamp). One path for
#   web_fetch and fetch_record, so both read a paper the same way. The reader
#   runs in a child process under time, memory and output limits.
# index:
#   constants (DOCUMENT_MAX_BYTES, DOCUMENT_TOTAL_SECONDS, DOCUMENT_TYPES,
#              DOCUMENT_READ_SECONDS, DOCUMENT_READ_MEMORY_BYTES, DOCUMENT_TEXT_MAX_BYTES)
#   class DocumentUnreadable
#   def document_suffix
#   class Document
#   def read_document
#   the reader child: def _worker_command | def _run_reader | def _kill |
#                     def _limit_resources | def _worker_main
#   def get_page_or_document
# AGENT_HEADER_END -->
"""A document is a page that has to be read from a file.

THE GAP. Research has to read the maker's papers and technical reports, and
those are PDFs — tens of megabytes, often served as
``application/octet-stream``. Both fetch tools failed on them: ``web_fetch``
refused binary types outright, and ``fetch_record`` refused anything over its
5 MB page cap and, under it, stored PDF bytes no quote check could read. A
real run hit the 32 MB case and cited a secondary article instead.

THE PATH. Not a second fetcher: :func:`get_page_or_document` is
:func:`okuro.net.guard.guarded_get` with a :class:`~okuro.net.guard.Spool`.
Validation, pinning and redirect re-validation run on every hop exactly as
for a page; only a recognised 2xx body lands in a file instead of memory,
under :data:`DOCUMENT_MAX_BYTES` and :data:`DOCUMENT_TOTAL_SECONDS` (generous
on purpose — the owner ruled download size is not a risk on his line). The
file is then read by :func:`okuro.files.extract.extract`, the reader file
ingestion already uses, so a page of a fetched paper reads the same as the
same page uploaded.

THE TEXT. One block per unit, each led by its locator in brackets —
``[page 12]``, ``[slide 3]`` — and a document with no locators (docx, odt) is
its paragraphs. Both tools emit exactly :attr:`Document.text`, so a sentence
an agent copies out of ``web_fetch`` is the sentence ``fetch_record`` stored.

THE READER IS A CHILD. A downloaded file is untrusted input to a parser, and
parsers expand: a 4 KB zip inflated to 4 M chars, and a Flate stream can ask
for gigabytes. So :func:`read_document` runs ``files.extract`` in a child
process that limits itself (address space, CPU, the size of what it writes
back, no core) and that the parent kills — with its whole process group —
past :data:`DOCUMENT_READ_SECONDS`. Every temp file lives in one directory
that is removed on every path, a killed reader included.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Optional
from urllib.parse import urlsplit

from okuro.units import GB, MB, size_text

from .guard import GuardedResponse, Spool, guarded_get

#: Largest document fetched. A sanity limit, not a budget: the owner has a
#: flat-rate line and said size is not a concern (2026-10-21).
DOCUMENT_MAX_BYTES = 200 * MB

#: Whole-operation deadline for a document, from the first request. A page
#: gets seconds; a 200 MB report on a slow mirror needs minutes.
DOCUMENT_TOTAL_SECONDS = 300.0

#: Wall-clock limit for READING one document, then the reader is killed.
#: Measured 2026-10-21: a 77-page, 13.7 MB paper reads in 3.2 s.
DOCUMENT_READ_SECONDS = 180.0

#: Address-space limit of the reader child. Measured 2026-10-21: VmPeak
#: 133 MB for that paper, 85 MB for the bare imports.
DOCUMENT_READ_MEMORY_BYTES = 2 * GB

#: Most text a reader may hand back (UTF-8 bytes). A dense 1,000-page report
#: is about 5 MB; past this the document is refused, not cut.
DOCUMENT_TEXT_MAX_BYTES = 20 * MB

log = logging.getLogger("okuro.net.documents")

#: Declared content types read as documents → the suffix the reader keys on.
DOCUMENT_TYPES: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/x-pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.presentation": ".odp",
}

#: Zipped-XML formats recognised by the URL's own suffix when the server
#: sends a generic type — a zip signature alone could be any archive.
_ZIPPED_SUFFIXES = (".docx", ".pptx", ".odt", ".odp")


class DocumentUnreadable(ValueError):
    """The document arrived and could not be read into text.

    ``reason``: ``unreadable`` (damaged, password-protected, not what its type
    says, an archive bomb), ``no_text`` (opened fine, no text layer — a scan),
    ``too_slow`` (the reader ran past its time and was killed) or ``too_big``
    (it needed more memory, or held more text, than allowed). ``detail`` is a
    sentence a person can act on, never a library's exception name.
    """

    def __init__(self, reason: str, detail: str):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def document_suffix(url: str, content_type: str, head: bytes) -> str:
    """The suffix a body is read as, or ``""`` when it is a page.

    By declared type first; then by signature, because servers send papers as
    ``application/octet-stream`` (and now and then as ``text/plain``) — a body
    that starts ``%PDF-`` is a PDF whatever its header says. A zip signature
    counts only with the URL naming the format.
    """
    suffix = DOCUMENT_TYPES.get(content_type, "")
    if suffix:
        return suffix
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if head.startswith(b"PK\x03\x04"):
        named = PurePosixPath(urlsplit(url).path).suffix.lower()
        if named in _ZIPPED_SUFFIXES:
            return named
    return ""


@dataclass(frozen=True)
class Document:
    """A fetched document read into text, and the bytes it was read from."""

    content_type: str           # as the server declared it
    format: str                 # what it was read as: pdf, docx, pptx, odt, odp
    bytes: int
    sha256: str                 # of the raw file
    pages: Optional[int]        # pages or slides; None for flowing text
    reader_stamp: str           # okuro.files.extract.reader_stamp
    extractor: str              # e.g. "pypdf-6.10.2"
    units: tuple[tuple[Optional[str], str], ...]

    @property
    def text(self) -> str:
        """Every unit, each led by ``[locator]`` when it has one."""
        return "\n\n".join(f"[{loc}]\n{body}" if loc else body for loc, body in self.units)

    def offset_of(self, locator: str) -> Optional[int]:
        """Where ``locator``'s unit starts in :attr:`text`, or None. Counted
        from the reader's own units — never found by searching the text, which
        is free to print "[page 2]" on page 1."""
        at = 0
        for loc, body in self.units:
            if loc == locator:
                return at
            at += len(f"[{loc}]\n{body}" if loc else body) + 2
        return None

    def provenance(self) -> dict[str, Any]:
        return {
            "content_type": self.content_type,
            "format": self.format,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "pages": self.pages,
            "reader_stamp": self.reader_stamp,
            "extractor": self.extractor,
        }

    def header(self) -> str:
        """One line naming the raw file and the reader. Nothing time-varying:
        the same bytes through the same reader give the same line, so a body
        stored twice is one row."""
        fields = " ".join(f"{k}={v}" for k, v in self.provenance().items() if v is not None)
        return f"[document {fields}]"


def read_document(path: Path, *, suffix: str, content_type: str = "") -> Document:
    """Read the file at ``path`` as a ``suffix`` document, in a limited child.

    Raises :class:`DocumentUnreadable` with a plain sentence — the reader's
    own (``ExtractError``) for a damaged, protected, mislabelled or bomb-sized
    file, ``no_text`` for a file with nothing to read, ``too_slow`` /
    ``too_big`` when the reader hits a limit.
    """
    from okuro.files.extract import reader_stamp

    with tempfile.TemporaryDirectory(prefix="okuro-read-") as tmp:
        result = _run_reader(path, suffix, Path(tmp))

    units = tuple((loc, text) for loc, text in result["units"])
    meta = result.get("meta") or {}
    pages = meta.get("pages", meta.get("slides"))
    if not units:
        counted = f" ({pages} {'slides' if result.get('kind') == 'slides' else 'pages'})" if pages else ""
        raise DocumentUnreadable(
            "no_text",
            f"the {suffix.lstrip('.').upper()} has no text to read{counted} — "
            f"probably scanned images without a text layer",
        )
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return Document(
        content_type=content_type,
        format=suffix.lstrip("."),
        bytes=path.stat().st_size,
        sha256=digest.hexdigest(),
        pages=pages,
        reader_stamp=reader_stamp(f"document{suffix}") or "",
        extractor=f"{result['extractor']}-{result['extractor_version']}",
        units=units,
    )


# ── the reader child ─────────────────────────────────────────────────────
#
# One process per document. It sets its OWN limits first thing (no
# preexec_fn: the parent may be threaded, and fork-then-run-Python is the
# unsafe half of that), reads with okuro.files.extract, and writes one JSON
# file. The exit code says how it ended; the parent never trusts a partial file.

_EXIT_OK = 0
_EXIT_UNREADABLE = 2
_EXIT_MEMORY = 12
_EXIT_TOO_MUCH_TEXT = 13


def _size(n: int) -> str:
    return size_text(n) if n >= MB else f"{n} bytes"


def _worker_command(path: Path, suffix: str, out: Path) -> list[str]:
    """This interpreter running this module on one file. ``-P``: the working
    directory (where the download sits) is never on the import path."""
    return [sys.executable, "-P", "-s", "-B", "-m", "okuro.net.documents",
            str(path), suffix, str(out), str(DOCUMENT_TEXT_MAX_BYTES),
            str(DOCUMENT_READ_MEMORY_BYTES), str(int(DOCUMENT_READ_SECONDS) + 5)]


def _kill(proc: subprocess.Popen) -> None:
    from okuro.system.proc_group import signal_group

    try:
        signal_group(proc.pid, kill=True)     # the whole group: anything it started
    except ProcessLookupError:
        pass
    proc.wait()


def _run_reader(path: Path, suffix: str, workdir: Path) -> dict:
    """Run the reader child on ``path``; its result, or :class:`DocumentUnreadable`."""
    fmt = suffix.lstrip(".").upper()
    if sys.platform == "win32":
        # The reader runs only under its own memory, CPU and file-size caps
        # (setrlimit); Windows has no resource module. Refused, never unbounded.
        raise DocumentUnreadable(
            "unreadable", f"reading a {fmt} needs per-process memory and CPU limits, which "
                          f"Windows does not offer here — refused, not read without them")
    path = path.resolve()                    # the child runs in workdir
    out = workdir / "result.json"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        # the okuro THIS process runs — not whatever the interpreter would find
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        "HOME": str(workdir),
        "TMPDIR": str(workdir),
        "LANG": "C.UTF-8",
        "OMP_NUM_THREADS": "1",
    }
    with open(workdir / "stderr", "wb") as err:
        proc = subprocess.Popen(
            _worker_command(path, suffix, out), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=err, cwd=workdir, env=env,
            start_new_session=True,
        )
        code: Optional[int] = None
        try:
            code = proc.wait(timeout=DOCUMENT_READ_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        finally:
            if proc.poll() is None:
                _kill(proc)

    if code is None or code == -signal.SIGXCPU:
        raise DocumentUnreadable(
            "too_slow", f"reading the {fmt} took longer than {DOCUMENT_READ_SECONDS:g}s — "
                        f"the reader was stopped")
    if code == _EXIT_MEMORY:
        raise DocumentUnreadable(
            "too_big", f"reading the {fmt} needs more than "
                       f"{_size(DOCUMENT_READ_MEMORY_BYTES)} of memory — refused")
    if code in (_EXIT_TOO_MUCH_TEXT, -signal.SIGXFSZ):
        raise DocumentUnreadable(
            "too_big", f"the {fmt}'s text is over the {_size(DOCUMENT_TEXT_MAX_BYTES)} cap "
                       f"— refused, not cut")
    if code in (_EXIT_OK, _EXIT_UNREADABLE) and out.exists() \
            and out.stat().st_size <= 6 * DOCUMENT_TEXT_MAX_BYTES + MB:
        result = json.loads(out.read_text("utf-8"))
        if code == _EXIT_OK:
            return result
        raise DocumentUnreadable("unreadable", str(result.get("detail") or f"the {fmt} could not be read"))
    tail = (workdir / "stderr").read_bytes()[-500:].decode("utf-8", "replace")
    log.warning("document reader exited %s on a %s: %s", code, fmt, tail)
    raise DocumentUnreadable(
        "unreadable", f"the {fmt} reader stopped unexpectedly (exit {code}) — nothing was read")


def _limit_resources(*, memory_bytes: int, cpu_seconds: int, file_bytes: int) -> None:
    """Cap this process: address space, CPU seconds, file size written, no core."""
    if sys.platform == "win32":
        raise OSError(errno.ENOSYS, "no setrlimit on Windows — the reader never runs uncapped")
    import resource

    for which, value in ((resource.RLIMIT_AS, memory_bytes), (resource.RLIMIT_CPU, cpu_seconds),
                         (resource.RLIMIT_FSIZE, file_bytes), (resource.RLIMIT_CORE, 0)):
        _soft, hard = resource.getrlimit(which)
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)       # never ask to raise a limit we were given
        resource.setrlimit(which, (value, value))


def _worker_main(argv: list[str]) -> int:
    """The child: limit, read, write one JSON file, exit with what happened."""
    path, suffix, out = Path(argv[0]), argv[1], Path(argv[2])
    cap, memory, cpu = int(argv[3]), int(argv[4]), int(argv[5])
    _limit_resources(memory_bytes=memory, cpu_seconds=cpu, file_bytes=6 * cap + MB)
    fmt = suffix.lstrip(".").upper()

    def write(obj: dict) -> None:
        out.write_text(json.dumps(obj, ensure_ascii=False, default=str), "utf-8")

    try:
        from okuro.files.extract import ExtractError, extract

        try:
            ex = extract(path, filename=f"document{suffix}")
        except ExtractError as exc:
            write({"detail": str(exc)})
            return _EXIT_UNREADABLE
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 — any other parser failure is a damaged file
            write({"detail": f"the {fmt} could not be read — it is damaged or not a {fmt} "
                             f"({type(exc).__name__})"})
            return _EXIT_UNREADABLE
        if sum(len(u.text.encode("utf-8")) for u in ex.units) > cap:
            return _EXIT_TOO_MUCH_TEXT
        write({"kind": ex.kind, "extractor": ex.extractor,
               "extractor_version": ex.extractor_version, "meta": ex.meta,
               "units": [[u.locator, u.text] for u in ex.units]})
        return _EXIT_OK
    except MemoryError:
        return _EXIT_MEMORY


def get_page_or_document(url: str, **guard_kwargs: Any) -> tuple[GuardedResponse, Optional[Document]]:
    """One guarded GET that reads a document instead of holding it.

    ``guard_kwargs`` are the caller's page knobs for
    :func:`~okuro.net.guard.guarded_get` (caps, deadline, redirects, client).
    A page comes back as before with ``None``; a recognised document is
    spooled to a temp file, read, and the file deleted — the response's
    ``body`` is then empty and the :class:`Document` carries the text.
    Raises :class:`~okuro.net.guard.UnsafeURL` as the guard does and
    :class:`DocumentUnreadable` when the file cannot be read.
    """
    with tempfile.TemporaryDirectory(prefix="okuro-doc-") as tmp:
        spool = Spool(
            path=Path(tmp) / "document",
            wants=document_suffix,
            max_bytes=DOCUMENT_MAX_BYTES,
            total_seconds=DOCUMENT_TOTAL_SECONDS,
        )
        result = guarded_get(url, spool=spool, **guard_kwargs)
        if not result.spooled_as:
            return result, None
        base = result.content_type.split(";")[0].strip().lower()
        return result, read_document(spool.path, suffix=result.spooled_as, content_type=base)


__all__ = [
    "DOCUMENT_MAX_BYTES",
    "DOCUMENT_READ_MEMORY_BYTES",
    "DOCUMENT_READ_SECONDS",
    "DOCUMENT_TEXT_MAX_BYTES",
    "DOCUMENT_TOTAL_SECONDS",
    "DOCUMENT_TYPES",
    "Document",
    "DocumentUnreadable",
    "document_suffix",
    "get_page_or_document",
    "read_document",
]


if __name__ == "__main__":
    sys.exit(_worker_main(sys.argv[1:]))
