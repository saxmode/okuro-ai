# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: the TEXT a shipped binary carries — PNG text chunks, ID3 tags — for the release text scans.
# index:
#   imports
#   MAX_INFLATED / MIN_RUN
#   class BinaryTextError
#   def strings
#   def png_text
#   def id3_text
#   def binary_text
# AGENT_HEADER_END -->
"""The text inside a shipped binary, for the gates that scan text.

The content, owner, secrets and never-ship gates read text files line by
line and used to skip every binary — "gate_binaries owns binaries". But
gate_binaries only checks a binary is ALLOWLISTED; it never reads what is in
it. Measured 2026-11-25 (audit e46e16aa, S3): a home path and a live CRM
token planted in the header PNG's tEXt chunk passed every gate.

So the gates read the text a binary carries — the parts a tool writes as
text, not the pixels or the audio:

* PNG — ``tEXt``, ``zTXt`` and ``iTXt`` chunks (keyword and text,
  inflated where compressed), the ``eXIf`` chunk's strings, and any bytes
  after ``IEND`` (a classic place to hide something);
* MP3 — the ID3v2 tag at the start, frame by frame (text frames decoded by
  their encoding byte; any other frame — a comment, a cover picture with
  its own EXIF — as strings), and the ID3v1 tag at the end, field by field.

These are the only binary kinds the release ships (manifest BINARY_ALLOWLIST
and the tour audio). Any OTHER binary raises :class:`BinaryTextError`, and the
gates turn that into a refusal: a new kind needs a reader before it ships —
the same fail-closed rule as the rest of the gates.
"""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path

#: A compressed text chunk is inflated at most this far. Shipped files are
#: ours, but a gate must not be the thing a crafted file takes down.
MAX_INFLATED = 1_000_000

#: The shortest run of printable bytes ``strings`` keeps — the same default
#: as binutils ``strings``.
MIN_RUN = 4

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PRINTABLE_RUN = re.compile(rb"[\x20-\x7e\x80-\xff]{%d,}" % MIN_RUN)
_UTF16LE_RUN = re.compile(rb"(?:[\x20-\x7e]\x00){%d,}" % MIN_RUN)
_UTF16BE_RUN = re.compile(rb"(?:\x00[\x20-\x7e]){%d,}" % MIN_RUN)


class BinaryTextError(ValueError):
    """A binary whose text cannot be read — the gates refuse it."""


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def strings(data: bytes) -> str:
    """Every printable run in ``data``, one per line: single-byte runs
    (UTF-8, else Latin-1) and UTF-16 runs of either byte order."""
    out = [_decode(m.group(0)) for m in _PRINTABLE_RUN.finditer(data)]
    out += [m.group(0).decode("utf-16-le") for m in _UTF16LE_RUN.finditer(data)]
    out += [m.group(0).decode("utf-16-be") for m in _UTF16BE_RUN.finditer(data)]
    return "\n".join(out)


def _inflate(raw: bytes, label: str) -> bytes:
    d = zlib.decompressobj()
    try:
        out = d.decompress(raw, MAX_INFLATED)
    except zlib.error as exc:
        raise BinaryTextError(f"{label}: compressed text does not inflate ({exc})") from exc
    if d.unconsumed_tail:
        raise BinaryTextError(f"{label}: compressed text inflates past {MAX_INFLATED} bytes")
    return out


def png_text(data: bytes) -> list[tuple[str, str]]:
    """``(label, text)`` for every text a PNG carries. Raises on a file that
    is not a well-formed chunk stream."""
    if not data.startswith(_PNG_SIGNATURE):
        raise BinaryTextError("not a PNG (signature missing)")
    out: list[tuple[str, str]] = []
    pos = len(_PNG_SIGNATURE)
    while True:
        if pos + 8 > len(data):
            raise BinaryTextError("PNG ends before IEND")
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if len(body) < length or pos + 12 + length > len(data):
            raise BinaryTextError(f"PNG chunk {ctype!r} is truncated")
        pos += 12 + length
        if ctype == b"tEXt":
            key, _, text = body.partition(b"\0")
            out.append((f"tEXt:{key.decode('latin-1')}",
                        f"{key.decode('latin-1')}\n{text.decode('latin-1')}"))
        elif ctype == b"zTXt":
            key, _, rest = body.partition(b"\0")
            label = f"zTXt:{key.decode('latin-1')}"
            out.append((label, f"{key.decode('latin-1')}\n"
                               f"{_inflate(rest[1:], label).decode('latin-1')}"))
        elif ctype == b"iTXt":
            key, _, rest = body.partition(b"\0")
            label = f"iTXt:{key.decode('latin-1')}"
            if len(rest) < 2:
                raise BinaryTextError(f"{label}: chunk is truncated")
            compressed, rest = rest[0], rest[2:]
            lang, _, rest = rest.partition(b"\0")
            translated, _, text = rest.partition(b"\0")
            if compressed:
                text = _inflate(text, label)
            out.append((label, "\n".join(
                _decode(part) for part in (key, lang, translated, text) if part)))
        elif ctype == b"eXIf":
            out.append(("eXIf", strings(body)))
        elif ctype == b"IEND":
            if pos < len(data):
                out.append(("after-IEND", strings(data[pos:])))
            return out


def _syncsafe(raw: bytes) -> int:
    return (raw[0] << 21) | (raw[1] << 14) | (raw[2] << 7) | raw[3]


#: ID3v1's fixed fields after "TAG": title, artist, album, year, comment.
_ID3V1_FIELDS = ((3, 33), (33, 63), (63, 93), (93, 97), (97, 127))


def _id3v2_frames(data: bytes) -> list[tuple[str, str]]:
    """``(label, text)`` per frame of the ID3v2 tag ``data`` opens with.

    Frame by frame, not one strings pass over the tag: frames abut, so the
    last word of one frame's text runs into the next frame's id (measured:
    ``Jane DoeCOMM``) and a whole-word term would never match it."""
    major, flags = data[3], data[5]
    end = 10 + _syncsafe(data[6:10])
    if end > len(data):
        raise BinaryTextError("ID3v2 tag is longer than the file")
    pos = 10
    if flags & 0x40:  # extended header: v2.4 counts itself, v2.3 does not
        ext = _syncsafe(data[10:14]) if major >= 4 else 4 + int.from_bytes(data[10:14], "big")
        pos += ext
    id_len, head = (3, 6) if major == 2 else (4, 10)
    out: list[tuple[str, str]] = []
    while pos + head <= end:
        fid = data[pos:pos + id_len]
        if not fid.strip(b"\0"):
            break  # padding
        raw = data[pos + id_len:pos + id_len + (3 if major == 2 else 4)]
        size = (_syncsafe(raw) if major >= 4 else int.from_bytes(raw, "big"))
        body = data[pos + head:pos + head + size]
        if len(body) < size or pos + head + size > end:
            raise BinaryTextError(f"ID3v2 frame {fid!r} runs past the tag")
        pos += head + size
        out.append((f"ID3v2:{fid.decode('latin-1')}", _frame_text(fid, body)))
    return out


#: ID3v2 text encodings (the first byte of a text frame).
_ID3_CODECS = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}


def _frame_text(fid: bytes, body: bytes) -> str:
    """A text frame (``T…``, ``TXXX`` included) decoded by its encoding byte —
    every character, so a three-letter name survives; any other frame
    (comment, lyrics, a cover picture with its own EXIF) as strings."""
    codec = _ID3_CODECS.get(body[0]) if fid[:1] == b"T" and body else None
    if codec is None:
        return strings(body)
    return body[1:].decode(codec, errors="replace").replace("﻿", "").replace("\0", "\n")


def id3_text(data: bytes) -> list[tuple[str, str]]:
    """``(label, text)`` for an MP3's ID3v2 tag (start, per frame) and ID3v1
    tag (end, per field). An MP3 with neither carries no text and yields
    nothing."""
    out: list[tuple[str, str]] = []
    if data.startswith(b"ID3") and len(data) >= 10:
        out += _id3v2_frames(data)
    if len(data) >= 128 and data[-128:-125] == b"TAG":
        tag = data[-128:]
        out.append(("ID3v1", "\n".join(tag[a:b].split(b"\0", 1)[0].decode("latin-1")
                                       for a, b in _ID3V1_FIELDS)))
    return out


def binary_text(path: Path) -> list[tuple[str, str]]:
    """The text a shipped binary carries, by kind. Any kind without a reader
    raises :class:`BinaryTextError`: the gates refuse what they cannot read."""
    path = Path(path)
    data = path.read_bytes()
    if data.startswith(_PNG_SIGNATURE):
        return png_text(data)
    if path.suffix.lower() == ".mp3":
        return id3_text(data)
    if path.suffix.lower() == ".png":
        raise BinaryTextError("named .png but not a PNG")
    raise BinaryTextError(
        f"no text reader for a {path.suffix or 'suffix-less'} binary — "
        "add one to okuro.release.binary_text before it ships")


__all__ = ["BinaryTextError", "MAX_INFLATED", "MIN_RUN", "binary_text", "id3_text",
           "png_text", "strings"]
