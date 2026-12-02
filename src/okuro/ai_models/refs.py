# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: THE grammar of a model reference — source, repo, optional file —
#          and its one parser. Every reader of a pull's reference (acquire.
#          pull_model, the pull job's args, the runner's one-download rule,
#          authority's consent subject, budgets, the consent question's words,
#          the planner contract) parses it here, so a plan, a consent and a
#          download can never read the same text three ways (live
#          task-20261013-000603: "huggingface:<repo>:<file>" asked, consented,
#          and failed 6x at the resolver). What a source's repo looks like and
#          its own dialects (Civitai "<id>@<version>") are the source
#          adapter's (ai_models.sources) — no source is named here.
# index: SOURCES | class InvalidModelRef | class ModelRef | parse_model_ref |
#        normalize_pull_args
# AGENT_HEADER_END -->
"""Model references.

Grammar (one internal shape, :class:`ModelRef` = ``(source, repo, file)``)::

    <source>:<repo>                 huggingface:Org/Name · civitai:12345
    <source>:<repo>:<file>          huggingface:Org/Name:vae/x.safetensors
    <repo>                          Org/Name (a bare HuggingFace repo id)
    <repo>:<file>                   Org/Name:vae/x.safetensors
    {catalog_id, file}              the pull job's args shape

``file`` is a path inside the repo (or a glob, ``*Q4_K_M*``). The canonical
args are ``{"catalog_id": "<source>:<repo>", "file": "<file>"}`` — the
catalog id names the repo only, the way discovery, the licence store and
``model_discoveries`` name it.

A reference that cannot be read raises :class:`InvalidModelRef` (a
``ValueError``, cause ``invalid_args``): the same text fails the same way on
every retry, so it is an argument error, never a transient one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import sources as _sources

#: the sources okuro can download from, with the aliases it accepts — from
#: the source adapters (ai_models.sources): a new source is one adapter
SOURCES = _sources.aliases()

#: the cause okuro.jobs.failure files a bad reference under
CAUSE = "invalid_args"

#: what the planner and every refusal are told
GRAMMAR = ("'<source>:<repo>' (" + ", ".join(a.example for a in _sources.ADAPTERS.values())
           + ") or a bare HuggingFace repo id, with one file of the repo in args.file (or as "
           "'<source>:<repo>:<file>') — the file as the source's file list names it")


class InvalidModelRef(ValueError):
    """A model reference okuro cannot read; the message says why and how."""

    cause = CAUSE


@dataclass(frozen=True)
class ModelRef:
    source: str
    repo: str
    file: Optional[str] = None

    @property
    def catalog_id(self) -> str:
        """``<source>:<repo>`` — the repo, never the file."""
        return f"{self.source}:{self.repo}"

    @property
    def name(self) -> str:
        """The repo's own name (``Org/Name`` -> ``Name``)."""
        return self.repo.rsplit("/", 1)[-1]

    @property
    def text(self) -> str:
        """What the owner reads: ``huggingface:Org/Name / vae/x.safetensors``."""
        return self.catalog_id + (f" / {self.file}" if self.file else "")

    def args(self) -> dict:
        """The canonical args pair: ``catalog_id`` (+ ``file`` when one)."""
        return {"catalog_id": self.catalog_id, **({"file": self.file} if self.file else {})}


def _bad(raw, why: str) -> InvalidModelRef:
    return InvalidModelRef(f"{str(raw)!r} is not a model reference: {why} — use {GRAMMAR}")


def _file(raw, value) -> Optional[str]:
    f = str(value or "").strip()
    while f.startswith("./"):
        f = f[2:]
    f = f.lstrip("/")
    if not f:
        return None
    if "\\" in f or ".." in f.split("/"):
        raise _bad(raw, f"the file {f!r} leaves the repo")
    return f


def parse_model_ref(ref, file=None) -> ModelRef:
    """``ref`` (+ an explicit ``file``) -> :class:`ModelRef`. Raises
    :class:`InvalidModelRef`. A file named both inline and in ``file`` must
    be the same file."""
    raw = ref
    s = str(ref or "").strip()
    if not s:
        raise _bad(raw, "it is empty")
    if any(c.isspace() for c in s):
        raise _bad(raw, "it contains spaces")
    head, sep, rest = s.partition(":")
    if sep and head.lower() in SOURCES:
        source, body = SOURCES[head.lower()], rest
    elif sep and "/" in head:
        source, body = _sources.BARE, s        # "Org/Name:<file>" — a bare repo with its file
    elif sep:
        raise _bad(raw, f"unknown source {head!r} (known: {', '.join(_sources.names())})")
    else:
        source, body = _sources.BARE, s
    repo, _, inline = body.partition(":")
    repo = repo.strip().strip("/")
    if not repo:
        raise _bad(raw, "it names no repo")
    adapter = _sources.adapter(source)
    why = adapter.repo_problem(repo) or (f"{repo!r} is not a {source} repo id"
                                         if ".." in repo else None)
    if why:
        raise _bad(raw, why)
    f_inline, f_arg = _file(raw, inline), _file(raw, file)
    if f_inline and f_arg and f_inline != f_arg:
        raise _bad(raw, f"it names the file {f_inline!r} and args.file names {f_arg!r}")
    try:
        # a source's own dialects (Civitai "<id>@<version>") in the one form
        repo, f = adapter.canonical(repo, f_inline or f_arg)
    except ValueError as exc:
        raise _bad(raw, str(exc)) from None
    return ModelRef(source, repo, f)


def normalize_pull_args(args: dict) -> dict:
    """A pull's args with ``catalog_id`` / ``file`` in the canonical shape
    (every other key kept). Raises :class:`InvalidModelRef`."""
    a = dict(args or {})
    ref = parse_model_ref(a.get("catalog_id"), a.get("file"))
    a.pop("file", None)
    return {**a, **ref.args()}


__all__ = ["CAUSE", "GRAMMAR", "InvalidModelRef", "ModelRef", "SOURCES", "normalize_pull_args",
           "parse_model_ref"]
