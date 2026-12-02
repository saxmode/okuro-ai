# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The ISOLATED SCOPE an extension may run PRODUCE work in — content-
#          agnostic, and every guarantee is okuro's own code, not the
#          extension's word:
#            - its results, Make jobs and translations live in its OWN store
#              (a SQLite file + folder under :attr:`Isolation.home`, which must
#              lie outside the okuro home: never in okuro.db, a backup, or an
#              indexed root) — the asset store, Made and the translator run on
#              it unchanged;
#            - no word reaches a language model before the extension's word
#              check passed for the work (:func:`checked_words`; the bridge
#              refuses any call before it), and no file — a picture, a clip,
#              a sound — enters the work before its input check passed
#              (:func:`check_inputs`: an upload before it is kept, every file
#              a Make request names — the point of USE; a result moved in is
#              NOT looked at, owner 2026-11-05: "the check should not be in
#              the movement of images … add it when an image is added to a
#              prompt"), and
#            - every language-model call stays on this computer: the bridge
#              refuses any route that is not local-http on loopback
#              (:func:`refuse_route`), the cloud picture route is refused, and
#              the translator names the extension's local model (no routing,
#              no fallback);
#            - ComfyUI keeps nothing (saves under :data:`COMFY_SUBFOLDER`, which
#              Made never indexes; the run deletes its history and files);
#            - okuro's folder syncs, Prompt Sets and "Use in chat" do not run.
#          ONE context variable says "this work is isolated"; okuro asks it at
#          each chokepoint. Nothing enters it but an extension's request scope
#          (okuro.extensions.web) or an isolated queue's own run.
# index:
#   class Isolation          (what an extension declares)
#   def active / current / entered / def open_now (asked of okuro's API)
#   def outputs_into / output_scope / outputs_elsewhere (outputs only, normal rules)
#   def refuse_inside        (orchestrator tasks and Tries never start from inside)
#   def words_passed / checked_words / check_texts (no words reach a model before the
#       word check; a set of texts that passed in this process passes again unasked)
#   READS_* / def checking / def check_context (what a word check reads and the work it
#       is for, as okuro's call site names it — names and ids, never words)
#   class InputFile / def check_inputs / def request_inputs / def check_upload (no file
#       enters isolated work before the isolation's input check: READS_UPLOAD /
#       READS_INPUT)
#   COMFY_SUBFOLDER / REFUSED_CLOUD / REFUSED_ENDPOINT / REFUSED_UNCHECKED /
#   def is_loopback / def refuse_route
#   def store / reset_stores (the scope's own SQLite; okuro.db's table definitions;
#       _COLUMNS / _ensure_columns: its later columns, added by the store itself)
#   class IsolatedQueue / def queue (Make's queue: jobs in the store, runs in the scope)
#   def move_in              (a NORMAL Made result into an isolation's store,
#                             its Made folder by path)
#   def move_folder_in       (a Made folder, its subfolders — empty ones too —
#                             and every result in them, in one call)
#   def move_prompt_in       (a NORMAL stored Prompt into an isolation's store)
#   UNSCOPED / SCOPE_HEADER / def scope_name / def elsewhere (a page's state
#                             never crosses scopes: okuro.extensions.web)
#   FROM_NORMAL / READ_ONLY_NORMAL / class ReadOnlyNormal / def normal_store
#                            (an isolation reads normal okuro THROUGH, never
#                             writes it: a write naming its row is refused)
# AGENT_HEADER_END -->
"""The isolated scope: its own store, local-only language models, never in memory."""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional

log = logging.getLogger(__name__)

#: An isolated graph saves under this subfolder of ComfyUI's output folder;
#: Made's folder sync never indexes it, and the run deletes the files once
#: their bytes are in the isolation's store.
COMFY_SUBFOLDER = "okuro_isolated"
#: An isolated language-model call that would leave this computer.
REFUSED_CLOUD = ("isolated work: {provider} does not run on this computer, so this call was "
                 "refused — isolated work never leaves this computer (nothing was sent)")
#: A local-http route whose endpoint is not on this computer.
REFUSED_ENDPOINT = ("isolated work: {provider} answers at {endpoint}, which is not this "
                    "computer, so this call was refused (nothing was sent)")
#: An isolated language-model call before the isolation's word check passed
#: for the running work (:func:`checked_words`).
REFUSED_UNCHECKED = ("isolated work: {name}'s word check has not passed for this work, so "
                     "this language-model call was refused — no words reach a model before "
                     "it (nothing was sent)")


#: The scope a request runs in when no isolation holds it — the value of a
#: page's :data:`SCOPE_HEADER` for normal okuro (an Isolation may not take it).
UNSCOPED = "none"
#: The header a page stamps its PRODUCE writes with: the scope its state was
#: read or typed in. okuro.extensions.web refuses a write whose stamp is not
#: the scope the request runs in (isolation-carryover class fix, 2026-11-01).
SCOPE_HEADER = "x-okuro-scope"


def _no_check(texts: Iterable[Optional[str]]) -> None:
    return None


def _no_input_check(files: list) -> None:
    return None


@dataclass(frozen=True)
class Isolation:
    """An isolated scope, declared by an extension.

    ``home``: its own folder — outside the okuro home (refused otherwise), so
    no backup carries it and no index reads it. ``writer``: ``(provider,
    model)`` every language-model step of its work NAMES (the bridge then
    neither routes nor falls back; it must be local-http on loopback, or the
    bridge refuses). ``check_words(texts)``: raise to refuse a request before
    any call (and again on the words the model would get). ``instruction``:
    one more line every translator call carries. ``refused_word``: the
    writer's answer that means "refused" — ``on_refused()`` then raises.
    ``shows_hidden``: inside this scope, models and discovery rows okuro hides
    elsewhere (okuro.ai_models.hidden) are listed. ``check_inputs(files)``:
    raise to refuse a file (:class:`InputFile`) before it enters the work —
    an upload before it is kept, every file a Make request names, a result
    moved in (:func:`check_inputs`)."""

    name: str
    home: Path
    writer: tuple[str, str]
    check_words: Callable[[Iterable[Optional[str]]], None] = _no_check
    check_inputs: Callable[[list], None] = field(default=_no_input_check, compare=False)
    instruction: str = ""
    refused_word: Optional[str] = None
    on_refused: Optional[Callable[[], None]] = None
    shows_hidden: bool = False
    #: ``is_open()`` — may work run inside it NOW? An extension unlocked per
    #: session says False while locked. None = always open. A job started
    #: inside it waits while it is closed (jobs/work, :func:`open_now`).
    is_open: Optional[Callable[[], bool]] = field(default=None, compare=False)
    _id: str = field(default="", compare=False)

    def __post_init__(self):
        from okuro.db.engine import okuro_home

        if not str(self.name or "").strip() or self.name == UNSCOPED:
            raise ValueError(f"an isolation needs a name other than {UNSCOPED!r} "
                             f"(that one says: not isolated)")
        home = Path(self.home).expanduser().resolve()
        okh = okuro_home().expanduser().resolve()
        if home == okh or okh in home.parents:
            raise ValueError(f"an isolation's home must lie outside the okuro home ({okh}): "
                             f"{home} would be in its backups")
        object.__setattr__(self, "home", home)
        object.__setattr__(self, "_id", str(home))

    def files_dir(self) -> Path:
        return self.home / "files"

    def open(self) -> bool:
        """Is it open for work now (``is_open``; a failing check = closed)?"""
        if self.is_open is None:
            return True
        try:
            return bool(self.is_open())
        except Exception:  # noqa: BLE001 — cannot tell = closed
            return False

    def db(self):
        return store(self)

    def queue(self):
        return queue(self)


_ISO: contextvars.ContextVar[Optional[Isolation]] = contextvars.ContextVar(
    "okuro_isolation", default=None)


def current() -> Optional[Isolation]:
    """The isolation the running work is in, or None."""
    return _ISO.get()


def active() -> bool:
    return _ISO.get() is not None


#: The isolation a whole PROCESS writes its OUTPUTS into while it runs by
#: okuro's normal rules (owner 2026-11-01: an isolated Try's test job only
#: needs to know that the model it onboards belongs to the isolation, and to
#: save its outputs there). Only the store chokepoints read it (assets
#: store and folder, ComfyUI's output folder and history, the folder syncs);
#: the runtime ones (Make's queue and the extension's word check, the
#: translator, the bridge) read only :func:`current`.
_OUTPUTS: list[Optional[Isolation]] = [None]


def outputs_into(iso: Optional[Isolation]) -> None:
    """This process writes its outputs into ``iso``'s store (None: okuro's)."""
    if iso is not None and not isinstance(iso, Isolation):
        raise TypeError("outputs_into() takes an Isolation or None")
    _OUTPUTS[0] = iso


def output_scope() -> Optional[Isolation]:
    """The isolation outputs land in: the running one, else the process's
    output scope (:func:`outputs_into`), else None (okuro's store)."""
    return _ISO.get() or _OUTPUTS[0]


def outputs_elsewhere() -> bool:
    return output_scope() is not None


def scope_name() -> str:
    """The running scope's name: the isolation's, or :data:`UNSCOPED`."""
    iso = _ISO.get()
    return iso.name if iso is not None else UNSCOPED


@contextlib.contextmanager
def entered(iso: Isolation) -> Iterator[None]:
    """Run the block in ``iso`` (nests; restores what was there)."""
    if not isinstance(iso, Isolation):
        raise TypeError("entered() takes an Isolation")
    token = _ISO.set(iso)
    try:
        yield
    finally:
        _ISO.reset(token)


#: The isolation (its id) whose word check PASSED for the running work, or
#: None. Set only by :func:`checked_words` and an isolated queue's own run;
#: the bridge's guard (:func:`refuse_route`) asks it on every call.
_PASSED: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "okuro_isolation_words_passed", default=None)


def words_passed() -> bool:
    """May the running work's words reach a language model? Outside an
    isolation, and in one without a word check: yes. Inside one: only once
    its word check passed for this work (isolation-make-seams, 2026-11-02: the
    Make box's pick preview sent typed words to the isolation's writer and
    the kind-guess route with no word check)."""
    iso = _ISO.get()
    if iso is None or iso.check_words is _no_check:
        return True
    return _PASSED.get() == iso._id


@contextlib.contextmanager
def _passed(iso: Isolation) -> Iterator[None]:
    token = _PASSED.set(iso._id)
    try:
        yield
    finally:
        _PASSED.reset(token)


#: What an isolation's word check PASSED in this process, per isolation: the
#: set of texts of each passing call. The same texts asked again pass without
#: calling the check (a list run checks its rows ahead, then every row's own
#: Make steps ask the same texts — measured 2026-11-03: the age judge and the
#: prompt writer evicted each other on GPU0, ~2 loads per prompt). Only a pass
#: is kept; a refusal is asked again every time. Bounded.
_PASSED_TEXTS: dict = {}
_PASSED_MAX = 20000
_passed_lock = threading.Lock()


def _texts_key(texts: Iterable[Optional[str]]) -> frozenset:
    return frozenset(t for t in texts if isinstance(t, str) and t.strip())


#: What a word check reads, as the call site names it (``reads``): the person's
#: own words, the words a model would get after a writer, a term looked up
#: (researched) before any prompt is written.
READS_WORDS, READS_MODEL_WORDS, READS_RESEARCH = "words", "model_words", "research"
_CHECKING: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "okuro_isolation_checking", default=None)


@contextlib.contextmanager
def checking(**what: Any) -> Iterator[None]:
    """Name what the word checks inside the block are for (nests; a key set
    here wins over the one outside): ``reads`` (READS_*), and the work —
    ``ability``, ``engine``, ``job`` (a Make job's id), ``set_row`` ({run,
    row}), ``recipe``. Names and ids only, never words. None values are
    left out."""
    token = _CHECKING.set({**(_CHECKING.get() or {}),
                           **{k: v for k, v in what.items() if v is not None}})
    try:
        yield
    finally:
        _CHECKING.reset(token)


def check_context() -> dict:
    """What the running word check is for (:func:`checking`) — for an
    extension's check (its refusal can say where it read the words and for
    which work). Keys no call site named are absent. okuro never reads it."""
    return dict(_CHECKING.get() or {})


def check_texts(iso: Isolation, texts: Iterable[Optional[str]], *,
                reads: Optional[str] = None) -> None:
    """``iso``'s word check on ``texts`` (raises to refuse), asked only when
    this exact set of texts has not passed in this process before. ``reads``:
    what the texts are (READS_*), for the extension (:func:`check_context`)."""
    texts = list(texts)
    key = _texts_key(texts)
    with _passed_lock:
        seen = _PASSED_TEXTS.setdefault(iso.name, set())
        if key and key in seen:
            return
    with checking(reads=reads):
        iso.check_words(texts)
    if key:
        with _passed_lock:
            if len(seen) >= _PASSED_MAX:
                seen.clear()
            seen.add(key)


@contextlib.contextmanager
def checked_words(iso: Isolation, texts: Iterable[Optional[str]], *,
                  reads: Optional[str] = None) -> Iterator[None]:
    """``iso``'s word check on ``texts`` (it raises to refuse — the block
    never runs; :func:`check_texts`), then the block: inside ``iso`` its
    language-model calls may carry those words. The check itself runs
    unmarked: an extension's check that asked a bridge model would be
    refused, so it fails closed. ``reads``: as :func:`check_texts`."""
    check_texts(iso, texts, reads=reads)
    with _passed(iso):
        yield



# --- the input check: no file enters isolated work unchecked ---------------------------

#: What an input check reads (``reads`` of :func:`checking`): a file the person
#: adds, before it is kept; a file a Make request names (an upload or a Made
#: result, by its port). A result MOVED into the isolation is not looked at
#: (owner 2026-11-05) — it is checked when a request uses it (READS_INPUT).
#: Measured that day: the move checked every picture with a 17 GB vision model;
#: once a ComfyUI run took its GPU room each check waited ~2 min and was
#: refused, and 115 of 122 pictures never moved.
READS_UPLOAD, READS_INPUT = "upload", "input"
#: The store kinds a file input may have -> the medium the check is told.
_INPUT_MEDIA = {"image": "image", "illustration": "image", "video": "video",
                "audio": "audio", "3d": "3d"}


@dataclass(frozen=True)
class InputFile:
    """One file entering isolated work, as an isolation's input check gets
    it: ``path`` (read it; it is okuro's, never keep it), ``media`` (image,
    video, audio or 3d), and where it comes from — ``port`` (the request
    setting), ``asset`` (its store id), ``name`` (an upload's file name)."""

    path: Path
    media: str
    port: Optional[str] = None
    asset: Optional[str] = None
    name: Optional[str] = None


def check_inputs(iso: Optional[Isolation], files: Iterable[Optional[InputFile]], *,
                 reads: Optional[str] = None) -> None:
    """``iso``'s input check on ``files`` (it raises to refuse; the caller
    then stops — nothing is kept, sent or moved). Nothing to do outside an
    isolation (``iso`` None), for an isolation without an input check, or
    without files. ``reads``: READS_*, for the extension (:func:`check_context`)."""
    files = [f for f in files if f is not None]
    if iso is None or iso.check_inputs is _no_input_check or not files:
        return
    with checking(reads=reads):
        iso.check_inputs(files)


def asset_input(asset_id: Any, *, port: Optional[str] = None) -> Optional[InputFile]:
    """The input file a store id names, read the way a run reads it
    (assets.store.get_asset + resolve_file: inside an isolation its own store,
    then okuro.db), or None — not a store id, not a file of a medium, no
    file on disk (the run then refuses on its own)."""
    if not isinstance(asset_id, str) or not asset_id.strip() or len(asset_id) > 200:
        return None
    from okuro.assets import store

    row = store.get_asset(asset_id)
    media = _INPUT_MEDIA.get((row or {}).get("kind"))
    if media is None:
        return None
    path = store.resolve_file(row)
    return InputFile(Path(path), media, port=port, asset=asset_id) if path else None


def request_inputs(settings: Optional[dict]) -> list[InputFile]:
    """Every file a Make request's settings name — each setting (or item of a
    list setting) that is a store id of a picture, clip, sound or 3D file
    (:func:`asset_input`). The Make runner reads a port's file from the setting
    named after the port (module_runner.port_inputs); this reads every
    setting, so no port's file is missed. Words and numbers name nothing."""
    out: list[InputFile] = []
    for key, value in (settings or {}).items():
        for v in (value if isinstance(value, (list, tuple)) else [value]):
            f = asset_input(v, port=str(key))
            if f is not None and f not in out:
                out.append(f)
    return out


def _upload_media(filename: str, mime: Optional[str]) -> Optional[str]:
    major = (mime or "").lower().split("/", 1)[0]
    if major in ("image", "video", "audio"):
        return major
    from okuro.assets.store import _KIND_BY_EXT

    guess = _KIND_BY_EXT.get(Path(filename or "").suffix.lower())
    return guess[0] if guess and guess[0] in ("image", "video", "audio") else None


def check_upload(data: bytes, *, filename: str, mime: Optional[str]) -> None:
    """A file the person adds inside an isolation, BEFORE it is kept: the
    isolation's input check on its bytes (a temp file in the isolation's own
    home, removed after — on a refusal nothing of it stays). Outside an
    isolation, for a file of no medium (the caller refuses it) or an
    isolation without an input check: nothing."""
    iso = _ISO.get()
    if iso is None or iso.check_inputs is _no_input_check or not data:
        return
    media = _upload_media(filename, mime)
    if media is None:
        return
    import uuid

    incoming = iso.home / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(iso.home, 0o700)
        os.chmod(incoming, 0o700)
    except OSError:
        pass
    suffix = Path(filename or "").suffix.lower()
    path = incoming / f"{uuid.uuid4().hex}{suffix if len(suffix) <= 8 else ''}"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        check_inputs(iso, [InputFile(path, media, name=(filename or "file")[:120])],
                     reads=READS_UPLOAD)
    finally:
        try:
            path.unlink()
        except OSError:
            pass


class IsolationDenied(ValueError):
    """Work an isolated session asked for that cannot run inside its isolation —
    refused instead of run outside it (class fix, 2026-11-01)."""


#: A request an extension would isolate but whose path cannot run isolated
#: (okuro.extensions.web): the isolation's name. Work that would make or send
#: something refuses inside it — never runs unisolated.
_DENIED: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "okuro_isolation_denied", default=None)


def denied() -> Optional[str]:
    """The isolation the running request belongs to but cannot run in, or None."""
    return None if _ISO.get() is not None else _DENIED.get()


@contextlib.contextmanager
def denied_scope(name: str) -> Iterator[None]:
    token = _DENIED.set(name)
    try:
        yield
    finally:
        _DENIED.reset(token)


def refuse_if_denied(what: str) -> None:
    name = denied()
    if name:
        raise IsolationDenied(
            f"{what} does not run inside {name} yet, and {name} is unlocked — so it was "
            f"refused rather than run outside it. Nothing was made or sent.")


def refuse_inside(what: str) -> None:
    """Work that runs OUTSIDE every isolation — okuro's orchestrator tasks, an
    onboarding (a Try) and their agents — refuses to start from inside one:
    it would carry the isolated request out (live 2026-11-01: Tries of
    isolation-only models clicked inside an isolation ran okuro's onboarding,
    cloud agents and its test in normal okuro — 20 test results in normal Made)."""
    iso = _ISO.get()
    if iso is not None:
        raise IsolationDenied(
            f"{what} does not run inside {iso.name}: it runs in okuro's orchestrator, "
            f"outside {iso.name}, with agents that may use the cloud — so it was refused. "
            f"Nothing was queued or sent.")


def is_store(db) -> bool:
    """Is ``db`` an isolation's own store (one this process opened)?"""
    with _stores_lock:
        return any(db is s for s in _stores.values())


def unscoped(db=None):
    """okuro.db for ``None`` or an isolation's store, else ``db`` itself. okuro's
    catalog (Modules, Recipes, projects …) lives in okuro.db only; an isolation's
    store holds just :data:`TABLES`. Catalog readers resolve their handle here, so
    a scoped handle passed along never sends them to the wrong store (class fix,
    2026-11-01: two list paths failed with "no such table: modules")."""
    if db is None or is_store(db):
        from okuro.db import get_db

        return get_db()
    return db


def scoped_db():
    """okuro.db — or, inside an isolated scope, that isolation's own store (the
    asset store's rule, for every store whose tables are in :data:`TABLES`)."""
    iso = _ISO.get()
    if iso is not None:
        return iso.db()
    from okuro.db import get_db

    return get_db()


# --- normal okuro read through, never written (owner 2026-11-18) ------------------------
# An isolation is a SUPERSET of normal okuro: inside it, PRODUCE lists normal
# okuro's results, flows and cast too, marked "from normal" — read-only. Its own
# rows are never read from outside it (unchanged).

#: ``from_scope`` of a row read through from normal okuro.
FROM_NORMAL = "normal"
#: The machine code of a write refused because it names normal okuro's row.
READ_ONLY_NORMAL = "read_only_normal"
#: What that refusal says to a person.
READ_ONLY_WORDS = "This came from normal okuro — switch this mode off to change it."


class ReadOnlyNormal(Exception):
    """A write from inside an isolation on a row that lives in normal okuro
    (okuro.db): refused — never a silent no-op, never written. Not a
    ValueError/KeyError on purpose: no route's own 404/422 mapping may swallow
    it; the API answers it once (okuro.extensions.web.read_only_refused) as
    409 ``{code: read_only_normal, error, ids}``. ``ids`` = the rows it names."""

    code = READ_ONLY_NORMAL

    def __init__(self, ids: Iterable[Any] = (), message: str = READ_ONLY_WORDS):
        self.ids = [str(i) for i in ids if i]
        super().__init__(message)


def normal_store(db):
    """okuro.db when ``db`` is an isolation's store — the store a listing in
    it reads THROUGH (read-only) — else None (normal okuro reads only itself)."""
    if db is None or not is_store(db):
        return None
    from okuro.db import get_db

    return get_db()


def elsewhere(table: str, row_id: str) -> Optional[str]:
    """The OTHER scope whose store holds row ``row_id`` of ``table`` —
    :data:`UNSCOPED` for okuro.db, else an isolation's name — or None. A write
    naming such a row is refused (409), never answered "there is no such row":
    a page that re-creates a row it thinks was deleted elsewhere would carry
    the other scope's content into this one (live 2026-11-01: after an isolated
    session ended, the Make box's Prompt PUT answered 404 and its re-create
    put the isolation's words in okuro.db). An isolation's store that was
    never written holds nothing and is not opened."""
    if table not in TABLES:
        raise ValueError(f"{table} is not a table an isolation keeps")
    here = _ISO.get()
    sql = f"SELECT 1 FROM {table} WHERE id = ?"
    if here is not None:
        from okuro.db import get_db

        if get_db().fetchone(sql, (str(row_id),)):
            return UNSCOPED
    from okuro import extensions

    for other in extensions.isolations():
        if here is not None and other._id == here._id:
            continue
        if not (other.home / "store.db").is_file():
            continue
        if store(other).fetchone(sql, (str(row_id),)):
            return other.name
    return None


def open_now(name: str) -> bool:
    """Is the isolation ``name`` open for work now — asked of okuro's API
    (GET /api/extensions/isolations/{name}), where an extension's sessions
    live; a job's own process cannot see them. No answer = closed."""
    from okuro.sense.mcp_tools import _orch_request

    got = _orch_request("GET", f"/api/extensions/isolations/{name}")
    return bool(isinstance(got, dict) and got.get("open") is True)


def admit_make(engines: Iterable[Optional[str]], *, queue_iso: Optional["Isolation"] = None) -> None:
    """Every Make job's last check before it is queued: none from a denied
    request, and a model okuro hides outside an isolation runs only inside one
    that shows it (okuro.ai_models.hidden) — in normal okuro it refuses."""
    refuse_if_denied("Making this")
    # a model okuro hides elsewhere may run where its outputs land in an
    # isolation that shows it (an isolated Try's test of its own model)
    iso = queue_iso or _ISO.get() or _OUTPUTS[0]
    if iso is not None and iso.shows_hidden:
        return
    from okuro.ai_models.hidden import engine_hidden

    hidden = sorted({e for e in engines if e and engine_hidden(e)})
    if hidden:
        raise IsolationDenied(
            f"{', '.join(hidden)} is a model okuro shows only inside an isolated scope, so it "
            f"runs only there. Nothing was made.")


# --- the bridge's guard ------------------------------------------------------------------

def is_loopback(endpoint: Optional[str]) -> bool:
    """True when ``endpoint`` (a URL or a bare host) names this computer — okuro.net.loopback decides."""
    from okuro.net.loopback import is_loopback as _one

    return _one(endpoint)


def refuse_route(provider: str, config: Optional[dict],
                 endpoint: Optional[str] = None) -> Optional[str]:
    """Why an isolated call may NOT take this bridge route, or None (it may,
    or the work is not isolated). Only once the isolation's word check
    passed for this work (:func:`words_passed` — every language-model call
    passes this line, so no caller can send words before it), and only a
    ``local-http`` provider whose endpoint is this computer: a CLI provider
    is a cloud model, a local-http one pointed at another host is another
    computer."""
    if not active():
        return None
    if not words_passed():
        return REFUSED_UNCHECKED.format(name=_ISO.get().name)
    cfg = config or {}
    if cfg.get("type", "cli") != "local-http":
        return REFUSED_CLOUD.format(provider=provider or "this provider")
    ep = endpoint or cfg.get("endpoint")
    if not is_loopback(ep):
        return REFUSED_ENDPOINT.format(provider=provider or "this provider",
                                       endpoint=ep or "no address")
    return None


# --- the store ---------------------------------------------------------------------------

#: okuro.db tables isolated work writes — created here from okuro.db's own
#: definitions, so the code that writes them runs on this store unchanged.
TABLES = ("assets", "asset_tags", "recipe_translations", "kind_guesses", "made_folders",
          "made_folder_items", "prompt_lists", "prompt_sets", "prompt_set_runs",
          "prompt_set_rows", "kind_favourites", "engine_bench", "prompt_research",
          "prompt_research_rounds", "prompt_research_terms", "arena_votes", "studio_flows",
          "studio_flow_runs", "studio_takes",
          # Made playlists (migration 262): a scope's own lists of clips
          "made_playlists", "made_playlist_items",
          # Studio v2 S3ab: translate preview tickets — a scope's own
          "studio_previews",
          # Studio v2 S2-a: the reader's cache and the user's own lenses
          "studio_readings", "studio_lenses",
          # Studio v2 S3c: the "use as" answers the role compiler remembers
          "studio_answers",
          # Film plan A1 (migration 266): the people, places and looks a scope keeps
          "studio_cast",
          # Film plan A2 (migration 267): a scope's films — cast + ordered shots
          "studio_films",
          # Character I (migration 269): a scope's same-person checks
          "studio_identity_checks")
_MIGRATIONS = ("080_assets_bucket.sql", "214_recipe_translations.sql", "233_made_folders.sql",
               "216_prompt_sets.sql", "239_prompt_research.sql",
               "241_prompt_research_rounds.sql", "243_arena_votes.sql", "248_studio_flows.sql",
               "249_studio_flow_runs.sql", "251_studio_previews.sql", "252_studio_readings.sql",
               "253_studio_answers.sql", "262_made_playlists.sql", "266_studio_cast.sql",
               "267_studio_films.sql", "269_studio_identity_checks.sql",
               # re-runnable cleanup: runs and takes of flows that are gone (DELETEs only)
               "284_studio_orphan_runs.sql")
#: Later COLUMNS of the isolation's own tables (an okuro.db migration that is
#: an ALTER cannot be in :data:`_MIGRATIONS`: those re-run on every open). The
#: isolation owns them here and adds each one that is MISSING on every store
#: open — idempotent, and never dependent on okuro.db having been migrated
#: first (class fix, S3e review I1: a store opened before the daemon migrated
#: okuro.db never got the columns in that process). (table, column, declaration)
_COLUMNS = (
    # Studio v2 S3e (migration 254_studio_takes_step): a role plan's step takes
    ("studio_takes", "step", "INTEGER NOT NULL DEFAULT 0"),
    ("studio_takes", "plan", "TEXT"),
    # Lists runs carry the request options of a Make (261_prompt_set_run_options): the camera first
    ("prompt_set_runs", "options", "TEXT"),
)
#: Indexes on those columns (IF NOT EXISTS: re-run on every open).
_COLUMN_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_studio_takes_step ON studio_takes(run_id, node_id, step)",
)
_KIND_GUESSES = (
    "CREATE TABLE IF NOT EXISTS kind_guesses (key TEXT PRIMARY KEY, words TEXT NOT NULL, "
    "kind TEXT, via TEXT NOT NULL CHECK (via IN ('translator', 'bridge')), "
    "provider TEXT NOT NULL, model TEXT NOT NULL DEFAULT '', "
    "created_at TEXT NOT NULL DEFAULT (datetime('now')))")
#: The model shelf's own choices (migrations 218 + 220, as okuro.db holds them
#: after both — 220 rebuilds engine_bench and cannot run twice): an
#: isolation keeps its own favourites and bench (isolation-make-seams,
#: 2026-11-02: a favourite set inside an isolation overwrote okuro's row and
#: named an isolation-only model outside it).
_SHELF = (
    "CREATE TABLE IF NOT EXISTS kind_favourites (module TEXT NOT NULL, kind TEXT NOT NULL, "
    "engine TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')), "
    "updated_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (module, kind))",
    "CREATE TABLE IF NOT EXISTS engine_bench (module TEXT NOT NULL, engine TEXT NOT NULL, "
    "benched_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (module, engine))")

_stores_lock = threading.Lock()
_stores: dict[str, Any] = {}


#: what SQLite says when another process added the same column / index first
_ALREADY = ("duplicate column name", "already exists")


def _ensure_columns(db) -> None:
    """Add each of :data:`_COLUMNS` the store lacks, then :data:`_COLUMN_INDEXES`
    — on every open, whatever okuro.db's state. Not best-effort: a store that
    cannot take its own columns must not be used half-shaped. Two processes
    opening the same old store at once may both see a column missing: the one
    that loses the race gets "duplicate column name" — the column IS there,
    so that is success, confirmed by reading the schema again (S3e review N7)."""
    import sqlite3

    for table, column, decl in _COLUMNS:
        have = {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}
        if column in have:
            continue
        try:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except sqlite3.OperationalError as exc:
            if not any(w in str(exc).lower() for w in _ALREADY):
                raise
            again = {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}
            if column not in again:
                raise
    for ddl in _COLUMN_INDEXES:
        try:
            db.execute(ddl)
        except sqlite3.OperationalError as exc:
            if not any(w in str(exc).lower() for w in _ALREADY):
                raise


def _top_up(db) -> None:
    """Add a column okuro.db's table has and this store's lacks (a later
    migration's ALTER). Best-effort."""
    try:
        from okuro.db import get_db

        main = get_db()
        for table in TABLES:
            mine = {r["name"] for r in db.fetchall(f"PRAGMA table_info({table})")}
            for col in main.fetchall(f"PRAGMA table_info({table})"):
                if col["name"] in mine:
                    continue
                default = (f" DEFAULT {col['dflt_value']}"
                           if col.get("dflt_value") is not None else "")
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col['name']} "
                           f"{col.get('type') or ''}{default}")
    except Exception as exc:  # noqa: BLE001
        log.debug("isolation store: column top-up skipped (%s)", exc)


def store(iso: Isolation):
    """``iso``'s own database (opened once per process, schema ensured; the
    folder created owner-only)."""
    with _stores_lock:
        db = _stores.get(iso._id)
        if db is None:
            from okuro.db.sqlite import MIGRATIONS_DIR, SQLiteDB

            iso.home.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(iso.home, 0o700)
            except OSError:
                pass
            db = SQLiteDB(iso.home / "store.db")
            for name in _MIGRATIONS:
                db.conn.executescript((MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
            db.execute(_KIND_GUESSES)
            for ddl in _SHELF:
                db.execute(ddl)
            _ensure_columns(db)
            _top_up(db)
            _stores[iso._id] = db
        return db


def reset_stores() -> None:
    """Test seam: close every open isolation store, forget every queue and a
    process's output scope."""
    _OUTPUTS[0] = None
    with _stores_lock:
        for db in _stores.values():
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass
        _stores.clear()
    with _queues_lock:
        _queues.clear()


# --- Make's queue ------------------------------------------------------------------------

_queues_lock = threading.Lock()
_queues: dict[str, Any] = {}
#: Test seam: Isolation -> a queue (an IsolatedQueue built by the test).
QUEUES: dict[str, Any] = {}


_classes: list = []


def _queue_class():
    if _classes:
        return _classes[0]
    from okuro.media.make import JobStore, MakeQueue

    class IsolatedJobStore(JobStore):
        """``make_jobs`` in the isolation's store."""

        def __init__(self, iso: Isolation):
            super().__init__()
            self._iso = iso

        def db(self):
            if self._db is None:
                self._db = store(self._iso)
            return super().db()

    class IsolatedQueue(MakeQueue):
        """Make's queue for one isolation: the extension's word check before
        a request is prepared (before any language-model call — the kind
        guess included: :func:`checked_words`), then its input check on every
        file the request names (:func:`request_inputs` — the ONE place a Make
        request's pictures, clips and sounds are checked: a new make, several
        models, More, every Made action, a retry, Studio), every job run inside the
        scope with its words marked passed (a worker thread inherits no
        context; a job exists only once its request passed), jobs kept in
        the isolation's store, never run again on their own after a restart
        — settled instead (:meth:`resume_orphans`)."""

        def __init__(self, iso: Isolation, **kw):
            kw.setdefault("store", IsolatedJobStore(iso))
            super().__init__(**kw)
            self.iso = iso

        def _prepare(self, **request):
            # what the extension's check reads at submit time, and for which work:
            # the words as the job will carry them (make.canonical_words — owner
            # decision 2026-11-25 A), so a check made ahead of this Make (a list
            # run's write-ahead, a translate preview) and the job's own later checks
            # (the research term finder) read the very texts this one passed
            from okuro.media.make import canonical_words

            row = request.get("set_row") or {}
            with checking(ability=request.get("ability"), engine=request.get("engine"),
                          set_row={"run": row["run"], "row": row.get("row")}
                          if row.get("run") else None):
                with checked_words(self.iso, [canonical_words(request.get("words")),
                                              request.get("tweak_words"),
                                              *(request.get("changes") or [])],
                                   reads=READS_WORDS):
                    with entered(self.iso):
                        # before anything reads them: the files, as the run reads them
                        check_inputs(self.iso, request_inputs(request.get("settings")),
                                     reads=READS_INPUT)
                        return super()._prepare(**request)

        def _run(self, job) -> None:
            row = getattr(job, "set_row", None) or {}
            with entered(self.iso), _passed(self.iso), checking(
                    ability=getattr(job, "ability", None), engine=getattr(job, "engine", None),
                    job=getattr(job, "id", None),
                    set_row={"run": row["run"], "row": row.get("row")} if row.get("run") else None):
                super()._run(job)

        def resume_orphans(self) -> list[str]:
            """An isolated job is never run again on its own — no unlocked
            session asked for it — so one whose process ended is SETTLED:
            failed, saying why. Measured 2026-11-03: it waited "In line" for
            good and could not be removed. A job the owner PAUSED stays
            paused in this line (owner 2026-11-04: Pause survives a restart) —
            it runs only on his Resume, inside the unlocked scope — unless
            what asked for it has ended (make.owner_ended): then it is
            cancelled, saying why, paused or not. Resumes nothing (``[]``)."""
            from okuro.media.make import (FAILED, WAITING, _end_with_owner, _me, _now,
                                          _owner_alive, job_from_row, owner_ended)

            if self._store is None:
                return []
            me = _me()
            for row in self._store.active():
                pid, start = int(row["owner_pid"]), int(row["owner_start"] or 0)
                if (pid, start) == me or _owner_alive(pid, start):
                    continue
                if not self._store.claim(row, me):
                    continue
                job = job_from_row(row)
                ended = owner_ended(job)
                if ended:
                    _end_with_owner(job, ended)
                    self._store.save(job, owner=me)
                    continue
                if row.get("state") == WAITING and job.paused:
                    job.pct, job.retry_at = None, None
                    with self._lock:
                        if job.id not in self._jobs:
                            self._jobs[job.id] = job
                            self._order.append(job.id)
                    self._store.save(job, owner=me)
                    continue
                job.state, job.message, job.pct = FAILED, "Stopped by a restart", None
                job.error = ("stopped: okuro restarted while it ran, and work in this scope "
                             "is never run again on its own — make it again")
                job.finished_at = _now()
                self._store.save(job, owner=me)
            return []

    _classes.append((IsolatedJobStore, IsolatedQueue))
    return _classes[0]


def queue_types():
    """``(IsolatedJobStore, IsolatedQueue)`` — for an extension's tests."""
    return _queue_class()


def queue(iso: Isolation):
    """``iso``'s Make queue (one per process)."""
    if iso._id in QUEUES:
        return QUEUES[iso._id]
    with _queues_lock:
        q = _queues.get(iso._id)
        if q is None:
            _, IsolatedQueue = _queue_class()
            q = IsolatedQueue(iso, workers=0)       # one worker per GPU, as QUEUE
            _queues[iso._id] = q
        return q


# --- move a normal result in ---------------------------------------------------------------

#: The kinds Made lists — only those move.
MADE_KINDS = ("image", "illustration", "video", "audio", "text", "3d")


def _normal_file(row: dict) -> Optional[Path]:
    from okuro.db.engine import okuro_home

    if row.get("abs_path"):
        return Path(row["abs_path"])
    if row.get("rel_path"):
        root = Path(os.environ.get("OKURO_ASSETS_DIR", str(okuro_home() / "assets")))
        return root / row["rel_path"]
    return None


def _moved_ids(main: Any, asset_id: str) -> list[str]:
    """A NORMAL Made result's id and its derived extras' ids (KeyError: no
    Made result)."""
    first = main.fetchone("SELECT * FROM assets WHERE id = ?", (str(asset_id),))
    if not first or first["kind"] not in MADE_KINDS:
        raise KeyError(asset_id)
    try:
        meta = json.loads(first.get("meta") or "{}")
    except (TypeError, ValueError):
        meta = {}
    return list(dict.fromkeys([str(asset_id)] + [str(e["id"]) for e in meta.get("extras") or []
                                                 if isinstance(e, dict) and e.get("id")]))


def move_in(iso: Isolation, asset_id: str, *, main: Any = None) -> dict:
    """Move one NORMAL Made result — its row, tags, derived extras and bytes —
    out of okuro.db and okuro's folders into ``iso``'s store. Its Made folder
    comes along by path (media/made_folders: the same names, made in the
    store where missing). No input check here: a moved result is checked
    when a request uses it (:func:`check_inputs`, READS_INPUT — owner
    2026-11-05). Raises ``KeyError`` for an id okuro.db does not hold as a
    Made item."""
    from okuro.media import made_folders

    if main is None:
        from okuro.db import get_db

        main = get_db()
    ids = _moved_ids(main, asset_id)
    dest_db = store(iso)
    path = made_folders.path_of(made_folders.folder_of([str(asset_id)], db=main)
                                .get(str(asset_id)), db=main)
    dest_folder = made_folders.ensure_path(path, db=dest_db) if path else None
    dest_dir = iso.files_dir() / "moved"
    dest_dir.mkdir(parents=True, exist_ok=True)
    moved, files = [], 0
    for aid in ids:
        row = main.fetchone("SELECT * FROM assets WHERE id = ?", (aid,))
        if not row:
            continue
        row = dict(row)
        tags = [r["tag"] for r in main.fetchall(
            "SELECT tag FROM asset_tags WHERE asset_id = ?", (aid,))]
        src = _normal_file(row)
        rel = None
        if src is not None and src.is_file():
            dest = dest_dir / f"{aid}{src.suffix.lower()}"
            shutil.move(str(src), str(dest))
            rel = str(dest.relative_to(iso.files_dir()))
            files += 1
        cols = [c for c in row if c not in ("rel_path", "abs_path")]
        with dest_db.write():
            dest_db.execute(
                f"INSERT OR REPLACE INTO assets ({', '.join(cols)}, rel_path, abs_path) "
                f"VALUES ({', '.join('?' for _ in cols)}, ?, NULL)",
                tuple(row[c] for c in cols) + (rel,))
            for t in set(tags) | {"moved"}:
                dest_db.execute("INSERT OR IGNORE INTO asset_tags (asset_id, tag) VALUES (?, ?)",
                                (aid, t))
            if dest_folder:
                dest_db.execute("INSERT OR REPLACE INTO made_folder_items (asset_id, folder_id) "
                                "VALUES (?, ?)", (aid, dest_folder))
        with main.write():
            main.execute("DELETE FROM asset_tags WHERE asset_id = ?", (aid,))
            main.execute("DELETE FROM made_folder_items WHERE asset_id = ?", (aid,))
            main.execute("DELETE FROM assets WHERE id = ?", (aid,))
        moved.append(aid)
    return {"moved": moved, "files": files}


def move_prompt_in(iso: Isolation, prompt_id: str, *, main: Any = None) -> dict:
    """Move one NORMAL stored Prompt (its draft lists ride in its row) out of
    okuro.db into ``iso``'s store — the stored-Prompt sibling of
    :func:`move_in`. A list run that named it keeps its own frozen copy and
    only loses the link (``ON DELETE SET NULL``); ``runs`` says how many.
    Raises ``KeyError`` for an id okuro.db does not hold as a stored Prompt."""
    if main is None:
        from okuro.db import get_db

        main = get_db()
    row = main.fetchone("SELECT * FROM prompt_sets WHERE id = ?", (str(prompt_id),))
    if not row:
        raise KeyError(prompt_id)
    row = dict(row)
    dest_db = store(iso)
    have = {r["name"] for r in dest_db.fetchall("PRAGMA table_info(prompt_sets)")}
    cols = [c for c in row if c in have]
    runs = main.fetchone("SELECT COUNT(*) AS n FROM prompt_set_runs WHERE prompt_set_id = ?",
                         (str(prompt_id),))["n"]
    with dest_db.write():
        dest_db.execute(f"INSERT OR REPLACE INTO prompt_sets ({', '.join(cols)}) "
                        f"VALUES ({', '.join('?' for _ in cols)})", tuple(row[c] for c in cols))
    with main.write():
        main.execute("UPDATE prompt_set_runs SET prompt_set_id = NULL WHERE prompt_set_id = ?",
                     (str(prompt_id),))
        main.execute("DELETE FROM prompt_sets WHERE id = ?", (str(prompt_id),))
    return {"moved": [str(prompt_id)], "runs": runs}


def move_folder_in(iso: Isolation, folder_id: str, *, main: Any = None) -> dict:
    """Move one of the user's Made folders into ``iso``'s store: the folder
    and every folder below it (empty ones too) by path, every result in them
    (:func:`move_in`), then the folders leave okuro.db. No input check here
    (a moved result is checked when a request uses it). A row that is not a
    Made result stays and goes to the folder's parent (never lost). Raises
    ``KeyError`` for a folder okuro.db does not hold."""
    from okuro.media import made_folders

    if main is None:
        from okuro.db import get_db

        main = get_db()
    if not main.fetchone("SELECT 1 FROM made_folders WHERE id = ?", (str(folder_id),)):
        raise KeyError(folder_id)
    items = made_folders.item_ids(folder_id, db=main)
    dest_db = store(iso)
    folders = made_folders.subtree(folder_id, db=main)
    for fid in folders:
        made_folders.ensure_path(made_folders.path_of(fid, db=main), db=dest_db)
    moved, files = [], 0
    for aid in items:
        try:
            out = move_in(iso, aid, main=main)
        except KeyError:        # not a Made result, or already moved as an extra
            continue
        moved += out["moved"]
        files += out["files"]
    made_folders.delete(folder_id, with_subfolders=True, db=main)
    return {"moved": moved, "files": files, "folders": len(folders)}


__all__ = ["COMFY_SUBFOLDER", "Isolation", "MADE_KINDS", "QUEUES", "REFUSED_CLOUD",
           "REFUSED_ENDPOINT", "REFUSED_UNCHECKED", "TABLES", "active", "checked_words",
           "current", "entered", "is_loopback", "words_passed",
           "move_folder_in", "move_in", "queue", "queue_types", "refuse_route",
           "reset_stores", "store", "IsolationDenied", "admit_make", "denied", "denied_scope",
           "refuse_if_denied", "refuse_inside", "scoped_db", "is_store", "unscoped", "UNSCOPED", "SCOPE_HEADER",
           "scope_name", "elsewhere", "move_prompt_in", "open_now", "outputs_into",
           "FROM_NORMAL", "READ_ONLY_NORMAL", "READ_ONLY_WORDS", "ReadOnlyNormal", "normal_store",
           "output_scope", "outputs_elsewhere", "InputFile", "READS_INPUT",
           "READS_UPLOAD", "asset_input", "check_inputs", "check_upload", "request_inputs"]
