# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE one outbound HTTP client for model-source traffic (Hugging
#          Face, Civitai, every source added later — metadata, listings,
#          partial reads, downloads, probes). One User-Agent from one place;
#          a token sent only to its own source's hosts; redirects followed by
#          hand with Authorization stripped when the host changes (Range and
#          the UA kept), every hop validated by okuro.net.guard; Range resume;
#          HTTP failures TYPED where they are raised (401/403/404 permanent
#          with a plain cause, 429/5xx/no answer transient). Live instance:
#          task-20261016-092045 step 6.1 — the Civitai download sent no
#          User-Agent, Cloudflare answered 403 "error code: 1010", and the
#          job called it transient (MEASURED 2026-10-16).
# index: user_agent / hf_identity | HostAuth | SourceHTTPError / classify |
#        Hop / Response / ProbeResult | SourceClient (open / get_json / fetch /
#        read_range / download / probe) | client | hf_errors
# AGENT_HEADER_END -->
"""One client for every request okuro makes to a model source.

WHY ONE. Before this module okuro reached model sources through seven raw
``urllib`` call sites with four different User-Agent strings and one with
none — the downloader. Civitai sits behind Cloudflare, which answers the
default ``Python-urllib`` agent with ``403 error code: 1010`` before any
credential is read; discovery learned that on 2026-09-15 and set its own
agent, the downloader never did, so no Civitai download had ever succeeded.
Fixing the downloader alone would leave the next site to rediscover it.

THE RULES, each on every request:

1. **One User-Agent**, ``okuro/<version> (+<purpose>)`` (:func:`user_agent`).
2. **A token goes to its own source's domains only** (:class:`HostAuth`,
   built by the source's adapter: its domains and their subdomains). A
   download URL is handed to okuro BY the source and may point anywhere.
3. **Redirects are followed by hand.** The source's token rides on every hop
   to its own domains — a redirect to the source's CDN subdomain keeps it,
   so a Range resume is honoured there (MEASURED 2026-10-16: b2.civitai.com
   answered Range with 206 only with Authorization) — and on no other host.
   A caller's raw Authorization, Cookie and Proxy-Authorization ride only on
   hops whose host is the first request's host — the rule requests and curl
   apply, and the one ``urllib`` does not (its redirect handler copies every
   header except Content-* to any host: it sent the Civitai token to the
   CDN). Range and the User-Agent ride on every hop.
4. **Every hop is validated** by :func:`okuro.net.guard.assert_safe_url` and
   pinned to the address validated (:func:`okuro.net.guard.pinned_request`) —
   a source that redirects to loopback or the LAN is refused, not followed.
5. **A failure is typed where it is raised** (:class:`SourceHTTPError`,
   ``error_class`` + ``error_cause`` read by ``okuro.jobs.failure.typed``):
   401 ``credential``, 403 ``refused``, 404/410 ``gone`` are permanent with a
   plain cause; 429, 5xx and no answer are transient.

Hugging Face transfers keep ``huggingface_hub`` as their transport (it owns
the repo's xet/LFS redirects and the local-dir ledger ``unit_source`` reads);
they take their identity from :func:`hf_identity` and their failures are
typed by :func:`hf_errors` through the same :func:`classify`.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from .acquire import AcquisitionError

#: Headers that carry a credential: they ride only on hops to the first host.
_SENSITIVE = ("authorization", "cookie", "proxy-authorization")
_REDIRECTS = (301, 302, 303, 307, 308)
#: how much of an error body is kept to explain the error (never a weight byte)
_ERROR_BODY = 512


# ── identity ─────────────────────────────────────────────────────────────────

def _version() -> str:
    try:
        from okuro import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001 — an identity never fails a request
        return "0"


def user_agent(purpose: str) -> str:
    """THE User-Agent of every model-source request: ``okuro/<version>
    (+<purpose>)``. Never the library default (Cloudflare bans
    ``Python-urllib``: 403 ``error code: 1010``)."""
    return f"okuro/{_version()} (+{purpose})"


def hf_identity(purpose: str) -> dict:
    """The same identity for ``huggingface_hub`` calls (its ``library_name``
    / ``library_version`` / ``user_agent`` keywords): the agent reads
    ``okuro/<version>; hf_hub/<v>; python/<v>; (+<purpose>)``."""
    return {"library_name": "okuro", "library_version": _version(),
            "user_agent": f"(+{purpose})"}


# ── a credential bound to the hosts it belongs to ───────────────────────────────

@dataclass(frozen=True)
class HostAuth:
    """Headers (a Bearer token) bound to the domains they belong to. Built
    by a source's adapter (``sources.Source.auth``) from its ``auth_hosts``:
    the source's own domains, each WITH its subdomains (a Civitai token
    belongs to civitai.com and b2.civitai.com). The client sends them to a
    hop whose host is one of those — the first request or a redirect — and
    to no other host. Its repr never shows a value."""

    hosts: frozenset = frozenset()
    _headers: tuple = field(default=(), repr=False)

    @classmethod
    def of(cls, hosts: Iterable[str], headers: Optional[dict]) -> "HostAuth":
        return cls(frozenset(h.lower().strip(".") for h in hosts),
                   tuple((k, v) for k, v in (headers or {}).items() if v))

    def covers(self, host: str) -> bool:
        """``host`` is one of the domains or a subdomain of one."""
        h = (host or "").lower().rstrip(".")
        return any(h == d or h.endswith("." + d) for d in self.hosts)

    def for_host(self, host: str) -> dict:
        return dict(self._headers) if self.covers(host) else {}

    def __bool__(self) -> bool:
        return bool(self._headers)

    def __repr__(self) -> str:
        return (f"HostAuth(hosts={sorted(self.hosts)}, "
                f"headers={[k for k, _ in self._headers]})")

    __str__ = __repr__


NO_AUTH = HostAuth()


# ── typed failures ─────────────────────────────────────────────────────────────

def _host(url: str) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def _shown(url: str) -> str:
    """The URL without its query: a CDN hop carries a signed query (Civitai's
    ``?Authorization=…``, S3's ``X-Amz-Signature``) that is a credential."""
    p = urlsplit(url or "")
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def classify(status: Optional[int], *, host: str = "", body: bytes = b"") -> tuple[str, str, str]:
    """``(error_class, error_cause, plain reason)`` of a source's HTTP answer
    (None = no answer). The ONE table — the client and :func:`hf_errors`
    both read it."""
    where = host or "the source"
    if status is None:
        return ("transient", "source_unreachable",
                f"{where} did not answer — it is tried again")
    if status == 401:
        return ("permanent", "credential",
                f"{where} asks for a sign-in (HTTP 401): the source's token is missing, "
                "wrong or expired — add or renew it in the keyring, then Retry")
    if status == 403:
        if b"error code: 1010" in (body or b""):
            return ("permanent", "refused",
                    f"{where} refused okuro's client (HTTP 403, Cloudflare 1010: its firewall "
                    "blocked the client signature) — an okuro defect, not your account; "
                    "Retry once okuro is fixed")
        return ("permanent", "refused",
                f"{where} refused it (HTTP 403) for this client or this account — check on "
                "the model's page that the account behind the token has access (licence "
                "accepted, early access), then Retry")
    if status in (404, 410):
        return ("permanent", "gone",
                f"{where} has no such file any more (HTTP {status}) — it was moved or "
                "removed; the plan has to name another one")
    if status == 429:
        return ("transient", "rate_limited",
                f"{where} asks okuro to slow down (HTTP 429) — it is tried again later")
    if status in (408, 425) or status >= 500:
        return ("transient", "source_unavailable",
                f"{where} is not answering properly right now (HTTP {status}) — it is "
                "tried again")
    if 400 <= status < 500:
        return ("permanent", "refused",
                f"{where} refused the request (HTTP {status})")
    return ("transient", "source_unavailable", f"{where} answered HTTP {status}")


@dataclass
class Hop:
    """One request of a redirect chain: its host, path (no query), status."""

    host: str
    path: str
    status: Optional[int] = None


class SourceHTTPError(AcquisitionError):
    """A model source's answer (or its silence), typed where it is raised.

    ``error_class`` / ``error_cause`` come from :func:`classify`; the message
    is the plain cause the owner reads. Never carries a token or a signed
    query."""

    def __init__(self, status: Optional[int], url: str, *, body: bytes = b"",
                 hops: Optional[list] = None, reason: str = "",
                 error_class: Optional[str] = None, error_cause: str = "",
                 headers: Optional[dict] = None) -> None:
        host = _host(url)
        cls, cause, plain = classify(status, host=host, body=body)
        super().__init__(reason or plain, error_class=error_class or cls,
                         error_cause=error_cause or cause)
        self.status = status
        self.url = _shown(url)
        self.host = host
        self.hops = list(hops or [])
        self.headers = dict(headers or {})

    @classmethod
    def unreachable(cls, url: str, exc: BaseException, hops=None) -> "SourceHTTPError":
        kind = type(exc).__name__
        return cls(None, url, hops=hops,
                   reason=f"{_host(url) or 'the source'} did not answer ({kind}) — it is "
                          "tried again")

    @classmethod
    def unsafe(cls, url: str, exc: BaseException, hops=None) -> "SourceHTTPError":
        """okuro.net.guard refused a hop. A name that does not resolve is no
        answer (transient); an inward address is refused for good."""
        reason = str(getattr(exc, "reason", "") or "")
        if reason in ("unresolvable", "network", "timeout"):
            return cls.unreachable(url, exc, hops)
        return cls(None, url, hops=hops, error_class="permanent", error_cause="refused",
                   reason=f"okuro refused to fetch from {_host(url) or url}: {exc}")


# ── a response, a probe ──────────────────────────────────────────────────────────

class Response:
    """A streamed answer and the hops it took. Close it (or use ``with``)."""

    def __init__(self, resp, http, hops: list, url: str):
        self._resp = resp
        self._http = http
        self._it: Optional[Iterator[bytes]] = None
        self._buf = b""
        self.hops = hops
        self.url = url
        self.status = int(resp.status_code)
        self.headers = {k.lower(): v for k, v in resp.headers.items()}

    def iter_bytes(self, chunk: int = 1024 * 1024) -> Iterator[bytes]:
        if self._buf:
            b, self._buf = self._buf, b""
            yield b
        yield from (self._it or self._resp.iter_bytes(chunk))

    def read(self, n: Optional[int] = None) -> bytes:
        """Up to ``n`` bytes (all when None) — stops reading the stream there."""
        if n is None:
            return self._buf + b"".join(self._resp.iter_bytes())
        if self._it is None:
            self._it = self._resp.iter_bytes(min(max(n, 1), 64 * 1024))
        out = self._buf
        while len(out) < n:
            try:
                out += next(self._it)
            except StopIteration:
                break
        out, self._buf = out[:n], out[n:]
        return out

    def close(self) -> None:
        try:
            self._resp.close()
        finally:
            self._http.close()

    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


@dataclass
class ProbeResult:
    """One byte read through a download's own request (Range 0-0)."""

    url: str
    ok: bool
    status: Optional[int] = None
    hops: list = field(default_factory=list)
    bytes_read: int = 0
    range_honoured: Optional[bool] = None
    error_class: str = ""
    error_cause: str = ""
    reason: str = ""
    ms: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["hops"] = [asdict(h) if isinstance(h, Hop) else dict(h) for h in self.hops]
        return d


# ── the client ───────────────────────────────────────────────────────────────

def _default_validator(url: str):
    from okuro.net.guard import assert_safe_url

    return assert_safe_url(url)


class SourceClient:
    """THE client. ``purpose`` names the caller in the User-Agent.

    ``validator`` (url -> (host, addresses)) is okuro.net.guard's
    ``assert_safe_url`` unless a test names its own; every hop is pinned to
    the addresses it returned."""

    def __init__(self, purpose: str, *, connect_timeout: float = 15.0,
                 read_timeout: float = 60.0, max_redirects: int = 5,
                 validator: Optional[Callable[[str], tuple]] = None) -> None:
        self.purpose = purpose
        self.ua = user_agent(purpose)
        self.connect_timeout = float(connect_timeout)
        self.read_timeout = float(read_timeout)
        self.max_redirects = int(max_redirects)
        self.validator = validator or _default_validator

    def _http(self):
        import httpx

        # follow_redirects=False: a redirect is followed by open(), hop by
        # hop. trust_env=False: a proxy would resolve the name itself and
        # undo the pin.
        return httpx.Client(follow_redirects=False, trust_env=False,  # okuro-net: source_http
                            timeout=httpx.Timeout(self.read_timeout,
                                                  connect=self.connect_timeout))

    def open(self, url: str, *, method: str = "GET", auth: HostAuth = NO_AUTH,
             headers: Optional[dict] = None, params: Optional[dict] = None,
             start: Optional[int] = None, end: Optional[int] = None,
             raise_for_status: bool = True) -> Response:
        """One request, its redirects followed by hand (rules in the module
        doc). Raises :class:`SourceHTTPError` for no answer, a refused hop,
        or (``raise_for_status``) an HTTP status >= 400."""
        from okuro.net.guard import UnsafeURL, pinned_request

        if params:
            url = f"{url}{'&' if '?' in url else '?'}{urlencode(params, doseq=True)}"
        base = {"User-Agent": self.ua, "Accept-Encoding": "identity"}
        plain: dict = {}
        sensitive: dict = {}
        for k, v in (headers or {}).items():
            if k.lower() == "user-agent":
                continue                            # one agent, never a caller's
            (sensitive if k.lower() in _SENSITIVE else plain)[k] = v
        if start is not None:
            base["Range"] = f"bytes={int(start)}-" + ("" if end is None else str(int(end)))
        first = _host(url)
        current, meth = url, method.upper()
        hops: list[Hop] = []
        http = self._http()
        try:
            for _ in range(self.max_redirects + 1):
                try:
                    host, addresses = self.validator(current)
                except UnsafeURL as exc:
                    raise SourceHTTPError.unsafe(current, exc, hops) from None
                host = (host or _host(current)).lower()
                hop_headers = {**base, **plain}
                if host == first:
                    # a caller's raw credential: the first host only
                    hop_headers.update(sensitive)
                # the source's credential: every hop on the source's own
                # domains (a redirect to its CDN subdomain keeps it, so a
                # Range resume is honoured there), never another host
                hop_headers.update(auth.for_host(host))
                target, pin_headers, extensions = pinned_request(current, list(addresses))
                hop_headers.update(pin_headers)
                hop = Hop(host, urlsplit(current).path or "/")
                hops.append(hop)
                try:
                    req = http.build_request(meth, target, headers=hop_headers,
                                             extensions=extensions)
                    resp = http.send(req, stream=True)
                except Exception as exc:  # noqa: BLE001 — every transport failure is "no answer"
                    raise SourceHTTPError.unreachable(current, exc, hops) from None
                hop.status = int(resp.status_code)
                location = resp.headers.get("location")
                if resp.status_code in _REDIRECTS and location:
                    resp.close()
                    if resp.status_code == 303:
                        meth = "GET"
                    current = urljoin(current, location.strip())
                    continue
                if resp.status_code >= 400 and raise_for_status:
                    try:
                        body = b""
                        for chunk in resp.iter_bytes(_ERROR_BODY):
                            body += chunk
                            if len(body) >= _ERROR_BODY:
                                break
                    except Exception:  # noqa: BLE001 — the status is the answer
                        body = b""
                    finally:
                        resp.close()
                    raise SourceHTTPError(resp.status_code, current, body=body[:_ERROR_BODY],
                                          hops=hops,
                                          headers={k.lower(): v for k, v in resp.headers.items()})
                out = Response(resp, http, hops, current)
                http = None                         # the response owns it now
                return out
            raise SourceHTTPError(None, current, hops=hops, error_class="transient",
                                  error_cause="source_unavailable",
                                  reason=f"{_host(url)} redirected more than "
                                         f"{self.max_redirects} times — it is tried again")
        finally:
            if http is not None:
                http.close()

    # -- reads ------------------------------------------------------------------

    def get_json(self, url: str, params: Optional[dict] = None, *, auth: HostAuth = NO_AUTH,
                 headers: Optional[dict] = None, max_bytes: int = 64 * 1024 * 1024) -> Any:
        """GET JSON; raises :class:`SourceHTTPError` (typed)."""
        with self.open(url, auth=auth, headers=headers, params=params) as resp:
            body = resp.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise SourceHTTPError(resp.status, url, error_class="transient",
                                  error_cause="source_unavailable",
                                  reason=f"{_host(url)} answered more than {max_bytes} bytes")
        try:
            return json.loads(body)
        except ValueError:
            raise SourceHTTPError(resp.status, url, error_class="transient",
                                  error_cause="source_unavailable",
                                  reason=f"{_host(url)} answered something that is not JSON "
                                         "— it is tried again") from None

    def fetch(self, url: str, *, headers: Optional[dict] = None, auth: HostAuth = NO_AUTH,
              max_bytes: int = 64 * 1024 * 1024) -> tuple[int, bytes, dict]:
        """GET -> ``(status, body, headers)``: an HTTP error is a status, not
        a raise (the discovery feed counts it); no answer raises."""
        with self.open(url, auth=auth, headers=headers, raise_for_status=False) as resp:
            return resp.status, resp.read(max_bytes), dict(resp.headers)

    def read_range(self, url: str, start: int, end: int, *, auth: HostAuth = NO_AUTH,
                   headers: Optional[dict] = None) -> Optional[bytes]:
        """Bytes ``start..end`` (inclusive), or None — never more: a server
        that answers the Range with the whole body is refused, not read."""
        want = int(end) - int(start) + 1
        try:
            with self.open(url, auth=auth, headers=headers, start=start, end=end,
                           raise_for_status=False) as resp:
                if resp.status not in (200, 206):
                    return None
                body = resp.read(want + 1)
                if resp.status == 200 and len(body) > want:
                    return None
                return body
        except SourceHTTPError:
            return None

    # -- the download and its probe: ONE request builder ---------------------------

    def _open_file(self, url: str, *, auth: HostAuth, start: Optional[int],
                   end: Optional[int] = None) -> Response:
        """The request a file transfer sends — :meth:`download` and
        :meth:`probe` both, so a probe proves what a pull will send."""
        return self.open(url, auth=auth, start=start, end=end)

    def download(self, url: str, dest_path, *, auth: HostAuth = NO_AUTH,
                 expected_sha256: Optional[str] = None, byte_cap=None) -> None:
        """Resumable streamed download to ``dest_path``.

        A partial ``<dest>.part`` resumes with ``Range: bytes=<have>-``; a
        server that answers 200 instead of 206 restarts the file (never an
        append onto other bytes); 416 on a partial that is already whole
        finishes it. ``expected_sha256`` is verified by the one integrity
        rule (``acquire.verify_landed``: a mismatch is a permanent
        ``IntegrityError``, the file kept as ``<name>.unverified``).
        ``byte_cap`` (``byte_cap.ByteCap``) counts every
        chunk BEFORE it is written; past the cap ``ByteCapExceeded`` is raised
        and the partial is kept."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        have = tmp.stat().st_size if tmp.exists() else 0
        try:
            resp = self._open_file(url, auth=auth, start=have or None)
        except SourceHTTPError as exc:
            if exc.status != 416 or not have:
                raise
            total = str(exc.headers.get("content-range") or "").rpartition("/")[2]
            if not (total.isdigit() and int(total) == have):
                tmp.unlink(missing_ok=True)          # a partial longer than the file
                return self.download(url, dest, auth=auth, expected_sha256=expected_sha256,
                                     byte_cap=byte_cap)
            if byte_cap is not None:
                byte_cap.add(have)
        else:
            with resp:
                mode = "ab" if (have and resp.status == 206) else "wb"
                if mode == "wb":
                    have = 0                         # the server ignored the range
                if byte_cap is not None:
                    byte_cap.add(have)               # a resumed partial is bytes of this download
                with open(tmp, mode) as fh:
                    for chunk in resp.iter_bytes():
                        if byte_cap is not None:
                            byte_cap.add(len(chunk))
                        fh.write(chunk)
        tmp.replace(dest)
        if expected_sha256:
            # the one integrity rule (acquire.verify_landed): a mismatch is
            # permanent and the bytes are kept for inspection, never loaded
            from .acquire import verify_landed
            from .sources import ListedFile

            verify_landed([ListedFile(ref=dest.name, sha256=expected_sha256, local=dest.name)],
                          dest.parent, source=_host(url) or "the source")

    def probe(self, url: str, *, auth: HostAuth = NO_AUTH) -> ProbeResult:
        """ONE byte through the download's own request (``Range: bytes=0-0``,
        the same UA, auth and redirects): proves a pull would get its file,
        without downloading it. A server that ignores the Range gets the
        stream closed after the first byte."""
        t0 = time.monotonic()
        try:
            resp = self._open_file(url, auth=auth, start=0, end=0)
        except SourceHTTPError as exc:
            return ProbeResult(url=_shown(url), ok=False, status=exc.status, hops=exc.hops,
                               error_class=str(exc.error_class or ""),
                               error_cause=str(exc.error_cause or ""), reason=str(exc),
                               ms=int((time.monotonic() - t0) * 1000))
        with resp:
            got = resp.read(1)
        return ProbeResult(url=_shown(url), ok=bool(got) and resp.status in (200, 206),
                           status=resp.status, hops=resp.hops, bytes_read=len(got),
                           range_honoured=resp.status == 206,
                           ms=int((time.monotonic() - t0) * 1000))


def client(purpose: str, *, timeout: Optional[float] = None) -> SourceClient:
    """The client for ``purpose`` (tests replace this factory)."""
    if timeout is None:
        return SourceClient(purpose)
    return SourceClient(purpose, connect_timeout=timeout, read_timeout=timeout)


# ── Hugging Face's own transport: the same identity, the same types ─────────────────

def _hf_status(exc: BaseException) -> tuple[Optional[int], str]:
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    url = str(getattr(getattr(resp, "request", None), "url", "") or "") if resp is not None else ""
    return (int(status) if status else None), url


@contextmanager
def hf_errors(what: str = "https://huggingface.co"):
    """Type a ``huggingface_hub`` failure where it is raised: an HTTP answer
    by :func:`classify`, no answer transient. Anything else passes through."""
    try:
        yield
    except SourceHTTPError:
        raise
    except Exception as exc:  # noqa: BLE001 — re-raised unless it is an HTTP answer
        status, url = _hf_status(exc)
        if status is not None:
            body = b""
            try:
                body = exc.response.content[:_ERROR_BODY]          # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
            raise SourceHTTPError(status, url or what, body=body) from exc
        import httpx

        name = type(exc).__name__
        if isinstance(exc, (httpx.TransportError, TimeoutError, ConnectionError)) \
                or name == "LocalEntryNotFoundError":
            raise SourceHTTPError.unreachable(url or what, exc) from exc
        raise


__all__ = ["HostAuth", "Hop", "NO_AUTH", "ProbeResult", "Response", "SourceClient",
           "SourceHTTPError", "classify", "client", "hf_errors", "hf_identity", "user_agent"]
