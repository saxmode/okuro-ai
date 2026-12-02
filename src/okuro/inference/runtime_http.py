# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The `runtime-http` Recipe runner (Onboarding v2 P2, D4b = A): a
#          model served by a RUNTIME (a model service the onboarding agent
#          packaged, or a llama.cpp / vLLM style server — config only) is run
#          by one HTTP request through the runtime's DOOR (lease, start,
#          health, idle policy: the runtime manager's). What to send and what
#          to keep is DATA in the Recipe, per mode: a `request` template and a
#          `response` mapping. No model, family or server is named here.
# index:
#   template grammar: PLACEHOLDER / names / check_request / check_response /
#                     placeholders_of / ports_of
#   artefact: artefact_sha256 (request + response + runtime spec digest)
#   fill: values_of / fill
#   response: pick (dotted path) / results_of
#   record: redact / executed
#   run: call (the HTTP exchange, a test seam) / run (the Make runner)
# AGENT_HEADER_END -->
"""runtime-http — a Recipe that calls a runtime over HTTP.

**Recipe shape** (``runner: runtime-http``)::

    runtime: <runtime name>          # a gpu.runtimes entry or a registered data row
    requests:
      <mode>:
        request:  {method: POST, path: /v1/chat/completions,
                   headers: {...}, body: <JSON with placeholders>}
        response: {from: json, path: choices.0.message.content, as: text}

**Placeholders** — a string that IS ``{{name}}`` becomes the typed value (a
number stays a number); inside a longer string it is written as text. A
whole-string placeholder with no value (an optional port not given, a
setting not set) drops its key. Names:

==========================  ===============================================
``words`` / ``negative``    the request's words / the Recipe's negative words
``seed`` / ``quality``      the run's seed / quick | best
``setting.<name>``          the Recipe's ``settings[quality][name]`` (levers
                            land here), else the request's own setting
``<port>.b64`` · ``.data_uri`` · ``.mime``   a port's file (image, end_image,
                            audio, video): base64, a data URI, its MIME type
==========================  ===============================================

**Response** — ``from: json`` + ``path`` (dots, list indexes as numbers) or
``from: body`` (the raw body); ``as: text`` (a text Module) or ``base64`` /
``bytes`` + ``ext`` (a file of the Module's output kind). A list at the path
is one result per item.

**Proof** — a mode's artefact is its request template + response mapping +
the spec digest of the runtime it runs on (:func:`artefact_sha256`); a run
records it, the store proves the mode by it (recipes.coverage), exactly as a
comfy-graph mode is proven by its graph's sha256.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from typing import Any, Callable, Optional

log = logging.getLogger("okuro.inference.runtime_http")

RUNNER = "runtime-http"
METHODS = ("GET", "POST", "PUT", "PATCH")
#: The ports a request may read (media/module_runner.PORT_SLOTS) and how.
PORTS = ("image", "end_image", "audio", "video")
PORT_FORMS = ("b64", "data_uri", "mime")
_NAME = re.compile(r"^(words|negative|seed|quality|setting\.[A-Za-z0-9_.-]+|"
                   r"(?:image|end_image|audio|video)\.(?:b64|data_uri|mime))$")
PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
FROM = ("json", "body")
AS_TEXT, AS_BASE64, AS_BYTES = "text", "base64", "bytes"
#: A base64 / data URI string longer than this is recorded by its size only.
_REDACT_OVER = 256
#: Default wall time of one request (a Recipe may set settings[q].timeout_s).
DEFAULT_TIMEOUT_S = 600.0


class RequestError(ValueError):
    """A request template or response mapping the contract refuses."""


# ---- the template grammar ------------------------------------------------------------

def placeholders_of(obj: Any) -> list[str]:
    """Every placeholder name in a template (strings anywhere in it)."""
    out: list[str] = []
    if isinstance(obj, str):
        out += [m.group(1).strip() for m in PLACEHOLDER.finditer(obj)]
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out += placeholders_of(k) + placeholders_of(v)
    elif isinstance(obj, list):
        for v in obj:
            out += placeholders_of(v)
    return out


def ports_of(request: dict) -> set[str]:
    """The ports a request reads (``image`` from ``{{image.b64}}`` …)."""
    return {n.split(".", 1)[0] for n in placeholders_of(request) if n.split(".", 1)[0] in PORTS}


def check_request(request: Any, where: str = "request") -> dict:
    """A request template, checked: ``{method, path, headers?, body?}``."""
    if not isinstance(request, dict):
        raise RequestError(f"{where} is {{method, path, headers?, body?}}")
    unknown = sorted(set(request) - {"method", "path", "headers", "body"})
    if unknown:
        raise RequestError(f"{where}: unknown key(s) {unknown}")
    method = str(request.get("method") or "POST").upper()
    if method not in METHODS:
        raise RequestError(f"{where}.method is one of {', '.join(METHODS)}")
    path = str(request.get("path") or "")
    if not path.startswith("/") or "://" in path:
        raise RequestError(f"{where}.path is a path on the runtime (starts with /), "
                           f"not {path!r}")
    headers = request.get("headers") or {}
    if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                for k, v in headers.items()):
        raise RequestError(f"{where}.headers is {{name: text}}")
    bad = [n for n in placeholders_of(request) if not _NAME.match(n)]
    if bad:
        raise RequestError(f"{where}: unknown placeholder(s) {sorted(set(bad))} — known: words, "
                           "negative, seed, quality, setting.<name>, "
                           "<image|end_image|audio|video>.<b64|data_uri|mime>")
    out = {"method": method, "path": path}
    if headers:
        out["headers"] = dict(headers)
    if "body" in request:
        out["body"] = request["body"]
    return out


def check_response(response: Any, kind: str, where: str = "response") -> dict:
    """A response mapping, checked against the Module's output ``kind``."""
    from okuro.media.module_runner import OUTPUT_EXTS

    if not isinstance(response, dict):
        raise RequestError(f"{where} is {{from: json|body, path?, as, ext?}}")
    unknown = sorted(set(response) - {"from", "path", "as", "ext", "roles"})
    if unknown:
        raise RequestError(f"{where}: unknown key(s) {unknown}")
    src = str(response.get("from") or "json")
    if src not in FROM:
        raise RequestError(f"{where}.from is json or body")
    out: dict = {"from": src}
    if src == "json":
        path = str(response.get("path") or "").strip()
        if not path:
            raise RequestError(f"{where}: from json names the path of the result "
                               "(e.g. choices.0.message.content)")
        out["path"] = path
    as_ = str(response.get("as") or (AS_TEXT if kind == "text" else
                                     AS_BASE64 if src == "json" else AS_BYTES))
    allowed = (AS_TEXT, AS_BASE64) if src == "json" else (AS_TEXT, AS_BYTES)
    if as_ not in allowed:
        raise RequestError(f"{where}.as is {' or '.join(allowed)} for from {src}")
    if (as_ == AS_TEXT) != (kind == "text"):
        raise RequestError(f"{where}: a {kind} Module keeps "
                           + ("text (as: text)" if kind == "text" else
                              f"a file (as: {AS_BASE64 if src == 'json' else AS_BYTES} + ext)"))
    out["as"] = as_
    if as_ != AS_TEXT:
        ext = str(response.get("ext") or "").lower()
        exts = OUTPUT_EXTS.get(kind, ())
        if ext not in exts:
            raise RequestError(f"{where}.ext is the result file's extension, one of "
                               f"{', '.join(exts) or '(none: ' + kind + ' is not a file kind)'}")
        out["ext"] = ext
    if response.get("roles") is not None:
        out["roles"] = check_roles(response["roles"], kind, where)
    return out


def check_roles(roles: Any, kind: str, where: str = "response") -> list:
    """``roles`` of a picture answer (owner 2026-11-17: Ldm3D answers a picture AND its
    depth map): what each file of ONE result is, in the order the answer lists them — the
    Module's own output kind for the result itself, a derived picture kind (depth, normal,
    mask) for a file kept as that result's EXTRA, never as a result of its own. Exactly one
    role is the output kind; an answer with more files repeats the pattern (result, its
    extras, the next result, ...)."""
    from okuro.ai_models.modes import PICTURE_OUTPUTS

    if kind != "image" and kind not in PICTURE_OUTPUTS:
        raise RequestError(f"{where}.roles: only a picture answer has roles ({kind} has none)")
    if not isinstance(roles, list) or not roles or not all(isinstance(r, str) for r in roles):
        raise RequestError(f"{where}.roles is a list like [\"{kind}\", \"depth\"]")
    roles = [r.strip().lower() for r in roles]
    bad = sorted({r for r in roles if r != kind and r not in PICTURE_OUTPUTS})
    if bad:
        raise RequestError(f"{where}.roles: {bad} — each is {kind} or one of "
                           f"{', '.join(PICTURE_OUTPUTS)}")
    if roles.count(kind) != 1 or roles[0] != kind:
        raise RequestError(f"{where}.roles: the first file is the {kind} itself, once")
    return roles


def split_roles(results: list, roles: Optional[list]) -> list:
    """``[(result, [(role, extra), ...]), ...]`` — one answer's files by their ``roles``
    (:func:`check_roles`); no roles: every file is a result of its own."""
    if not roles:
        return [(r, []) for r in results]
    out: list = []
    for i, data in enumerate(results):
        role = roles[i % len(roles)]
        if i % len(roles) == 0:
            out.append((data, []))
        elif out:
            out[-1][1].append((role, data))
    return out


def harvest_rows(recipe: dict) -> list:
    """ParamSpec rows of a runtime-http Recipe (levers runner contract,
    source ``request_template``): one ``setting:<name>`` row per
    ``{{setting.<name>}}`` its requests read, typed and defaulted from the
    version's own settings (quick, else best)."""
    from okuro.ai_models.levers.params import ParamSpec

    settings = recipe.get("settings") or {}
    names: list[str] = []
    for entry in (recipe.get("requests") or {}).values():
        for n in placeholders_of((entry or {}).get("request") or {}):
            if n.startswith("setting.") and n[len("setting."):] not in names:
                names.append(n[len("setting."):])
    rows = []
    for name in names:
        default = next((settings[q][name] for q in ("quick", "best")
                        if isinstance(settings.get(q), dict) and name in settings[q]), None)
        type_ = ("bool" if isinstance(default, bool) else "int" if isinstance(default, int)
                 else "float" if isinstance(default, float) else "text")
        rows.append(ParamSpec(name=name, type=type_, path=f"setting:{name}",
                              source="request_template", default=default,
                              description=f"{{{{setting.{name}}}}} of the request"))
    return rows


# ---- the artefact a run proves ----------------------------------------------------

def artefact_sha256(entry: Optional[dict], runtime_digest: Optional[str]) -> Optional[str]:
    """sha256 of one mode's artefact: its request template + response mapping
    + the spec digest of the runtime it runs on. None without an entry."""
    if not entry:
        return None
    blob = json.dumps({"request": entry.get("request"), "response": entry.get("response"),
                       "runtime": runtime_digest}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---- fill ------------------------------------------------------------------------------

_MISSING = object()


def values_of(*, words: str, seed: int, quality: str, negative: str = "",
              settings: Optional[dict] = None, ports: Optional[dict] = None) -> dict:
    """The value of every placeholder name one run can fill. ``ports`` =
    ``{port: (bytes, mime)}``."""
    vals: dict = {"words": words, "seed": int(seed), "quality": quality, "negative": negative}
    for k, v in (settings or {}).items():
        if v is not None:
            vals[f"setting.{k}"] = v
    for port, (data, mime) in (ports or {}).items():
        b64 = base64.b64encode(data).decode("ascii")
        vals[f"{port}.b64"] = b64
        vals[f"{port}.mime"] = mime
        vals[f"{port}.data_uri"] = f"data:{mime};base64,{b64}"
    return vals


def fill(obj: Any, values: dict) -> Any:
    """The template with every placeholder filled (see module doc)."""
    if isinstance(obj, str):
        whole = PLACEHOLDER.fullmatch(obj.strip()) if obj.strip().startswith("{{") else None
        if whole:
            return values.get(whole.group(1).strip(), _MISSING)
        return PLACEHOLDER.sub(lambda m: str(values.get(m.group(1).strip(), "")), obj)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            fv = fill(v, values)
            if fv is not _MISSING:
                out[fill(k, values) if isinstance(k, str) else k] = fv
        return out
    if isinstance(obj, list):
        return [x for x in (fill(v, values) for v in obj) if x is not _MISSING]
    return obj


# ---- the response ------------------------------------------------------------------------

def pick(doc: Any, path: str) -> Any:
    """The value at a dotted path (``choices.0.message.content``)."""
    cur = doc
    for part in str(path).split("."):
        if isinstance(cur, list) and part.lstrip("-").isdigit():
            i = int(part)
            if not -len(cur) <= i < len(cur):
                raise RuntimeError(f"the runtime's answer has no item {i} at {path!r}")
            cur = cur[i]
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise RuntimeError(f"the runtime's answer has no {path!r} (stopped at {part!r})")
    return cur


def results_of(mapping: dict, *, body: bytes, content_type: str) -> list:
    """The results one answer carries: text strings (``as: text``) or file
    bytes. Raises RuntimeError when the answer does not have them."""
    if mapping["from"] == "body":
        return [body.decode("utf-8", "replace")] if mapping["as"] == AS_TEXT else [body]
    try:
        doc = json.loads(body.decode("utf-8"))
    except ValueError as exc:
        raise RuntimeError(f"the runtime answered {content_type or 'something'} that is not "
                           f"JSON: {body[:120]!r}") from exc
    got = pick(doc, mapping["path"])
    items = got if isinstance(got, list) else [got]
    out: list = []
    for it in items:
        if mapping["as"] == AS_TEXT:
            if not isinstance(it, str):
                raise RuntimeError(f"{mapping['path']} is not text in the runtime's answer")
            out.append(it)
        else:
            s = str(it or "")
            if s.startswith("data:") and "," in s:
                s = s.split(",", 1)[1]
            try:
                out.append(base64.b64decode(s, validate=True))
            except ValueError as exc:
                raise RuntimeError(f"{mapping['path']} is not base64 in the runtime's "
                                   "answer") from exc
    return out


# ---- the record ---------------------------------------------------------------------------

def redact(obj: Any) -> Any:
    """A filled request as the record keeps it: long base64 / data URIs by
    their size only (a picture is not copied into every record)."""
    if isinstance(obj, str) and len(obj) > _REDACT_OVER and (
            obj.startswith("data:") or re.fullmatch(r"[A-Za-z0-9+/=\s]+", obj)):
        return f"<{len(obj)} chars of base64>"
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


# ---- the run -------------------------------------------------------------------------------

class RuntimeCancelled(RuntimeError):
    """The Make job was cancelled while its request waited (slotline step 2b)."""


def _call(method: str, url: str, *, headers: dict, body: Any, timeout: float,
          should_cancel: Optional[Callable[[], bool]] = None) -> tuple[int, str, bytes]:
    """One HTTP exchange through the door: ``(status, content type, body)``.

    Cancel (slotline step 2b, R12): a runtime-http service has NO interrupt.
    A cancel (``should_cancel``) stops waiting at once (:class:`RuntimeCancelled`)
    and shuts the connection down (inference/http_exchange — the ONE
    cancellable exchange, shared with ComfyUI's /prompt). So the door drops
    the request when it was not relayed yet (Door: its client is gone); one
    already relayed runs to its end on the service, and its answer is
    discarded."""
    from okuro.inference.http_exchange import Cancelled, exchange

    data, hdrs = None, dict(headers or {})
    if body is not None and method != "GET":
        data = json.dumps(body).encode()
        if not any(k.lower() == "content-type" for k in hdrs):
            hdrs["Content-Type"] = "application/json"
    try:
        return exchange(method, url, headers=hdrs, data=data, timeout=float(timeout),
                        should_cancel=should_cancel)
    except Cancelled as exc:
        log.info("runtime-http: %s %s cancelled while it waited — a request the service "
                 "already runs ends there, its answer is discarded", method, url)
        raise RuntimeCancelled(str(exc)) from exc


#: Test seam: the HTTP exchange.
CALL: Callable[..., tuple[int, str, bytes]] = _call


def _mime(path) -> str:
    from okuro.media.module_runner import OUTPUT_MIME

    ext = str(path.suffix).lower()
    return OUTPUT_MIME.get(ext) or {".png": "image/png"}.get(ext, "application/octet-stream")


def port_files(module_row: dict, settings: dict, reads: set) -> dict:
    """``{port: (bytes, mime)}`` of the request's Made items for the ports
    the request reads. A required port without its file raises ValueError."""
    from okuro.media.module_runner import PORT_SLOTS, _asset_file

    out: dict = {}
    for port, spec in (module_row.get("ports") or {}).items():
        if port not in PORT_SLOTS:
            continue
        key, _slots = PORT_SLOTS[port]
        asset_id = (settings or {}).get(key)
        if not asset_id:
            if (spec or {}).get("required"):
                raise ValueError(f"{module_row.get('label') or module_row['id']} needs its "
                                 f"{port}")
            continue
        if port not in reads:
            continue
        path = _asset_file(str(asset_id), (spec or {}).get("media") or port)
        out[port] = (path.read_bytes(), _mime(path))
    return out


def run(job, progress, *, rec: dict, module_row: dict, levers: Optional[dict] = None,
        db=None, words: Optional[str] = None, seed: Optional[int] = None,
        count: Optional[int] = None) -> list[str]:
    """Run ONE request of a Make job of a runtime-http Recipe view (``rec`` =
    recipes.for_mode of the run's mode, levers already laid over it). ``words``
    = what the model gets (the Recipe's prompt step, module_runner.prompt_of);
    None = the job's words. ``seed`` = this request's seed (a count make sends
    one request per result, a new seed each — module_runner); None = the job's.
    ``count`` = how many results this request asks (``setting.count`` in the
    template, when it has one). Returns the asset ids of the RESULTS; a file the
    response's ``roles`` names a derived picture (Ldm3D's depth map) is kept as
    its result's extra (meta.extras), never as a result of its own."""
    from okuro.assets import store
    from okuro.inference.runtime_data import digest_of, door_url
    from okuro.media.module_runner import OUTPUT_MIME, RunRefused, _STORE

    kind = (module_row.get("output") or {}).get("type")
    if kind != "text" and kind not in _STORE:
        raise RunRefused(f"{module_row['label']} makes {kind!r}, which no generic runner makes")
    runtime = str(rec.get("runtime") or "")
    url = door_url(runtime, db=db)
    if not url:
        raise RunRefused(f"{rec['id']} runs on runtime {runtime!r}, which is not registered "
                         "here with a door")
    digest = digest_of(runtime, db=db)
    entry = {"request": rec.get("request"), "response": rec.get("response")}
    sha = artefact_sha256(entry, digest)
    if rec.get("mode_artefact_sha256") and sha != rec["mode_artefact_sha256"]:
        raise RunRefused(f"{rec['id']}: runtime {runtime} changed since this view was read")
    if job.seed is None:
        import os

        job.seed = int.from_bytes(os.urandom(4), "big")
    q = "best" if job.quality == "best" else "quick"
    settings = {**{k: v for k, v in (job.settings or {}).items()
                   if not isinstance(v, (dict, list))},
                **((rec.get("settings") or {}).get(q) or {})}
    if count is not None:
        settings["count"] = int(count)
    timeout = float(settings.pop("timeout_s", None) or DEFAULT_TIMEOUT_S)
    request = rec["request"]
    ports = port_files(module_row, dict(job.settings or {}), ports_of(request))
    negative = (((rec.get("prompt") or {}).get("negative") or {}).get("text")) or ""
    values = values_of(words=job.words if words is None else words,
                       seed=int(job.seed if seed is None else seed),
                       quality=q, negative=negative,
                       settings=settings, ports=ports)
    filled = fill(request, values)
    headers = {"X-Okuro-Job": f"{rec['id']}@v{rec['version']}:{rec.get('served_mode') or ''}",
               **(filled.get("headers") or {})}
    if job.settings and job.settings.get("image"):
        job.from_asset = job.from_asset or job.settings["image"]
    progress("Starting", None)
    progress("Generating…", None)
    # the door may hold the request for a start and a grow before the work
    # begins (runtimes.door_hold_s): the read timeout covers both
    from okuro.inference.runtime_data import raw_spec
    from okuro.inference.runtimes import door_hold_s

    hold = door_hold_s(raw_spec(runtime, db=db))
    status, ctype, body = CALL(filled["method"], url + filled["path"], headers=headers,
                               body=filled.get("body"), timeout=timeout + hold,
                               should_cancel=getattr(job, "cancelled", job._cancel.is_set))
    mapping = rec["response"]
    executed = {"runtime": runtime, "runtime_spec_sha256": digest,
                "request": {"method": filled["method"], "path": filled["path"],
                            "headers": headers, "body": redact(filled.get("body"))},
                "response": {"status": status, "content_type": ctype, "bytes": len(body),
                             **{k: mapping[k] for k in ("from", "path", "as") if k in mapping}}}
    if status >= 400:
        from okuro.inference import wait_reason as W

        door = W.door_body(body) if status == 503 else None
        if door is not None:
            # the door's own refusal: its ONE reason decides wait or fail
            # (a "not healthy" 503 failed here and waited on the ComfyUI path,
            # p0 Q2 (b) — now both read the same code)
            raise W.DoorRefused(f"runtime {runtime}: {door.get('error') or 'refused by its door'}",
                                wait_reason=W.door_reason(door), explain=door.get("explain"),
                                skipped=bool(door.get("skipped")), kind=door.get("kind"),
                                retry_after_s=door.get("retry_after_s"))
        raise RuntimeError(f"runtime {runtime} answered {status}: "
                           f"{body[:300].decode('utf-8', 'replace')}")
    results = results_of(mapping, body=body, content_type=ctype)
    if not results:
        raise RuntimeError(f"the {kind} did not come back from runtime {runtime}")
    executed["response"]["results"] = len(results)
    from okuro.inference import lever_values as LV

    job._run_meta = {**(job._run_meta or {}), "executed": executed,
                     "recipe_id": rec["id"], "recipe_version": rec["version"],
                     "module": job.ability, "mode": rec.get("served_mode"),
                     "recipe_artefact_sha256": sha, "recipe_graph_sha256": None,
                     "runtime_pin": rec.get("runtime_pin") or {},
                     "levers": levers or {},
                     "unapplied": LV.unapplied(rec, job.quality),
                     **({"pinned": True} if job.recipe_pin else {})}
    title = (job.words or module_row["label"])[:120]
    if kind == "text":
        text = "\n\n".join(r.strip() for r in results)
        executed["response"]["text_chars"] = len(text)
        row = store.register_asset(kind="text", source="studio", folder="writing",
                                   data=text.encode("utf-8"), mime="text/markdown",
                                   title=title, tags=["text", "make", job.ability])
        return [row["id"]]
    store_kind, folder = _STORE[kind]
    ext = mapping["ext"]
    source = {"from_asset": job.settings["image"]} if (job.settings or {}).get("image") else {}

    def keep(data: bytes, role: Optional[str] = None, extra_of: Optional[str] = None) -> str:
        return store.register_asset(
            kind=store_kind, source="studio", folder=folder, data=data,
            mime=OUTPUT_MIME.get(ext), title=title,
            meta={"module": job.ability, **source,
                  **({"picture_kind": role, "extra_of": extra_of} if role else {})},
            tags=[role or kind, "make", job.ability])["id"]

    ids = []
    for data, extras in split_roles(results, mapping.get("roles")):
        ids.append(keep(data))
        if extras:
            store.update_meta(ids[-1], {"extras": [
                {"id": keep(x, role, extra_of=ids[-1]), "kind": role} for role, x in extras]})
    return ids


__all__ = ["AS_BASE64", "AS_BYTES", "AS_TEXT", "CALL", "DEFAULT_TIMEOUT_S", "PLACEHOLDER",
           "PORTS", "RUNNER", "RequestError", "artefact_sha256", "check_request",
           "check_response", "fill", "harvest_rows", "pick", "placeholders_of", "port_files", "ports_of",
           "redact", "results_of", "run", "values_of"]
