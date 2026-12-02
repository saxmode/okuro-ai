# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Confluence Cloud corpus adapter — enumerate a space's pages via REST
#   API v2 (version numbers = delta tokens), fetch bodies as storage format,
#   convert to markdown, caption the image attachments a page embeds (via
#   okuro.vision), and list a page's other attachments for the files pipeline
#   (attachments). Works anonymously on public spaces; keyring token for
#   private ones.
# index:
#   class ConfluenceAdapter (enumerate / _attachment_tokens / fetch / _download)
#   its attachment methods: image_attachments / attachments / _page_attachments /
#     _attachment_row / _caption_images
# AGENT_HEADER_END -->
"""Pull a Confluence Cloud space into a corpus.

Uses REST **API v2** (``/wiki/api/v2/...``). v1 is deprecated and its
``/rest/api/content`` listing paginates by offset, which silently skips pages
when the collection changes mid-crawl; v2 is cursor-paginated and returns the
version number in the LISTING, which is what makes a delta sync possible
without downloading a single body.

Auth is optional by design. A space that allows anonymous access answers the
API unauthenticated — verified against a live public space — so the common
"I can read this wiki in a browser but I own no token" case needs no
credential at all. When a token IS supplied it comes from the keyring by name;
Atlassian Cloud wants Basic auth with the account EMAIL as username, not the
display name (the same trap documented for Bitbucket in repos/lifecycle.py).

IMAGES. ``fetch`` captions the image attachments a page embeds when the
lifecycle has bound a :class:`okuro.vision.CaptionRun` to ``captioner``:
one attachment listing per FETCHED page (``/pages/{id}/attachments``), one
download per embedded image, the caption from okuro.vision (cached by the
image's bytes). Captioning lives inside ``fetch`` on purpose — an unchanged
page is never fetched, so it still costs zero requests, images included.

OTHER ATTACHMENTS (pdf, docx, pptx, audio, …) come from the SAME listing:
:meth:`attachments` is the corpus contract's per-item hook, and the lifecycle
asks it only for pages this sync fetched. One ``/pages/{id}/attachments``
listing per fetched page serves captions, the attachment estimate and the
ingest — never a second request for the same page.

ATTACHMENT-ONLY CHANGES. Uploading or replacing an attachment does NOT bump
the page version (an attachment is separate content with its own version), so
a page-version delta alone never sees it. ``enumerate`` therefore makes ONE
extra cursor-paginated listing, ``GET /api/v2/attachments``, and folds a
per-page attachment token into ``ItemRef.version``:
``"<page version>+<sha1(sorted attachment_id:version)>[:12]"`` (a page with no
attachments keeps its bare page version). A changed attachment changes the
token, the page is re-fetched, its file is versioned. The same listing seeds
the per-page attachment cache, so a re-fetched page costs no per-page listing.

That endpoint is NOT space-scoped — it returns every attachment the caller can
see on the site, so its size is the SITE's attachment count. It stops at
``conventions.corpus.attachment_listing_max`` rows (default 20000). Refused
(401/403/404 — anonymous or restricted sites), failed, or truncated, no token
is folded at all (a partial token would re-fetch or miss pages at random) and
``attachments_delta`` says why: ``token`` | ``unavailable`` | ``truncated``.
Anything but ``token`` means attachment-only changes need ``full=true``.
"""

from __future__ import annotations

import logging
import time
from typing import Iterable
from urllib.parse import urlparse

from okuro.corpus.adapters.base import AttachmentRef, CorpusAdapter, CorpusItem, ItemRef
from okuro.corpus.captions import apply_captions, image_refs
from okuro.corpus.markdown import storage_to_markdown

log = logging.getLogger(__name__)

_PAGE_LIMIT = 250          # v2 hard-caps at 250; asking for more is silently clamped
_TIMEOUT = 30.0
_RETRY_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRIES = 4
#: Rows of the site-wide attachment listing read per enumerate (convention
#: ``corpus.attachment_listing_max`` overrides). 20000 rows = 80 requests.
DEFAULT_ATTACHMENT_LISTING_MAX = 20000


def attachment_listing_max() -> int:
    try:
        from okuro.yu.conventions import get_convention

        return max(0, int(get_convention("corpus.attachment_listing_max",
                                         DEFAULT_ATTACHMENT_LISTING_MAX)))
    except Exception:  # noqa: BLE001 — a broken config never lifts the bound
        return DEFAULT_ATTACHMENT_LISTING_MAX


class ConfluenceAdapter(CorpusAdapter):
    source_type = "confluence"
    materializes = True
    #: okuro.vision.CaptionRun bound by the lifecycle for one sync; None = no captions.
    captioner = None

    def __init__(
        self,
        base_url: str,
        space_key: str,
        token_key: str | None = None,
        username: str | None = None,
        include_archived: bool = False,
    ) -> None:
        """
        Args:
            base_url:   site url, with or without the /wiki suffix
                        (https://acme.atlassian.net or .../wiki).
            space_key:  space key, e.g. 'PS'.
            token_key:  keyring entry holding an Atlassian API token. Omit for
                        an anonymously readable space.
            username:   Atlassian account EMAIL paired with the token.
            include_archived: also pull archived pages (default: current only).
        """
        self.base_url = self._normalize_base(base_url)
        self.space_key = space_key.strip()
        self.token_key = token_key
        self.username = username
        self.include_archived = include_archived
        self._space_id_cache: str | None = None
        self._client = None
        self._attachments_cache: dict[str, list[dict]] = {}
        #: how the last enumerate saw attachment-only changes:
        #: None (not enumerated) | "token" | "unavailable" | "truncated"
        self.attachments_delta: str | None = None
        self.attachments_delta_reason: str | None = None

    # ── url detection ────────────────────────────────────────────────
    @classmethod
    def from_url(cls, url: str) -> dict | None:
        """Derive {base_url, space_key} from a pasted Confluence url.

        The UI contract is "paste the link you are looking at", so this accepts
        every shape the address bar produces:
          .../wiki/spaces/PS/overview?homepageId=123
          .../wiki/spaces/PS/pages/22351669/Some+Title
          .../wiki/display/PS/Some+Page          (legacy Server/DC)
          .../wiki/spaces/PS
        Returns None when the url is not recognisably Confluence, so the caller
        can try the next adapter.
        """
        import re as _re

        u = (url or "").strip()
        if not u or "://" not in u:
            return None
        # /spaces/<KEY> is Cloud; /display/<KEY> is the legacy Server path.
        m = _re.search(r"/(?:spaces|display)/([^/?#]+)", u)
        if not m:
            return None
        space = m.group(1)
        # The Confluence signal must come from the INPUT, never from the
        # normalized output: _normalize_base APPENDS /wiki when no context path
        # is present, so testing the result for "/wiki" manufactures the very
        # evidence it checks and the guard can never fire. That made every site
        # with /spaces/<KEY> in its url — any site at all — resolve as a
        # Confluence space. Caught by test_confluence_from_url_returns_none.
        parsed_in = urlparse(u)
        host_in = parsed_in.netloc.lower()
        path_in = parsed_in.path or ""
        looks_confluence = (
            "atlassian.net" in host_in           # Cloud
            or path_in.startswith("/wiki/")       # self-hosted with the usual context path
            or "/display/" in path_in             # legacy Server/DC page path
        )
        if not looks_confluence:
            return None
        return {"base_url": cls._normalize_base(u), "space_key": space}

    # ── setup ────────────────────────────────────────────────────────
    @staticmethod
    def _normalize_base(url: str) -> str:
        """Accept a site url, a /wiki url, or a full page url; return the API base.

        Users paste whatever is in the address bar — usually a deep link like
        ``.../wiki/spaces/PS/overview?homepageId=123``. Deriving the base from
        the origin makes every one of those forms work.
        """
        import re as _re

        u = url.strip().rstrip("/")
        parsed = urlparse(u if "://" in u else f"https://{u}")
        origin = f"{parsed.scheme}://{parsed.netloc}"
        # Confluence Cloud always serves under /wiki; Server/DC may not, so keep
        # a non-standard context path if one was given before the space marker.
        path = parsed.path or ""
        if "/wiki" in path:
            return f"{origin}/wiki"
        # Split on EITHER marker. Splitting only on /spaces left the legacy
        # /display/<KEY>/<Page> form with the whole page path as its api base
        # (…/display/DOCS/Page), which 404s every request. The Cloud /display/
        # case hid it: those urls also contain /wiki and take the branch above.
        head = _re.split(r"/(?:spaces|display)/", path, maxsplit=1)[0].rstrip("/")
        if head:
            return f"{origin}{head}"
        # No context path at all. /wiki is a CLOUD convention — atlassian.net
        # always serves there — but a self-hosted install commonly sits at the
        # root, and appending /wiki to it 404s every request.
        return f"{origin}/wiki" if "atlassian.net" in parsed.netloc.lower() else origin

    def _auth(self) -> tuple[str, str] | None:
        if not self.token_key:
            return None
        from okuro.keyring.refs import SecretRefError, resolve_for

        try:
            # The token goes only to a host it belongs to (keyring scope): a
            # caller-chosen base_url can not pull any secret out by name.
            token = resolve_for(self.token_key, self.base_url)
        except SecretRefError as exc:
            raise RuntimeError(f"token_key '{self.token_key}' refused: {exc.reason}") from None
        if not token:
            raise RuntimeError(f"token_key '{self.token_key}' resolved to an empty keyring entry")
        if not self.username:
            raise RuntimeError(
                "Confluence Cloud needs the Atlassian account EMAIL as the Basic-auth "
                "username alongside the API token — pass username="
            )
        return (self.username, token)

    def _http(self):
        if self._client is None:
            import httpx

            self._client = httpx.Client(
                timeout=_TIMEOUT,
                auth=self._auth(),
                headers={
                    "Accept": "application/json",
                    "User-Agent": "okuro-corpus/1.0 (+https://github.com/okuro)",
                },
                follow_redirects=True,
            )
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    # ── http ─────────────────────────────────────────────────────────
    def _api(self, path: str, params: dict | None = None) -> dict:
        """GET an API path as JSON — see :meth:`_get`."""
        return self._get(path, params).json()

    def _get(self, path: str, params: dict | None = None):
        """GET a path or url, retrying throttles and transient 5xx with backoff.

        Confluence Cloud throttles per-IP; a 429 during a 363-page crawl is
        normal, not an error. Retry-After is honoured when present because
        Atlassian sets it — guessing a backoff when the server told us the
        answer just gets us throttled again.
        """
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        client = self._http()
        delay = 1.0
        last = ""
        for attempt in range(_MAX_RETRIES):
            resp = client.get(url, params=params)
            if resp.status_code == 200:
                return resp
            last = f"HTTP {resp.status_code}: {resp.text[:200]}"
            if resp.status_code in (401, 403):
                hint = (
                    " — space is not anonymously readable; pass token_key + username"
                    if not self.token_key
                    else " — check the token and that username is your Atlassian account email"
                )
                raise RuntimeError(f"{last}{hint}")
            if resp.status_code == 404:
                raise RuntimeError(f"{last} — check base_url and space key")
            if resp.status_code not in _RETRY_STATUS:
                raise RuntimeError(last)
            wait = float(resp.headers.get("Retry-After") or delay)
            log.warning("confluence %s → retry in %.1fs (attempt %d)", resp.status_code, wait, attempt + 1)
            time.sleep(min(wait, 30.0))
            delay *= 2
        raise RuntimeError(f"confluence request failed after {_MAX_RETRIES} attempts: {last}")

    def _paginate(self, path: str, params: dict) -> Iterable[dict]:
        """Walk a v2 cursor-paginated collection.

        ``_links.next`` is returned as a path relative to the SITE root and
        already carries the cursor, so it is joined to the origin, not to
        base_url — concatenating it onto base_url yields /wiki/wiki/... and a
        404 that looks like a permissions problem.
        """
        page = self._api(path, params)
        while True:
            yield from page.get("results", [])
            nxt = (page.get("_links") or {}).get("next")
            if not nxt:
                return
            parsed = urlparse(self.base_url)
            page = self._api(f"{parsed.scheme}://{parsed.netloc}{nxt}")

    # ── space / tree ─────────────────────────────────────────────────
    def _space_id(self) -> str:
        if self._space_id_cache:
            return self._space_id_cache
        data = self._api("/api/v2/spaces", {"keys": self.space_key, "limit": 1})
        results = data.get("results") or []
        if not results:
            raise RuntimeError(f"space '{self.space_key}' not found at {self.base_url}")
        self._space_id_cache = str(results[0]["id"])
        return self._space_id_cache

    def describe(self) -> dict:
        return {
            "source_type": self.source_type,
            "base_url": self.base_url,
            "space_key": self.space_key,
            "authenticated": bool(self.token_key),
            "attachments_delta": self.attachments_delta,
            **({"attachments_delta_reason": self.attachments_delta_reason}
               if self.attachments_delta_reason else {}),
        }

    @staticmethod
    def _build_tree(pages: list[dict]) -> dict[str, tuple[str, ...]]:
        """Map page id → ancestor titles, root-first.

        Walked iteratively with a visited set: a Confluence tree is acyclic in
        principle, but a page whose parent was deleted mid-crawl can present a
        parentId that resolves to a page not in the listing, and a corrupted
        pair could otherwise loop forever during a 363-page walk.
        """
        by_id = {str(p["id"]): p for p in pages}
        out: dict[str, tuple[str, ...]] = {}
        for pid, page in by_id.items():
            chain: list[str] = []
            seen = {pid}
            cur = page.get("parentId")
            while cur and str(cur) in by_id and str(cur) not in seen:
                seen.add(str(cur))
                parent = by_id[str(cur)]
                chain.append(parent.get("title") or "untitled")
                cur = parent.get("parentId")
            out[pid] = tuple(reversed(chain))
        return out

    # ── adapter contract ─────────────────────────────────────────────
    def enumerate(self) -> Iterable[ItemRef]:
        """List every page with its version number. No bodies fetched."""
        params = {"limit": _PAGE_LIMIT}
        if self.include_archived:
            params["status"] = "current,archived"
        pages = list(self._paginate(f"/api/v2/spaces/{self._space_id()}/pages", params))
        tree = self._build_tree(pages)
        tokens = self._attachment_tokens({str(p["id"]) for p in pages})
        base = self.base_url
        refs = []
        for p in pages:
            pid = str(p["id"])
            webui = ((p.get("_links") or {}).get("webui")) or ""
            version = str((p.get("version") or {}).get("number") or "0")
            if tokens and pid in tokens:
                version = f"{version}+{tokens[pid]}"
            refs.append(
                ItemRef(
                    key=pid,
                    version=version,
                    title=p.get("title") or "untitled",
                    segments=tree.get(pid, ()),
                    url=f"{base}{webui}" if webui else None,
                )
            )
        log.info("confluence: enumerated %d pages in space %s", len(refs), self.space_key)
        return refs

    def _attachment_tokens(self, page_ids: set[str]) -> dict[str, str] | None:
        """page id → attachment token from ONE site-wide listing, or None
        (``attachments_delta`` says why). Also seeds the per-page attachment
        cache for every page of the space, so a re-fetched page needs no
        per-page listing."""
        import hashlib

        cap = attachment_listing_max()
        by_page: dict[str, list[dict]] = {pid: [] for pid in page_ids}
        seen = 0
        try:
            for a in self._paginate("/api/v2/attachments", {"limit": _PAGE_LIMIT}):
                seen += 1
                if seen > cap:
                    self.attachments_delta = "truncated"
                    self.attachments_delta_reason = (
                        f"site has more than {cap} attachments "
                        f"(conventions.corpus.attachment_listing_max) — "
                        f"attachment-only changes need full=true")
                    log.warning("confluence: %s", self.attachments_delta_reason)
                    return None
                pid = str(a.get("pageId") or "")
                if pid in by_page:
                    by_page[pid].append(self._attachment_row(a))
        except Exception as exc:  # noqa: BLE001 — the optional pass never fails enumerate
            self.attachments_delta = "unavailable"
            self.attachments_delta_reason = (
                f"site-wide attachment listing refused or failed ({str(exc)[:160]}) — "
                f"attachment-only changes need full=true")
            log.warning("confluence: %s", self.attachments_delta_reason)
            return None
        self.attachments_delta = "token"
        self.attachments_delta_reason = None
        tokens: dict[str, str] = {}
        for pid, rows in by_page.items():
            self._attachments_cache[pid] = rows
            if rows:
                key = "\n".join(sorted(f"{r['id']}:{r['version']}" for r in rows))
                tokens[pid] = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
        return tokens

    def fetch(self, ref: ItemRef) -> CorpusItem:
        data = self._api(f"/api/v2/pages/{ref.key}", {"body-format": "storage"})
        storage = (((data.get("body") or {}).get("storage")) or {}).get("value") or ""
        body = storage_to_markdown(storage)
        meta = {
            "space": self.space_key,
            "page_id": ref.key,
        }
        body, captioning = self._caption_images(ref.key, body)
        if captioning is not None:
            # A dict: frontmatter() skips it, the lifecycle keeps it in the
            # manifest (estimate on the next sync, retry when pending).
            meta["captioning"] = captioning
        # A page whose body converts to almost nothing is usually a redirect
        # stub or a pure-macro page (child index, embedded report). Flagging it
        # keeps a stub from reading as authoritative content in a RAG hit.
        if len(body.strip()) < 80:
            meta["stub"] = True
        return CorpusItem(ref=ref, body=body, metadata=meta)

    # ── images ───────────────────────────────────────────────────────
    def _page_attachments(self, page_id: str) -> list[dict]:
        """EVERY attachment of a page: ``{id, title, version, media_type,
        download, size, webui}``. One listing per page per adapter (cached), so
        the caption estimate, the captions, the attachment estimate and the
        attachment ingest of one sync share it."""
        if page_id in self._attachments_cache:
            return self._attachments_cache[page_id]
        out = [self._attachment_row(a) for a in
               self._paginate(f"/api/v2/pages/{page_id}/attachments", {"limit": _PAGE_LIMIT})]
        self._attachments_cache[page_id] = out
        return out

    @staticmethod
    def _attachment_row(a: dict) -> dict:
        """One v2 attachment record, normalized (per-page and site-wide
        listings return the same shape)."""
        links = a.get("_links") or {}
        return {
            "id": str(a.get("id") or a.get("fileId") or ""),
            "title": a.get("title") or "",
            "version": str((a.get("version") or {}).get("number") or "0"),
            "media_type": (a.get("mediaType") or "").lower(),
            "download": a.get("downloadLink") or links.get("download") or "",
            "size": a.get("fileSize"),
            "webui": a.get("webuiLink") or links.get("webui") or "",
        }

    def image_attachments(self, page_id: str) -> list[dict]:
        """The page's IMAGE attachments (captioned by okuro.vision)."""
        return [a for a in self._page_attachments(page_id)
                if a["media_type"].startswith("image/")]

    def attachments(self, ref: ItemRef) -> list[AttachmentRef]:
        """The page's NON-image attachments, for the files pipeline. Images
        stay with :meth:`_caption_images` — they become captions in the page
        text, not file rows."""
        out = []
        for a in self._page_attachments(ref.key):
            if a["media_type"].startswith("image/") or not a["id"] or not a["title"]:
                continue
            link = a["download"]
            webui = a["webui"]
            url = (webui if webui.startswith("http") else f"{self.base_url}{webui}") if webui \
                else ref.url
            out.append(AttachmentRef(
                key=a["id"], filename=a["title"], version=a["version"],
                media_type=a["media_type"] or None, size=a["size"], url=url,
                download=(lambda link=link: self._download(link)),
            ))
        return out

    def _download(self, link: str) -> bytes:
        """Attachment bytes. ``downloadLink`` is relative to the API base
        (``/wiki``); the media redirect is followed by the client."""
        if not link:
            raise RuntimeError("attachment has no download link")
        url = link if link.startswith("http") else f"{self.base_url}{link}"
        return self._get(url).content

    def _caption_images(self, page_id: str, body: str) -> tuple[str, dict | None]:
        """Caption every embedded image attachment and rewrite the body.

        Returns ``(body, captioning)``; ``captioning`` is None when no
        captioner is bound or the page embeds no image, else ``{"images":
        [{name, attachment_id, version, sha256, state}], "pending": bool}``.
        An image that is not an attachment of THIS page (external url, an
        attachment of another page) is left as it was.
        """
        run = self.captioner
        names = image_refs(body)
        if run is None or not run.enabled or not names:
            # Captioning off: not even the attachment listing is requested.
            return body, None
        by_title = {a["title"]: a for a in self.image_attachments(page_id)}
        captions: dict[str, str] = {}
        images: list[dict] = []
        for name in names:
            att = by_title.get(name)
            if att is None:
                continue
            entry = {"name": name, "attachment_id": att["id"], "version": att["version"]}
            try:
                data = self._download(att["download"])
            except Exception as exc:  # noqa: BLE001 — one image never fails the page
                log.warning("attachment download failed for %s on page %s: %s",
                            name, page_id, exc)
                r = run.fail(name, f"download failed: {exc}")
            else:
                r = run.caption(data, filename=name)
            entry.update({"sha256": r.sha256, "state": r.state})
            if r.caption:
                captions[name] = r.caption
            images.append(entry)
        if not images:
            return body, None
        return (apply_captions(body, captions),
                {"images": images, "pending": any(i["state"] in ("deferred", "failed")
                                                  for i in images)})
