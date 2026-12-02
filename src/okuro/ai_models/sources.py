# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: THE seam between okuro and a remote model source (Hugging Face,
#          Civitai — and any source added later). One adapter per source owns
#          everything source-specific about a remote FILE: the repo grammar and
#          its dialects, the ONE parser from the source's record to its file
#          list (the stored manifest AND the live listing the resolver reads),
#          the file REFERENCE every stage carries (Try, the planner's args, the
#          consent subject, the size check, the resolver), the default pick
#          when no file is named, the download, the remote partial identity.
#          Consumers never branch on the source; they call adapter(source).
#          THE matcher, select(): the one function that turns a file
#          reference into the listed files it names — the size check
#          (jobs.pull.named_file_gb) and the resolver (acquire.resolve_files)
#          both call it, so they can never disagree again (live
#          task-20261016-092045 step 6.1: one sized "<version>/<name>" against
#          the manifest, the other matched it against bare names and refused
#          it 3x). The contract every adapter keeps is a test parametrized
#          over names() (tests/ai_models/test_remote_file_contract.py).
# index: ListedFile | Source (the adapter contract) | HuggingFace | Civitai |
#        ADAPTERS / adapter / names / aliases / source_of | match / select /
#        matches / escape
# AGENT_HEADER_END -->
"""Remote model sources behind one seam.

A **file reference** is the one name of a remote file everywhere in okuro: the
path the source's own listing gives it, made unique across the release. Hugging
Face lists repo paths (``vae/model.safetensors``) — that is the reference.
Civitai lists files per VERSION by bare name; the reference is
``<version id>/<name>`` (the version is part of the file's identity: two
versions may ship the same name with different bytes). The adapter's
:meth:`Source.files` produces references from the source's record, and nothing
else in okuro composes or splits one.

Writing a reference:

* exactly as listed (``3404578/krea2.safetensors``, ``vae/model.safetensors``)
* a glob over references (``*Q4_K_M*``) — every listed file it matches
* a LEAF name, for a source whose files land by their leaf (``leaf_refs``):
  that file when exactly one listed file has the name

:func:`select` refuses — typed permanent, ``invalid_args`` — a reference that
names no listed file, or names files that would land on the same path.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional


@dataclass
class ListedFile:
    """One file a source lists, under its reference."""

    ref: str                          # THE file reference (see module doc)
    size: Optional[int] = None        # bytes as listed; None = not published
    sha256: Optional[str] = None
    role: str = "primary"             # identity.classify_remote_path
    size_exact: bool = True
    url: Optional[str] = None         # where the source serves it (None: the adapter knows)
    local: str = ""                   # where it lands, relative to the destination
    primary: bool = False             # the source marks it its main file
    meta: dict = field(default_factory=dict)   # the source's own record of the file


def _error(msg: str, *, permanent: bool = True, cause: str = "invalid_args"):
    from .acquire import AcquisitionError, FileRefError

    if permanent and cause == "invalid_args":
        return FileRefError(msg)
    return AcquisitionError(msg, error_class="permanent" if permanent else "transient",
                            error_cause=cause)


class Source:
    """The adapter contract. A new source subclasses this, registers in
    :data:`ADAPTERS`, and adds a fixture to the contract test."""

    name = ""
    #: how the owner reads the source's name
    label = ""
    #: the root of the source's model pages (``<root>/<repo>``); "" = none
    page_root = ""
    aliases: tuple = ()
    #: how the planner writes a reference of this source (GRAMMAR text)
    example = ""
    #: files land by their LEAF name, so a leaf names a file when unique
    leaf_refs = False
    #: the source publishes exact sizes + content hashes a Range read can
    #: compare (reconcile's partial identity)
    partial_identity = False
    #: the domains this source's token belongs to — each WITH its subdomains
    #: (``source_http.HostAuth.covers``). The one client sends the token to a
    #: hop on these domains only, the first request or a redirect: a CDN on the
    #: source's own subdomain keeps it (a Range resume needs it there), any
    #: other host never sees it — a download URL the source hands out may
    #: point anywhere.
    auth_hosts: tuple = ()
    #: the keys-catalog entry of this source's token (okuro/keys/catalog.yaml)
    credential = ""

    @classmethod
    def token_hosts(cls) -> tuple:
        """:attr:`auth_hosts` plus the hosts an installed extension adds for
        this source (its own mirror: okuro.extensions.add_source_hosts)."""
        from okuro import extensions

        return tuple(dict.fromkeys((*cls.auth_hosts, *extensions.source_hosts(cls.name))))
    #: the repo id NAMES the release (a Hugging Face "Org/Name"); otherwise the
    #: display name does (a Civitai number names nothing) — identity's ladder
    names_release = False
    #: the source's tags are FREE user tags: one counts for a version only when
    #: the model / version name says the same word (mode_classifier)
    free_user_tags = False

    # -- the credential, bound to the source's own hosts --------------------------
    def auth(self, storage=None):
        """``source_http.HostAuth`` of this source's token (empty without
        one), bound to :attr:`auth_hosts`."""
        from .credentials import auth_header
        from .source_http import HostAuth

        return HostAuth.of(self.token_hosts(), auth_header(self.name, storage))

    # -- the repo part of a model reference ------------------------------------
    def repo_problem(self, repo: str) -> Optional[str]:
        """None when ``repo`` reads as a repo of this source, else why not."""
        raise NotImplementedError

    def canonical(self, repo: str, file: Optional[str]) -> tuple[str, Optional[str]]:
        """``(repo, file)`` with this source's dialects folded into the one
        form (ValueError when they contradict each other)."""
        return repo, file

    # -- the record and its ONE parser ------------------------------------------
    def record(self, repo: str, *, storage=None, get_json: Optional[Callable] = None,
               revision: Optional[str] = None) -> Any:
        """The source's metadata record of ``repo`` (one GET, never a weight
        byte). None when it could not be read."""
        raise NotImplementedError

    def files(self, data: Any) -> Optional[list[ListedFile]]:
        """THE parser: every file the record lists, under its reference.
        None when the record is not a record of this source."""
        raise NotImplementedError

    def revision_of(self, data: Any) -> Optional[str]:
        return None

    def local_of(self, ref: str) -> str:
        """Where a file of this reference lands under its destination."""
        return ref

    def manifest_from_record(self, repo: str, data: Any):
        """The release manifest (``identity.Manifest``) of an already-fetched
        record — the same parser the resolver's listing uses."""
        from .identity import Manifest, RemoteFile, _finish

        m = Manifest(catalog_id=f"{self.name}:{repo}", source=self.name, ref=str(repo))
        listed = self.files(data)
        if listed is None:
            m.ok, m.note = False, "manifest unavailable (network, gated or gone)"
            return m
        m.revision = self.revision_of(data)
        m.files = [RemoteFile(path=f.ref, size=int(f.size or 0), sha256=f.sha256,
                              role=f.role, size_exact=f.size_exact) for f in listed]
        _finish(m.files)
        return m

    def manifest(self, repo: str, *, get_json: Optional[Callable] = None):
        return self.manifest_from_record(repo, self.record(repo, get_json=get_json))

    # -- the resolver's side -----------------------------------------------------
    def entry(self, repo: str, storage=None):
        """The CatalogEntry of ``repo`` (detail fetch), None when not found."""
        raise NotImplementedError

    def listing(self, entry, *, storage=None,
                fetch: Optional[Callable[[], Any]] = None) -> list[ListedFile]:
        """The live file list of ``entry`` — the source's record read by
        :meth:`files`, the parser the manifest is written with."""
        from .discovery import http_status

        repo = self.repo_of(entry)
        with http_status() as answered:
            data = fetch() if fetch is not None else self.record(
                repo, storage=storage, revision=self.revision_ref(entry))
        listed = self.files(data)
        if listed is None:
            code = answered.get("code")
            if code is not None and code >= 400:
                # the source answered: typed where it is known (401 sign in,
                # 403 refused, 404 gone are permanent; 429 / 5xx transient)
                from .source_http import SourceHTTPError

                host = self.auth_hosts[0] if self.auth_hosts else self.name
                raise SourceHTTPError(code, f"https://{host}/",
                                      reason="") from None
            raise _error(f"could not read the file list of {entry.catalog_id} at {self.name} "
                         "— it is tried again", permanent=False, cause="source_unreachable")
        return listed

    def repo_of(self, entry) -> str:
        return str(entry.catalog_id).split(":", 1)[-1]

    def revision_ref(self, entry) -> Optional[str]:
        return None

    def default_pick(self, entry, variant, listing: list[ListedFile]
                     ) -> tuple[list[str], str, list[str]]:
        """``(patterns, why, warnings)`` — what a pull fetches when it names no
        file, and what the pick itself finds missing (said, never refused)."""
        raise NotImplementedError

    def download(self, entry, resolved, dest, storage, *, byte_cap=None) -> list:
        """Fetch ``resolved`` (``acquire.ResolvedFiles``) into ``dest``;
        ``[BundleFile]`` of what landed."""
        raise NotImplementedError

    # -- the live proof of the download -------------------------------------------
    def probe_file(self, entry, listed: ListedFile, storage=None):
        """ONE byte of ``listed`` through the request :meth:`download` sends
        (its transport, identity, credential and redirects) —
        ``source_http.ProbeResult``. A source that cannot say has a download
        nobody can prove (the contract test fails it)."""
        raise NotImplementedError

    def sample_ref(self, storage=None) -> Optional[str]:
        """A file reference (``<source>:<repo>:<file>``) the source itself
        lists as popular — what :func:`probe` reads when no reference is
        named. None when the source could not be asked."""
        raise NotImplementedError

    def remote_identity(self, manifest, rf, *, range_fn=None) -> Optional[str]:
        return None

    # -- what okuro shows and reads about a model (metadata, never a file) ---------
    def page_url(self, repo: str) -> Optional[str]:
        """The model's own page on the source."""
        return None

    def licence_links(self, repo: str) -> list[dict]:
        """Where the owner reads the original licence: ``[{label, url}]``."""
        return []

    def licence_document(self, repo: str, *, get_json: Callable, get_text: Callable,
                         get_guarded_text: Callable) -> dict:
        """The licence document NOW (``licence_evidence._doc`` shape: url,
        kind, text, error). Never raises."""
        return {"url": self.page_url(repo), "kind": "none", "text": None,
                "error": f"{self.name} keeps no licence document okuro can read"}

    def card_url(self, repo: str) -> Optional[str]:
        """The model card's text (what the digest reads); None = no card."""
        return None

    def description(self, repo: str, page_url: Optional[str] = None, *,
                    get_json: Optional[Callable] = None) -> tuple[Optional[str], Optional[str]]:
        """``(text, error)``: the release's own description as plain text, for
        a source that has one instead of a card (the digest of a row okuro
        hides elsewhere quotes it word for word). ``page_url``: the page the
        row was found on (a source with several hosts answers from that one)."""
        return None, f"{self.label} has no description apart from its card"

    def metadata(self, repo: str, *, get_json: Optional[Callable] = None) -> Any:
        """The release's metadata record (one GET, never a weight byte) —
        the classifier's and unit_source's input. None on failure."""
        return self.record(repo, get_json=get_json)

    def trim_metadata(self, data: Any) -> dict:
        """The part of :meth:`metadata` okuro caches (model_release_meta)."""
        return dict(data) if isinstance(data, dict) else {}

    def mode_evidence(self, meta: dict):
        """``mode_classifier.ModeEvidence`` of a (trimmed) metadata record."""
        raise NotImplementedError

    def publisher(self, repo: str) -> Optional[str]:
        """The organisation that published ``repo`` — None when the source
        has none okuro can vouch for (judgement's trust rules)."""
        return None

    def identity_key(self, repo: str) -> Optional[str]:
        """ONE model across reuploads (D2e); None = the catalog id is it."""
        return None

    def chat_template_repo(self, repo: str) -> Optional[str]:
        """The repo the chat-template repair reads (ingest); None = none."""
        return None

    def release_kind(self, row: dict) -> Optional[dict]:
        """WHAT a stored release is, in the source's own words —
        ``{kind, of, others[, label]}``: kind lora | quant | finetune | merge |
        checkpoint | derived | original | other, ``of`` its base model.
        None when the source said nothing okuro kept (capabilities.artifact_kind
        words it)."""
        return None

    #: how a size read from :meth:`default_files` says which release it is
    #: ("" / None = the release is the whole listing)
    default_files_note: Optional[str] = None

    def default_files(self, files: list) -> list:
        """Of a release's listed files ``[(ref, bytes, role)]``, the ones a
        Try pulls by default (:meth:`default_pick`'s release) — what its
        download is sized on. A source whose listing is one release: all."""
        return list(files)


# ── Hugging Face ─────────────────────────────────────────────────────────────

_HF_REPO = re.compile(r"^[A-Za-z0-9][\w.\-]*(?:/[A-Za-z0-9_.\-]+)?$")


_HF = "https://huggingface.co"


class HuggingFace(Source):
    name = "huggingface"
    label = "Hugging Face"
    page_root = _HF
    aliases = ("hf",)
    example = "huggingface:Org/Name"
    partial_identity = True
    auth_hosts = ("huggingface.co",)
    credential = "huggingface"
    names_release = True

    def page_url(self, repo):
        return f"{self.page_root}/{repo}" if repo else None

    def licence_links(self, repo):
        return [{"label": "Model page — licence stated there", "url": self.page_url(repo)}] \
            if repo else []

    def licence_document(self, repo, *, get_json, get_text, get_guarded_text):
        """The repo's LICENSE file, else the card's ``license_link``, else
        its README (where an HF uploader declares the licence)."""
        from .credentials import auth_header
        from .identity import _HF_API
        from .licence_evidence import _LICENCE_FILE, _doc

        page = self.page_url(repo)
        hdr = auth_header(self.name)
        rec = get_json(f"{_HF_API}/{repo}", None, headers=hdr)
        if not isinstance(rec, dict):
            return _doc(page, "none", error="model record unavailable (network, gated or gone)")
        names = [str(x.get("rfilename")) for x in rec.get("siblings") or []
                 if isinstance(x, dict) and x.get("rfilename")]
        link = str(((rec.get("cardData") or {}).get("license_link")) or "").strip()
        files = [n for n in names if _LICENCE_FILE.match(n)]
        if link and not link.lower().startswith("http") and link.lstrip("./") in names:
            files = [link.lstrip("./")] + files
        gt = get_text
        if files:
            url, kind = f"{_HF}/{repo}/resolve/main/{files[0]}", "licence-file"
        elif link.lower().startswith("http"):
            url, kind, hdr = link, "licence-link", {}
            gt = get_guarded_text
        elif "README.md" in names:
            url, kind = f"{_HF}/{repo}/resolve/main/README.md", "model-card"
        else:
            return _doc(page, "none",
                        error="no licence file, licence link or model card in the repo")
        text, err = gt(url, hdr)
        return _doc(url, kind, text, err)

    def card_url(self, repo):
        return f"{_HF}/{repo}/resolve/main/README.md" if "/" in str(repo or "") else None

    def metadata(self, repo, *, get_json=None):
        from .credentials import auth_header
        from .discovery import _get_json
        from .identity import _HF_API
        from .unit_source import HF_META_EXPAND

        return (get_json or _get_json)(f"{_HF_API}/{repo}",
                                       {"blobs": "true", "expand": list(HF_META_EXPAND)},
                                       headers=auth_header(self.name))

    def trim_metadata(self, data):
        from .unit_source import trim_hf

        return trim_hf(data)

    def mode_evidence(self, meta):
        from .mode_classifier import evidence_from_hf

        return evidence_from_hf(meta)

    def publisher(self, repo):
        org = str(repo or "").split("/", 1)[0].strip().lower() if "/" in str(repo or "") else ""
        return org or None

    #: Hugging Face's ``base_model:<relation>:<repo>`` tag -> the kind
    _RELATION_KIND = {"adapter": "lora", "quantized": "quant", "finetune": "finetune",
                      "merge": "merge"}

    def release_kind(self, row):
        """The repo's ``base_model:<relation>:<repo>`` tags (the uploader's
        model card), else its ``lora`` tag; a bare ``base_model:<repo>`` is
        "derived", no base at all an original release."""
        import json as _json

        try:
            tags = [str(t) for t in _json.loads(row.get("source_tags") or "[]") or []]
        except (TypeError, ValueError):
            tags = []
        for rel, kind in self._RELATION_KIND.items():
            hits = [t.split(":", 2)[2] for t in tags if t.lower().startswith(f"base_model:{rel}:")]
            if hits:
                return {"kind": kind, "of": hits[0], "others": len(hits) - 1}
        if "lora" in {t.lower() for t in tags}:
            return {"kind": "lora", "of": row.get("base_model") or None, "others": 0}
        plain = [t.split(":", 1)[1] for t in tags
                 if t.lower().startswith("base_model:") and t.count(":") == 1]
        return ({"kind": "derived", "of": plain[0], "others": 0} if plain
                else {"kind": "original", "of": None, "others": 0})

    def identity_key(self, repo):
        from .identity import name_key

        return name_key(repo) or None

    def chat_template_repo(self, repo):
        return str(repo) if repo else None

    def repo_problem(self, repo):
        if _HF_REPO.match(repo) and ".." not in repo:
            return None
        if repo.count("/") > 1:
            return (f"{repo!r} is not a repo id (Org/Name) — a file inside the repo goes "
                    "after a ':' or in args.file")
        return f"{repo!r} is not a huggingface repo id"

    def record(self, repo, *, storage=None, get_json=None, revision=None):
        from .credentials import auth_header
        from .discovery import _get_json
        from .identity import _HF_API

        url = f"{_HF_API}/{repo}" + (f"/revision/{revision}" if revision
                                     and revision != "main" else "")
        return (get_json or _get_json)(url, {"blobs": "true"},
                                       headers=auth_header("huggingface", storage))

    def files(self, data):
        from .identity import classify_remote_path

        if not isinstance(data, dict) or not isinstance(data.get("siblings"), list):
            return None
        out = []
        for s in data["siblings"]:
            if not isinstance(s, dict) or not s.get("rfilename"):
                continue
            lfs = s.get("lfs") or {}
            raw = s.get("size") or lfs.get("size")
            size = int(raw) if raw else (0 if 0 in (s.get("size"), lfs.get("size")) else None)
            path = str(s["rfilename"])
            out.append(ListedFile(ref=path, size=size, sha256=lfs.get("sha256"),
                                  role=classify_remote_path(path, size or 0), local=path,
                                  meta=dict(s)))
        return out

    def revision_of(self, data):
        return data.get("sha") if isinstance(data, dict) else None

    def entry(self, repo, storage=None):
        from .discovery import get_hf_model

        return get_hf_model(repo, storage)

    def repo_of(self, entry):
        return str((entry.source_ref or {}).get("repo_id") or super().repo_of(entry))

    def revision_ref(self, entry):
        return (entry.source_ref or {}).get("revision", "main")

    def listing(self, entry, *, storage=None, fetch=None):
        if fetch is None:
            # huggingface_hub's own transport (token, endpoint, revision),
            # read as the record the manifest parser reads
            repo, rev = self.repo_of(entry), self.revision_ref(entry)

            def fetch():                                        # noqa: E306
                from .acquire import _hf_repo_files
                from .credentials import resolve_token

                rows = _hf_repo_files(repo, rev, resolve_token("huggingface", storage))
                return {"siblings": [{"rfilename": r["name"], "size": r.get("size_bytes"),
                                      **({"lfs": {"sha256": r["sha256"]}}
                                         if r.get("sha256") else {})}
                                     for r in rows]}
        return super().listing(entry, storage=storage, fetch=fetch)

    def default_pick(self, entry, variant, listing):
        from . import acquire as A

        names = [f.ref for f in listing]
        if (variant.format or "").lower() == "gguf":
            return (A.select_gguf_patterns(names, preferred=variant.quant),
                    f"one GGUF quant out of {len([n for n in names if n.lower().endswith('.gguf')])} "
                    f"in the repo — a multi-quant repo is never pulled wholesale", [])
        if entry.modality == "image":
            comps = A.select_image_components(names)
            if comps:
                return comps["patterns"], comps["why"], list(comps.get("warnings") or [])
            ckpt = A.select_image_checkpoint(names)
            return ([ckpt] if ckpt else ["*.safetensors"],
                    "the single all-in-one checkpoint, not the diffusers split", [])
        if entry.modality == "audio":
            return list(A._TTS_PULL_PATTERNS), ("the TTS servable set: weights, the voice "
                                                "bank, and config"), []
        return (["*.safetensors", "*.json", "*.model"],
                "the snapshot: weights plus the config files that describe them", [])

    def download(self, entry, resolved, dest, storage, *, byte_cap=None):
        from .acquire import _download_hf_patterns

        return _download_hf_patterns(entry, resolved.patterns, dest, storage, byte_cap=byte_cap)

    def probe_file(self, entry, listed, storage=None):
        """One byte through huggingface_hub's own session and headers — the
        transport ``snapshot_download`` fetches with (its token, okuro's
        identity, its redirect to the CDN). ``snapshot_download`` itself
        cannot read one byte; this is the request it sends."""
        import time

        from huggingface_hub import get_session, hf_hub_url
        from huggingface_hub.utils import build_hf_headers

        from .credentials import resolve_token
        from .source_http import Hop, ProbeResult, SourceHTTPError, hf_errors, hf_identity

        url = hf_hub_url(self.repo_of(entry), listed.ref, revision=self.revision_ref(entry))
        headers = build_hf_headers(token=resolve_token(self.name, storage),
                                   **hf_identity("model-download"))
        headers["Range"] = "bytes=0-0"
        t0 = time.monotonic()
        hops: list = []
        try:
            with hf_errors(url):
                with get_session().stream("GET", url, headers=headers,
                                          follow_redirects=True) as r:
                    hops = [Hop(str(h.url.host), str(h.url.path), h.status_code)
                            for h in r.history] + [Hop(str(r.url.host), str(r.url.path),
                                                       r.status_code)]
                    if r.status_code >= 400:
                        raise SourceHTTPError(r.status_code, str(r.url), hops=hops,
                                              body=r.read()[:512])
                    got = b""
                    for chunk in r.iter_bytes(1):
                        got = chunk[:1]
                        break
        except SourceHTTPError as exc:
            return ProbeResult(url=url, ok=False, status=exc.status, hops=exc.hops or hops,
                               error_class=str(exc.error_class), error_cause=exc.error_cause,
                               reason=str(exc), ms=int((time.monotonic() - t0) * 1000))
        status = hops[-1].status if hops else None
        return ProbeResult(url=url, ok=bool(got) and status in (200, 206), status=status,
                           hops=hops, bytes_read=len(got), range_honoured=status == 206,
                           ms=int((time.monotonic() - t0) * 1000))

    def sample_ref(self, storage=None):
        """The most-downloaded safetensors repo on the Hub, its first
        safetensors file — the Hub's choice, never a name in okuro's code."""
        from .credentials import auth_header
        from .discovery import _get_json
        from .identity import _HF_API

        rows = _get_json(_HF_API, {"sort": "downloads", "direction": -1, "limit": 1,
                                   "filter": "safetensors"},
                         headers=auth_header(self.name, storage))
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return None
        repo = str(rows[0].get("id") or rows[0].get("modelId") or "")
        listed = self.files(self.record(repo, storage=storage)) or []
        pick = next((f for f in listed if f.ref.endswith(".safetensors")),
                    listed[0] if listed else None)
        return f"{self.name}:{repo}:{pick.ref}" if repo and pick else None

    def remote_identity(self, manifest, rf, *, range_fn=None):
        from .identity import hf_remote_identity

        return hf_remote_identity(manifest.ref, rf, manifest.revision, range_fn=range_fn)


# ── Civitai ──────────────────────────────────────────────────────────────────

#: the model id, optionally "@<version>" (Civitai's own AIR form)
_CIVITAI_REPO = re.compile(r"^\d+(?:@\d+)?$")
_CIVITAI_API = "https://civitai.com/api/v1/models"


def _version_head(ref: str) -> tuple[str, str]:
    """``"<version>/<name>"`` -> (version, name); a bare name -> ("", name)."""
    head, sep, rest = str(ref).partition("/")
    return (head, rest) if sep and head.isdigit() else ("", str(ref))


class Civitai(Source):
    name = "civitai"
    label = "Civitai"
    page_root = "https://civitai.com/models"
    example = "civitai:<model id>"
    leaf_refs = True
    #: the token serves civitai.com and its subdomains: b2.civitai.com honoured
    #: a Range resume only with it (MEASURED 2026-10-16). A download that
    #: redirects to a foreign CDN (R2 cloudflarestorage, MEASURED 2026-10-18)
    #: is signed in its own query and never sees the token. A mirror is added
    #: by an extension (token_hosts).
    auth_hosts = ("civitai.com",)
    credential = "civitai"
    #: Civitai tags are chosen by each uploader, free text
    free_user_tags = True

    def repo_problem(self, repo):
        return None if _CIVITAI_REPO.match(repo) else f"{repo!r} is not a civitai repo id"

    @staticmethod
    def _model_id(repo) -> str:
        return re.split(r"[@/]", str(repo or ""), 1)[0]

    def page_url(self, repo):
        mid = self._model_id(repo)
        return f"{self.page_root}/{mid}" if mid else None

    def licence_links(self, repo):
        url = self.page_url(repo)
        return [{"label": "Civitai page — licence and permissions", "url": url}] if url else []

    def licence_document(self, repo, *, get_json, get_text, get_guarded_text):
        """The Civitai record's licence and permission fields."""
        import json as _json

        from .credentials import auth_header
        from .licence_evidence import _doc

        url = f"{_CIVITAI_API}/{self._model_id(repo)}"
        rec = get_json(url, None, headers=auth_header(self.name))
        if not isinstance(rec, dict):
            return _doc(url, "none", error="Civitai record unavailable (network or gone)")
        keep = {k: rec.get(k) for k in ("id", "name", "allowNoCredit", "allowCommercialUse",
                                        "allowDerivatives", "allowDifferentLicense", "nsfw",
                                        "creator") if k in rec}
        keep["modelVersions"] = [{k: v.get(k) for k in ("id", "name", "baseModel")}
                                 for v in rec.get("modelVersions") or [] if isinstance(v, dict)]
        return _doc(url, "civitai-record", _json.dumps(keep, indent=2, sort_keys=True))

    def trim_metadata(self, data):
        from .unit_source import trim_civitai

        return trim_civitai(data)

    def description(self, repo, page_url=None, *, get_json=None):
        """The model's own description from the Civitai host its page is on
        (only Civitai's own hosts, discovery.civitai_endpoints), as plain text."""
        import html as _html
        import urllib.parse as _up

        from .credentials import auth_header
        from .discovery import _get_json, civitai_endpoints

        host = _up.urlsplit(page_url or "").hostname
        try:
            api, _ = civitai_endpoints(host if host and not host.startswith("www.") else None)
        except ValueError as exc:
            return None, str(exc)
        mid = self._model_id(repo)
        data = (get_json or _get_json)(f"{api}/{mid}", None, headers=auth_header(self.name))
        if not isinstance(data, dict):
            return None, "the Civitai record is unavailable"
        raw = str(data.get("description") or "")
        text = re.sub(r"<(?:br|/p|/li|/h\d)\s*/?>", "\n", raw, flags=re.I)
        text = _html.unescape(re.sub(r"<[^>]+>", "", text))
        text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()
        return (text, None) if text else (None, "the Civitai record has no description")

    def mode_evidence(self, meta):
        from .mode_classifier import evidence_from_civitai

        return evidence_from_civitai(meta, (meta.get("modelVersions") or [{}])[0])

    def canonical(self, repo, file):
        """``civitai:<id>@<version>`` names a version (Civitai's AIR form): a
        file named with it is that version's file, ``<version>/<name>``."""
        mid, _, ver = str(repo).partition("@")
        if not ver or not file:
            return repo, file
        head, name = _version_head(file)
        if head and head != ver:
            raise ValueError(f"it names version {ver} and a file of version {head}")
        return mid, f"{ver}/{name}"

    def record(self, repo, *, storage=None, get_json=None, revision=None):
        from .credentials import auth_header
        from .discovery import _get_json

        mid = str(repo).partition("@")[0]
        return (get_json or _get_json)(f"{_CIVITAI_API}/{mid}",
                                       headers=auth_header("civitai", storage))

    def files(self, data):
        from .identity import classify_remote_path

        if not isinstance(data, dict) or not isinstance(data.get("modelVersions"), list):
            return None
        out = []
        for v in data["modelVersions"]:
            vid = str((v or {}).get("id") or "")
            for f in (v or {}).get("files") or []:
                name = str((f or {}).get("name") or "")
                if not name or not vid:
                    continue
                size = (int(round(float(f["sizeKB"]) * 1024))
                        if f.get("sizeKB") is not None else None)
                ftype = str(f.get("type") or "Model")
                sha = ((f.get("hashes") or {}).get("SHA256") or "").lower() or None
                role = classify_remote_path(name, size or 0)
                if role != "other" and ftype not in ("Model", "Pruned Model"):
                    role = "component"
                out.append(ListedFile(ref=f"{vid}/{name}", size=size, sha256=sha, role=role,
                                      size_exact=False, url=f.get("downloadUrl"), local=name,
                                      primary=bool(f.get("primary")),
                                      meta={**f, "version_id": vid}))
        return out

    def local_of(self, ref):
        return _version_head(ref)[1]

    #: Civitai's upload types that are an adapter over a base model
    _ADAPTER_TYPES = frozenset({"lora", "locon", "dora", "lycoris"})

    def release_kind(self, row):
        """Civitai's own TYPE of the upload (``type:<T>`` in the row's source
        words, catalog.CIVITAI_TYPE_TAG) over its ``baseModel``. A row stored
        before the type was kept: okuro's own task word for an adapter type
        (catalog._CIVITAI_TYPE_MAP "image-adapter"), only where no language
        model rewrote it; else None."""
        import json as _json

        try:
            tags = [str(t) for t in _json.loads(row.get("source_tags") or "[]") or []]
        except (TypeError, ValueError):
            tags = []
        ctype = next((t.split(":", 1)[1] for t in tags if t.lower().startswith("type:")), None)
        if ctype is None and not row.get("researched") \
                and str(row.get("use_case") or "") == "image adapter":
            ctype = "LORA"
        if not ctype:
            return None
        base = row.get("base_model") or None
        if ctype.lower() in self._ADAPTER_TYPES:
            return {"kind": "lora", "of": base, "others": 0}
        if ctype == "Checkpoint":
            return {"kind": "checkpoint", "of": base, "others": 0}
        return {"kind": "other", "of": base, "others": 0, "label": ctype}

    default_files_note = "its newest version (a Try pulls that one)"

    def default_files(self, files):
        """A Civitai model lists EVERY version it ever had (``<version>/<name>``):
        versions of one model, not models of a collection. A Try pulls the
        newest (:meth:`default_pick`: the entry's version, Civitai's first),
        so the size is that version's. Version ids grow with time — the
        largest is the newest: Civitai's first-listed version in 4 of 5 live
        records checked 2026-10-28; the fifth listed a Wan 2.2 HIGH/LOW LoRA
        pair (same size) in its own order. Read as one model each,
        52 listed models had no size (Juggernaut XL: 17 versions = "a
        collection") and 106 were sized by an old, smaller version (MEASURED
        2026-10-28)."""
        files = list(files)
        heads = [int(h) for f in files if (h := _version_head(f[0])[0])]
        if not heads:
            return files
        newest = str(max(heads))
        return [f for f in files if _version_head(f[0])[0] in (newest, "")]

    def entry(self, repo, storage=None):
        """The model's entry; ``<id>@<version>`` makes that version the
        entry's own (its default pick), None when the model has no such
        version."""
        from .catalog import from_civitai_model

        data = self.record(repo, storage=storage)
        if not isinstance(data, dict):
            return None
        ver = str(repo).partition("@")[2]
        version = None
        if ver:
            version = next((v for v in data.get("modelVersions") or []
                            if str((v or {}).get("id")) == ver), None)
            if version is None:
                return None
        return from_civitai_model(data, version)

    def repo_of(self, entry):
        mid = (entry.source_ref or {}).get("civitai_model_id")
        return str(mid) if mid else super().repo_of(entry).partition("@")[0]

    def default_pick(self, entry, variant, listing):
        """The entry's own version (the newest, or the one its reference
        names): the version's file of the variant's format, else its primary,
        else its first — the rule pulls always had."""
        from .acquire import select_civitai_file

        vid = str((entry.source_ref or {}).get("civitai_version_id") or "")
        mine = [f for f in listing if _version_head(f.ref)[0] == vid]
        if not mine:
            return [], f"version {vid or '?'} lists no file", []
        chosen = select_civitai_file([f.meta for f in mine], variant)
        pick = next(f for f in mine if f.meta is chosen)
        return [escape(pick.ref)], ("the version's primary file" if pick.primary
                                    else "the first file of the version"), []

    def download(self, entry, resolved, dest, storage, *, byte_cap=None):
        """Each picked file through the one client (``source_http``): its
        User-Agent, the token to Civitai's own hosts only, the CDN hop
        without it, Range resume, typed failures. The landed bytes are
        verified against the listed sha256 by the pull, once, for every
        source (``acquire.verify_landed``)."""
        from pathlib import Path

        from . import source_http
        from .acquire import _ROLE_WEIGHTS_EXT
        from .bundle import BundleFile

        http = source_http.client("model-download")
        auth = self.auth(storage)
        out = []
        for f in resolved.picked:
            if not f.url:
                raise _error(f"{entry.catalog_id}: the source lists no download address for "
                             f"{f.ref}", cause="not_acquirable")
            http.download(f.url, Path(dest) / f.local, auth=auth, byte_cap=byte_cap)
            size = (Path(dest) / f.local).stat().st_size
            role = "weights" if Path(f.local).suffix in _ROLE_WEIGHTS_EXT else "config"
            out.append(BundleFile(name=f.local, role=role, size_bytes=size))
        return out

    def probe_file(self, entry, listed, storage=None):
        """One byte of ``listed`` through :meth:`download`'s own request."""
        from . import source_http

        if not listed.url:
            raise _error(f"{entry.catalog_id}: the source lists no download address for "
                         f"{listed.ref}", cause="not_acquirable")
        return source_http.client("model-download").probe(listed.url, auth=self.auth(storage))

    def sample_ref(self, storage=None):
        """The most-downloaded checkpoint Civitai lists, its newest version's
        primary file — Civitai's choice, never a name in okuro's code."""
        from .credentials import auth_header
        from .discovery import _get_json

        data = _get_json(_CIVITAI_API, {"limit": 1, "sort": "Most Downloaded",
                                        "types": "Checkpoint", "nsfw": "false"},
                         headers=auth_header(self.name, storage))
        items = (data or {}).get("items") if isinstance(data, dict) else None
        if not items or not isinstance(items[0], dict):
            return None
        mid = items[0].get("id")
        vid = str(((items[0].get("modelVersions") or [{}])[0] or {}).get("id") or "")
        # the reference comes from the MODEL record the resolver reads, never
        # from the list: MEASURED 2026-10-16, the list endpoint names a file
        # "<name>_pruned_fp16.safetensors" that the model record (same file
        # id) names "<name>_418901.safetensors"
        listed = [f for f in (self.files(self.record(str(mid), storage=storage)) or [])
                  if _version_head(f.ref)[0] == vid] if mid else []
        pick = next((f for f in listed if f.primary), listed[0] if listed else None)
        return f"{self.name}:{mid}:{pick.ref}" if mid and pick else None


# ── the registry ─────────────────────────────────────────────────────────────

ADAPTERS: dict[str, Source] = {a.name: a for a in (HuggingFace(), Civitai())}

#: the source a reference with no "<source>:" prefix names (a bare repo id)
BARE = HuggingFace.name


def names() -> tuple[str, ...]:
    return tuple(ADAPTERS)


def aliases() -> dict[str, str]:
    """Every name a reference may use for a source -> its canonical name."""
    out = {}
    for a in ADAPTERS.values():
        out[a.name] = a.name
        for al in a.aliases:
            out[al] = a.name
    return out


def adapter(source: Optional[str]) -> Optional[Source]:
    return ADAPTERS.get(aliases().get(str(source or "").lower(), ""))


def source_of(catalog_id: str) -> Optional[Source]:
    return adapter(str(catalog_id or "").partition(":")[0])


# ── the live proof ───────────────────────────────────────────────────────────

def probe(source: Optional[str] = None, ref: Optional[str] = None, *, storage=None) -> dict:
    """Prove a source's download LIVE without downloading: the reference
    (``ref``, else the source's own :meth:`Source.sample_ref`) goes the way a
    pull goes — ``refs.parse_model_ref`` -> ``discovery.resolve_entry`` ->
    ``acquire.plan`` -> ``acquire.resolve_files`` (THE matcher) — and the
    picked file is read ONE byte through the adapter's download request
    (:meth:`Source.probe_file`). ``{source, ref, file, ok, status, hops, …}``;
    never raises. ``okuro models probe-sources`` prints it."""
    from .acquire import AcquisitionError, plan, resolve_files
    from .discovery import resolve_entry
    from .refs import InvalidModelRef, parse_model_ref

    out: dict = {"source": source or "", "ref": ref or "", "file": "", "ok": False}
    try:
        if ref:
            out["source"] = parse_model_ref(ref).source
        a = adapter(out["source"])
        if a is None:
            out["reason"] = f"no such source: {out['source']!r} (known: {', '.join(names())})"
            return out
        out["source"] = a.name
        ref = ref or a.sample_ref(storage)
        if not ref:
            out["reason"] = f"{a.name} did not answer the listing a sample is picked from"
            return out
        out["ref"] = ref
        m = parse_model_ref(ref)
        entry = resolve_entry(m.catalog_id, storage)
        if entry is None:
            out["reason"] = f"{m.catalog_id} could not be read at {a.name}"
            return out
        resolved = resolve_files(entry, plan(entry, file=m.file).variant, file=m.file,
                                 storage=storage)
        f = resolved.picked[0]
        out["file"] = f.ref
        out.update(a.probe_file(entry, f, storage).to_dict())
        out["url"] = out.get("url") or ""
        out["warnings"] = _probe_warnings(out)
    except (AcquisitionError, InvalidModelRef, ValueError) as exc:
        out.update(reason=str(exc), error_class=str(getattr(exc, "error_class", "") or ""),
                   error_cause=str(getattr(exc, "error_cause", "") or ""))
    return out


def _probe_warnings(out: dict) -> list[str]:
    """What a passing probe still says about the download: a host that
    ignores Range makes an interrupted pull restart from byte 0."""
    if out.get("ok") and out.get("range_honoured") is False:
        host = ((out.get("hops") or [{}])[-1] or {}).get("host") or "the download host"
        return [f"{host} ignored the Range request (HTTP {out.get('status')}) — an "
                f"interrupted pull of this source restarts from byte 0"]
    return []


# ── THE matcher ──────────────────────────────────────────────────────────────

def _as_listed(x, src: Optional[Source]) -> ListedFile:
    if isinstance(x, ListedFile):
        return x
    sha = None
    if isinstance(x, dict):
        ref = str(x.get("ref") or x.get("path") or x.get("name") or "")
        size = x.get("size", x.get("size_bytes"))
        sha = x.get("sha256")
    else:                                    # (ref, size, ...) rows
        ref, size = str(x[0]), (x[1] if len(x) > 1 else None)
    return ListedFile(ref=ref, size=int(size) if size is not None else None,
                      sha256=(str(sha).lower() if sha else None),
                      local=src.local_of(ref) if src else ref)


def match(listing: Iterable, file: str, source: Optional[str] = None) -> list[ListedFile]:
    """The listed files ``file`` names (no refusal): the exact reference,
    else every reference the glob matches, else — for a source whose files
    land by their leaf — every file of that leaf name."""
    src = adapter(source) if source else None
    items = [_as_listed(x, src) for x in listing]
    spec = str(file or "").strip()
    exact = [f for f in items if f.ref == spec]
    if exact:
        return exact
    hits = [f for f in items if fnmatch.fnmatch(f.ref, spec)]
    if not hits and src is not None and src.leaf_refs and "/" not in spec:
        hits = [f for f in items if fnmatch.fnmatch(src.local_of(f.ref), spec)]
    return hits


def select(listing: Iterable, file: str, source: str) -> list[ListedFile]:
    """The files a pull of ``file`` fetches — the ONE reading of a file
    reference (the size check and the resolver both call it). Raises
    ``acquire.FileRefError`` (permanent, ``invalid_args``) when it names no
    listed file, or files that would land on the same path."""
    items = list(listing)
    src = adapter(source)
    hits = match(items, file, source)
    if not hits:
        refs = [_as_listed(x, src).ref for x in items]
        shown = ", ".join(refs[:12]) + (f" and {len(refs) - 12} more" if len(refs) > 12 else "")
        raise _error(f"the file {file!r} is not in the {source} file list — it lists: "
                     f"{shown or '(nothing)'}")
    seen: dict = {}
    for f in hits:
        seen.setdefault(f.local or f.ref, []).append(f.ref)
    clash = {k: v for k, v in seen.items() if len(v) > 1}
    if clash:
        k, v = next(iter(clash.items()))
        raise _error(f"the file {file!r} names {len(v)} files that land on the same name "
                     f"{k!r}: {', '.join(v)} — name one of them")
    return hits


def escape(ref: str) -> str:
    """``ref`` as a glob that matches itself only (``[`` ``*`` ``?``)."""
    return re.sub(r"([\[\]*?])", r"[\1]", str(ref))


def matches(ref: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(ref, p) for p in patterns)


def __getattr__(name: str):
    # the typed refusal lives with AcquisitionError (acquire imports this
    # module lazily; this one never imports acquire at load time)
    if name == "FileRefError":
        from .acquire import FileRefError

        return FileRefError
    raise AttributeError(name)


__all__ = ["ADAPTERS", "Civitai", "FileRefError", "HuggingFace", "ListedFile", "Source", "adapter",
           "aliases", "escape", "match", "matches", "names", "probe", "select", "source_of"]
