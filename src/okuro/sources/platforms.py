# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: What a source IS on the wire — classify a user-pasted url/handle into
#          (kind, platform, canonical url), and list a source's current entries
#          through yt-dlp. No database, no okuro state: pure fetch.
# index: class Found | class FetchError | def classify | def list_entries |
#        def _opts | def _ytdlp_flat | def download_audio | def vtt_to_text | def fetch_captions
# AGENT_HEADER_END -->
"""Platform layer for okuro sources.

yt-dlp is the one fetcher: it lists TikTok / YouTube / X / Instagram profiles
and resolves single links on every site it has an extractor for, so a new
platform is usually zero code here.

TikTok answers a listing with an EMPTY body a few percent of the time
(measured 2026-10-04: 2 of 3 host calls failed "Failed to parse JSON", the
old scanner logged 36 errors to 492 successes over 3 days). That is transient,
not a dead source — so a listing retries before it reports an error, and only
the final outcome reaches the liveness contract.

TikTok ALSO rejects the TLS fingerprint of some Python builds. Measured
2026-10-04, 5 listings each: okuro's venv (Ubuntu Python 3.12) 1/5, the same
yt-dlp under a standalone Python 3.11 5/5, okuro's venv with
``--impersonate chrome`` 5/5. yt-dlp only impersonates a browser when asked,
so every TikTok request here asks (:data:`IMPERSONATE`) — the success of a
call must not depend on which Python build okuro happens to run on.

Dependency pins that matter (memory: curl_cffi gotcha): impersonation needs
curl_cffi, and yt-dlp only accepts curl_cffi 0.10–0.14 — newer is silently
"unavailable" and TikTok answers "Your IP address is blocked".
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

#: listing attempts before an empty/garbled answer counts as an error
LIST_ATTEMPTS = 3
LIST_BACKOFF_S = 4.0
#: newest entries a creator listing looks at per poll
LIST_DEPTH = 15
#: platforms whose requests always impersonate a browser (see module docstring)
IMPERSONATE = {"tiktok": "chrome"}
#: caption languages tried before falling back to speech recognition
#: few on purpose — each language is a request, and YouTube answers 429 under load
CAPTION_LANGS = ["en", "de"]

_HOSTS = {
    "tiktok.com": "tiktok",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "x.com": "x",
    "twitter.com": "x",
    "instagram.com": "instagram",
}


@dataclass(frozen=True)
class Found:
    platform_id: str
    url: str
    title: Optional[str] = None
    author: Optional[str] = None
    posted_at: Optional[str] = None   # UTC ISO, or None when the platform hides it


class FetchError(RuntimeError):
    """The fetch itself failed (raised / empty body) — distinct from 'returned 0'."""


def _platform_of(host: str) -> str:
    host = host.lower().removeprefix("www.").removeprefix("m.")
    for suffix, name in _HOSTS.items():
        if host == suffix or host.endswith("." + suffix):
            return name
    return "web"


def classify(raw: str, platform_hint: Optional[str] = None) -> dict:
    """Turn what a user pasted into ``{kind, platform, url, handle}``.

    Accepts a full url, or ``@handle`` plus ``platform_hint`` (default tiktok,
    the platform the scanner grew up on). A profile url is a ``creator``; any
    other url is a ``link`` (one item, scanned once). Collections are
    registered explicitly — their url alone does not say whose saves they are.
    """
    s = (raw or "").strip()
    if not s:
        raise ValueError("empty source")
    if s.startswith("@") or re.fullmatch(r"[A-Za-z0-9_.]{2,40}", s):
        handle = s.lstrip("@")
        platform = (platform_hint or "tiktok").lower()
        base = {
            "tiktok": f"https://www.tiktok.com/@{handle}",
            "youtube": f"https://www.youtube.com/@{handle}/videos",
            "x": f"https://x.com/{handle}",
            "instagram": f"https://www.instagram.com/{handle}/",
        }.get(platform)
        if base is None:
            raise ValueError(f"a bare handle needs a platform (tiktok|youtube|x|instagram), got {platform!r}")
        return {"kind": "creator", "platform": platform, "url": base, "handle": handle}

    if not re.match(r"^https?://", s):
        s = "https://" + s
    u = urlparse(s)
    platform = _platform_of(u.netloc)
    path = u.path.rstrip("/")
    handle = None
    if platform == "tiktok" and re.fullmatch(r"/@[^/]+", path):
        handle = path[2:]
    elif platform == "youtube" and re.fullmatch(r"/(@[^/]+|c/[^/]+|channel/[^/]+)(/videos|/shorts)?", path):
        handle = path.split("/")[1].lstrip("@")
        if not path.endswith(("/videos", "/shorts")):
            path += "/videos"
    elif platform == "x" and re.fullmatch(r"/[A-Za-z0-9_]{1,15}", path) and path[1:] not in ("home", "explore", "i"):
        handle = path[1:]
    elif platform == "instagram" and re.fullmatch(r"/[A-Za-z0-9_.]{1,30}", path) and path[1:] not in ("p", "reel", "explore"):
        handle = path[1:]
    url = f"{u.scheme}://{u.netloc}{path}" + (f"?{u.query}" if u.query and not handle else "")
    return {"kind": "creator" if handle else "link", "platform": platform, "url": url, "handle": handle}


def _iso(ts) -> Optional[str]:
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))
    except (TypeError, ValueError):
        return None


def _opts(url: str, cookiefile: Optional[str] = None, **extra) -> dict:
    """yt-dlp options every call shares: quiet, no progress bars in the daemon
    log, a browser TLS fingerprint where the platform demands one."""
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "socket_timeout": 30, **extra}
    target = IMPERSONATE.get(_platform_of(urlparse(url).netloc))
    if target:
        from yt_dlp.networking.impersonate import ImpersonateTarget

        opts["impersonate"] = ImpersonateTarget.from_str(target)
    if cookiefile:
        opts["cookiefile"] = cookiefile
    return opts


def _ytdlp_flat(url: str, depth: int, cookiefile: Optional[str] = None) -> dict:
    import yt_dlp

    opts = _opts(url, cookiefile, skip_download=True, extract_flat="in_playlist",
                 playlistend=depth, noplaylist=False)
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False) or {}


def _entry(e: dict, fallback_author: Optional[str]) -> Optional[Found]:
    if not e or not e.get("id"):
        return None
    url = e.get("webpage_url") or e.get("url")
    if not url or not str(url).startswith("http"):
        return None
    return Found(
        platform_id=str(e["id"]),
        url=url,
        title=(e.get("title") or e.get("description") or None),
        author=e.get("uploader") or e.get("channel") or fallback_author,
        posted_at=_iso(e.get("timestamp")),
    )


def list_entries(source: dict, *, attempts: int = LIST_ATTEMPTS,
                 backoff_s: float = LIST_BACKOFF_S, fetch=None) -> list[Found]:
    """Current entries of a source. Raises :class:`FetchError` on failure.

    ``fetch`` is injectable for tests (same signature as :func:`_ytdlp_flat`).
    A creator returns its newest :data:`LIST_DEPTH` posts; a link returns
    itself (one entry); a collection is listed by its own adapter.
    """
    fetch = fetch or _ytdlp_flat
    if source["kind"] == "collection":
        from okuro.sources.collections import list_collection

        return list_collection(source)

    last: Exception | None = None
    for i in range(max(1, attempts)):
        try:
            info = fetch(source["url"], LIST_DEPTH)
        except Exception as exc:  # noqa: BLE001 — yt-dlp raises DownloadError for everything
            last = exc
        else:
            if source["kind"] == "link":
                one = _entry({**info, "webpage_url": info.get("webpage_url") or source["url"]}, None)
                if one:
                    return [one]
                last = FetchError("the link resolved to nothing playable")
            else:
                entries = [x for x in (info.get("entries") or [])]
                found = [f for f in (_entry(e, source.get("handle")) for e in entries) if f]
                # A listing whose entries are all null is TikTok's empty body in
                # disguise — retry it like an exception, never call it "0 new".
                if found or (entries == [] and info.get("id")):
                    return found
                last = FetchError("listing came back with only empty entries")
        if i + 1 < attempts:
            time.sleep(backoff_s * (i + 1))
    raise FetchError(str(last)[:400] if last else "fetch failed")


def download_audio(url: str, out_dir: Path, cookiefile: Optional[str] = None) -> Path:
    """Fetch the item's audio track as m4a/mp3 into ``out_dir``; return its path."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    opts = _opts(url, cookiefile, format="bestaudio/best", outtmpl=str(out_dir / "%(id)s.%(ext)s"),
                 noplaylist=True, retries=3,
                 postprocessors=[{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}])
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    path = out_dir / f"{info['id']}.m4a"
    if not path.exists():
        cands = sorted(out_dir.glob(f"{info['id']}.*"))
        if not cands:
            raise FetchError("download produced no audio file")
        path = cands[0]
    return path


def vtt_to_text(vtt: str) -> str:
    """Plain text from a WebVTT caption file. Auto-captions repeat each line
    as it scrolls, so consecutive duplicates collapse to one."""
    out: list[str] = []
    for line in vtt.splitlines():
        line = line.strip()
        if (not line or line == "WEBVTT" or "-->" in line or line.isdigit()
                or line.startswith(("Kind:", "Language:", "NOTE", "STYLE"))):
            continue
        line = re.sub(r"<[^>]+>", "", line).strip()
        if line and (not out or out[-1] != line):
            out.append(line)
    return " ".join(out).strip()


def fetch_captions(url: str, out_dir: Path, cookiefile: Optional[str] = None) -> Optional[str]:
    """The platform's own captions (uploaded or automatic) as plain text, or
    None. Measured 2026-10-04: speech recognition on one 33 MB YouTube video
    took ~10 min of GPU time — captions, where they exist, cost one request."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    opts = _opts(url, cookiefile, skip_download=True, writesubtitles=True,
                 writeautomaticsub=True, subtitleslangs=CAPTION_LANGS, subtitlesformat="vtt",
                 outtmpl=str(out_dir / "cap.%(ext)s"), noplaylist=True)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(url, download=True)
    except Exception:  # noqa: BLE001 — no captions is a normal answer, ASR follows
        return None
    for vtt in sorted(out_dir.glob("cap*.vtt")):
        text = vtt_to_text(vtt.read_text(encoding="utf-8", errors="replace"))
        if len(text) >= 40:
            return text
    return None


__all__ = ["Found", "FetchError", "classify", "list_entries", "download_audio", "fetch_captions",
           "LIST_ATTEMPTS", "LIST_DEPTH"]
