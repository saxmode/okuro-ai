# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Runtimes as DATA (Onboarding v2 P2, owner decision D4b = A). A model
#          service the onboarding agent packaged becomes a runtime row in
#          okuro.db (migration 207) next to the owner's config
#          (conventions.gpu.runtimes). ONE writer for `runtimes` and
#          `runtime_events`. The runtime manager honours a row only with the
#          owner's own answer to a register-runtime question for exactly that
#          spec (authority.check_gate_decision, purpose register_runtime);
#          every other row is ignored and the refusal said.
# index:
#   constants · RuntimeDataError
#   data rules: parse_data_spec (door.host 127.0.0.1, 0.0.0.0 refused, loopback
#               upstream / free / busy, manage full|adopt) · spec_sha256
#   store: propose · register (decision_ref gate:<task>/<gate>) · get · list_rows ·
#          proposed_sha256 (what a decision record pins) · events
#   the one verifier: verified_spec (the owner's answer, for exactly this spec) ·
#                     verified (by name) — every USE of a data row goes through it
#   the manager's read: honoured (specs + refusals) · digest_of · raw_spec · door_url (config or data)
# AGENT_HEADER_END -->
"""Runtimes as data.

**Flow.** The onboarding agent writes a model service (its own folder, its
own unit or container), then:

1. ``propose(spec)`` — a row ``proposed`` with its ``spec_sha256``. Nothing
   runs from it: the manager ignores it and says why.
2. The plan asks the owner a phase question with ``invariant:
   register-runtime`` and ``subject_runtime: <name>``. His answer's decision
   record pins ``runtime: {name, spec_sha256}`` of the proposed row
   (``authority.decision_record``).
3. ``register(name, "gate:<task>/<gate>")`` — verified by
   ``authority.check_gate_decision(purpose="register_runtime")``: the
   OWNER's own answer, for exactly this name and spec. The row becomes
   ``registered`` and keeps the record.
4. The runtime manager (okuro-gpu) re-reads the rows on every housekeeping
   pass (``honoured``) and opens the new runtime's door without a restart.
   A registered row is re-verified each time against the task's own record.

**Data rules** (owner boundary "never expose ports"): the door listens on
127.0.0.1 only (``door.host`` forced; ``0.0.0.0`` or any other host
refused); the upstream and any free / busy URL are loopback; ``manage`` is
``full`` or ``adopt`` (``govern`` is the legacy config entry only). A spec
whose name is a config runtime's is refused — the owner's config wins.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

log = logging.getLogger("okuro.inference.runtime_data")

PROPOSED, REGISTERED = "proposed", "registered"
#: The one host a data runtime's door listens on.
LOOPBACK_HOST = "127.0.0.1"
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
#: Where the runtime manager reads data runtimes from (gpu.runtimes = config).
DATA_SOURCE = "data"


class RuntimeDataError(ValueError):
    """A spec or a registration the data rules refuse."""


def _db(db=None):
    if db is not None:
        return db
    from okuro.db import get_db

    return get_db()


# ---- the data rules ---------------------------------------------------------------

def _loopback_url(url: str, what: str, name: str) -> None:
    host = urlparse(str(url or "")).hostname or ""
    if host not in _LOOPBACK:
        raise RuntimeDataError(f"{name}: {what} {url!r} is not on this machine's loopback "
                               f"({', '.join(_LOOPBACK)}) — a data runtime never reaches out")


def normalize_spec(raw: dict) -> dict:
    """``raw`` under the data rules, as the canonical dict the row stores and
    the owner's answer binds to. Raises :class:`RuntimeDataError`."""
    from okuro.inference.runtimes import GOVERN, SPEC_KEYS, parse_spec

    if not isinstance(raw, dict):
        raise RuntimeDataError("a runtime spec is a mapping")
    spec = json.loads(json.dumps(raw, sort_keys=True, default=str))
    name = str(spec.get("name") or "").strip()
    if not name:
        raise RuntimeDataError("a runtime needs a name")
    unknown = sorted(set(spec) - set(SPEC_KEYS))
    if unknown:
        raise RuntimeDataError(f"{name}: unknown key(s) {unknown}; allowed: {sorted(SPEC_KEYS)}")
    if str(spec.get("manage") or "full").strip().lower() == GOVERN:
        raise RuntimeDataError(f"{name}: manage govern is the legacy config entry only — "
                               "a data runtime is full or adopt")
    if spec.get("owner_lease"):
        raise RuntimeDataError(f"{name}: owner_lease belongs to the owner's config")
    door = spec.get("door")
    if not isinstance(door, dict) or not door.get("port"):
        raise RuntimeDataError(f"{name}: a data runtime needs a door {{port}} — a Recipe "
                               "reaches it only through its door")
    host = str(door.get("host") or LOOPBACK_HOST).strip()
    if host != LOOPBACK_HOST:
        raise RuntimeDataError(f"{name}: door.host {host!r} is refused — a data runtime's "
                               f"door listens on {LOOPBACK_HOST} only (never exposed)")
    spec["door"] = {**door, "host": LOOPBACK_HOST}
    _loopback_url(spec.get("upstream") or "", "upstream", name)
    for key in ("free", "busy"):
        v = spec.get(key)
        if isinstance(v, dict) and v.get("url"):
            _loopback_url(v["url"], f"{key}.url", name)
    try:
        parse_spec(spec, source=DATA_SOURCE)
    except (ValueError, TypeError) as exc:
        raise RuntimeDataError(str(exc)) from exc
    return spec


def parse_data_spec(raw: dict):
    """A data row's spec -> :class:`~okuro.inference.runtimes.RuntimeSpec`
    (source ``data``), after the data rules."""
    from okuro.inference.runtimes import parse_spec

    return parse_spec(normalize_spec(raw), source=DATA_SOURCE)


def spec_sha256(spec: dict) -> str:
    """sha256 of a spec's canonical JSON — what the owner's answer binds to."""
    blob = json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---- the store --------------------------------------------------------------------

def _row(r) -> Optional[dict]:
    if r is None:
        return None
    out = dict(r)
    for k in ("spec", "decision"):
        try:
            out[k] = json.loads(out[k]) if out.get(k) else ({} if k == "spec" else None)
        except ValueError:
            out[k] = {} if k == "spec" else None
    return out


def get(name: str, *, db=None) -> Optional[dict]:
    return _row(_db(db).fetchone("SELECT * FROM runtimes WHERE name = ?", (str(name),)))


def list_rows(*, db=None) -> list[dict]:
    return [_row(r) for r in _db(db).fetchall("SELECT * FROM runtimes ORDER BY name")]


def events(name: str, *, db=None) -> list[dict]:
    rows = _db(db).fetchall("SELECT * FROM runtime_events WHERE name = ? ORDER BY id",
                            (str(name),))
    return [{**dict(r), "detail": json.loads(r["detail"] or "{}")} for r in rows]


def _event(d, name: str, kind: str, *, sha: str = "", ref: str = "", actor: str = "",
           detail: Optional[dict] = None) -> None:
    d.execute("INSERT INTO runtime_events (name, kind, spec_sha256, decision_ref, actor, detail) "
              "VALUES (?, ?, ?, ?, ?, ?)",
              (name, kind, sha or None, ref or None, actor or None,
               json.dumps(detail or {}, default=str)))


def _config_names(conv: Optional[dict] = None) -> set:
    from okuro.inference.runtimes import runtimes_config

    try:
        return {s.name for s in runtimes_config(conv)}
    except Exception:  # noqa: BLE001 — no config read: no collision known
        return set()


def propose(raw: dict, *, db=None, created_by: str = "", conv: Optional[dict] = None) -> dict:
    """Store a spec as ``proposed`` (or rewrite a proposal). Refused for a
    config runtime's name and for a REGISTERED name (a changed spec is a new
    runtime: what the owner allowed is never rewritten under him)."""
    spec = normalize_spec(raw)
    name = spec["name"]
    if name in _config_names(conv):
        raise RuntimeDataError(f"{name}: a runtime of that name is in the owner's config "
                               "(conventions.gpu.runtimes) — pick another name")
    d = _db(db)
    sha = spec_sha256(spec)
    with d.write():
        cur = d.fetchone("SELECT status FROM runtimes WHERE name = ?", (name,))
        if cur is not None and cur["status"] == REGISTERED:
            raise RuntimeDataError(f"{name} is registered — a changed spec is a new runtime "
                                   "(another name), asked again")
        if cur is None:
            d.execute("INSERT INTO runtimes (name, spec, spec_sha256, status, created_by) "
                      "VALUES (?, ?, ?, ?, ?)",
                      (name, json.dumps(spec, sort_keys=True), sha, PROPOSED, created_by or None))
        else:
            d.execute("UPDATE runtimes SET spec = ?, spec_sha256 = ?, created_by = ? "
                      "WHERE name = ?", (json.dumps(spec, sort_keys=True), sha,
                                         created_by or None, name))
        _event(d, name, "proposed", sha=sha, actor=created_by)
    return get(name, db=d)


def proposed_sha256(name: str, *, db=None) -> Optional[str]:
    """The spec sha256 a register-runtime answer about ``name`` pins (None:
    no such row — the answer then allows nothing)."""
    try:
        row = get(name, db=db)
    except Exception as exc:  # noqa: BLE001 — no store: nothing to pin
        log.debug("runtime %s: no row to pin (%s)", name, exc)
        return None
    return str(row["spec_sha256"]) if row else None


def _tasks_dir() -> Path:
    from okuro.orchestrator.authority import _tasks_dir as tasks_dir

    return tasks_dir()


def try_decision(name: str, sha: str, ref: str, *, tasks_dir: Optional[Path] = None,
                 caller_task_id: str = "", db=None) -> Optional[dict]:
    """The Try's decision for a model service its own run needs (owner D1
    (a)(b): the Try covers everything the model needs; a new runtime goes
    live WITH the verdict). Two moments, one rule:

    * registering (``ref`` empty): a part of a Try-started v3 run
      (``authority.try_basis`` on ``caller_task_id``) — the record pins
      exactly ``(name, sha)`` and names the request;
    * every use (``ref`` = ``try:<request>``): that request's run is still
      going (its tests use the service), or it ended with the owner's verdict
      ``live``. Dropped, stopped or failed: no longer honoured — nothing is
      deleted, the service is simply not run.

    None when neither applies (the owner's gate rule then decides)."""
    from okuro.orchestrator.authority import try_basis

    if not ref:
        basis = try_basis(caller_task_id, tasks_dir)
        if basis is None:
            return None
        return {"kind": "try", **basis, "runtime": {"name": name, "spec_sha256": sha}}
    from okuro.ai_models.onboarding import try_holds

    rid = ref[len("try:"):]
    try:
        task_id, why_not = try_holds(rid, db=db)
    except Exception as exc:  # noqa: BLE001 — no request table: no Try to stand on
        log.debug("runtime %s: request %s unreadable (%s)", name, rid, exc)
        return None
    if not task_id or try_basis(str(task_id), tasks_dir, rid) is None:
        return None
    if why_not:
        raise RuntimeDataError(f"{name} came with a Try: {why_not}")
    return {"kind": "try", "basis": ref, "task_id": task_id, "request_id": rid,
            "runtime": {"name": name, "spec_sha256": sha}}


def try_request_of(name: str, *, db=None) -> str:
    """The onboarding request whose Try registered runtime ``name``
    (decision_ref ``try:<request>``), else "" — what the verdict card says
    goes live with the owner's ``live``. Reads no spec and decides nothing."""
    try:
        row = _db(db).fetchone("SELECT decision_ref FROM runtimes WHERE name = ?", (str(name),))
    except Exception as exc:  # noqa: BLE001 — no runtime store: no Try runtime
        log.debug("runtime %s: decision unreadable (%s)", name, exc)
        return ""
    ref = str((row["decision_ref"] if row else "") or "")
    return ref[len("try:"):] if ref.startswith("try:") else ""


def check_decision(name: str, sha: str, decision_ref: str, *,
                   tasks_dir: Optional[Path] = None, caller_task_id: str = "") -> dict:
    """The owner's register-runtime answer ``decision_ref`` names, verified
    for exactly ``(name, sha)`` (``authority.check_gate_decision``). Returns
    the decision record; raises :class:`RuntimeDataError`."""
    from okuro.orchestrator.authority import AuthorityRefused, check_gate_decision
    from okuro.orchestrator.state import load_task

    ref = str(decision_ref or "").strip()
    if not ref or ref.startswith("try:"):
        record = try_decision(name, sha, ref, tasks_dir=tasks_dir,
                              caller_task_id=caller_task_id)
        if record is not None:
            return record
    if not ref.startswith("gate:") or "/" not in ref:
        raise RuntimeDataError("outside a Try-started onboarding run only the owner "
                               "registers a runtime: decision_ref is gate:<task_id>/<gate_id> — "
                               "his answer to a register-runtime question about this runtime")
    task_id, gate_id = ref[len("gate:"):].split("/", 1)
    tdir = Path(tasks_dir) if tasks_dir is not None else _tasks_dir()
    if not task_id or not (tdir / task_id).exists():
        raise RuntimeDataError(f"no orchestrator task {task_id!r}")
    task = load_task(task_id, tdir)
    from okuro.orchestrator.gate_identity import gate_of

    gate = gate_of(task, gate_id)
    if gate is None:
        raise RuntimeDataError(f"task {task_id} has no gate {gate_id!r}")
    try:
        return check_gate_decision(task, gate, purpose="register_runtime", runtime=(name, sha),
                                   caller_task_id=caller_task_id)
    except AuthorityRefused as exc:
        raise RuntimeDataError(str(exc)) from exc


def register(name: str, decision_ref: str, *, db=None, tasks_dir: Optional[Path] = None,
             caller_task_id: str = "", actor: str = "") -> dict:
    """``proposed`` -> ``registered`` on the owner's own answer for exactly
    this spec. Raises :class:`RuntimeDataError`."""
    d = _db(db)
    row = get(name, db=d)
    if row is None:
        raise RuntimeDataError(f"no proposed runtime {name!r} — propose its spec first")
    if row["status"] == REGISTERED:
        # already registered: only a row whose answer still verifies is
        # (a status flipped by hand is refused, never echoed back as allowed)
        verified_spec(row, tasks_dir=tasks_dir)
        return row
    spec = normalize_spec(row["spec"])
    sha = spec_sha256(spec)
    if sha != row["spec_sha256"]:
        raise RuntimeDataError(f"{name}: the stored spec does not hash to its spec_sha256 — "
                               "propose it again")
    record = check_decision(name, sha, decision_ref, tasks_dir=tasks_dir,
                            caller_task_id=caller_task_id)
    if record.get("kind") == "try":
        decision_ref = decision_ref or record["basis"]
    with d.write():
        n = d.execute("UPDATE runtimes SET status = ?, decision_ref = ?, decision = ?, "
                      "registered_at = datetime('now') WHERE name = ? AND spec_sha256 = ? "
                      "AND status = ?", (REGISTERED, decision_ref, json.dumps(record, default=str),
                                         name, sha, PROPOSED))
        if getattr(n, "rowcount", 1) == 0:
            raise RuntimeDataError(f"{name} changed while it was being registered — ask again")
        _event(d, name, "registered", sha=sha, ref=decision_ref, actor=actor,
               detail={"actor": record.get("actor"), "surface": record.get("surface"),
                       "gate": record.get("gate")})
    return get(name, db=d)


# ---- the one verifier: a data row becomes a usable runtime only here ---------------

def verified_spec(row: dict, *, tasks_dir: Optional[Path] = None) -> dict:
    """THE check every reader that USES a data runtime goes through (its
    door, its spec, its digest — the manager's hot-add, ``door_url``,
    ``digest_of``, the Make engine list): the row is registered, its spec
    hashes to the stored ``spec_sha256``, its stored decision pins that sha,
    and the OWNER's own register-runtime answer it names still verifies for
    exactly ``(name, sha)`` (:func:`check_decision` ->
    ``authority.check_gate_decision``). A status flipped to ``registered``
    by hand — okuro.db is writable by task agents — passes none of that.
    Returns the canonical spec; raises :class:`RuntimeDataError`."""
    name = str(row.get("name") or "")
    if row.get("status") != REGISTERED:
        raise RuntimeDataError("no owner decision — proposed, not registered")
    try:
        spec = normalize_spec(row.get("spec") or {})
    except ValueError as exc:
        raise RuntimeDataError(str(exc)) from exc
    sha = spec_sha256(spec)
    if sha != row.get("spec_sha256"):
        raise RuntimeDataError("its spec changed after the owner's answer")
    rec = row.get("decision") or {}
    if (rec.get("runtime") or {}).get("spec_sha256") != sha:
        raise RuntimeDataError("the stored decision is not about this spec")
    check_decision(name, sha, str(row.get("decision_ref") or ""), tasks_dir=tasks_dir)
    return spec


def verified(name: str, *, db=None, tasks_dir: Optional[Path] = None) -> Optional[dict]:
    """The canonical spec of the data runtime ``name`` when
    :func:`verified_spec` accepts its row, else None (no row, or refused —
    the refusal is logged)."""
    try:
        row = get(name, db=db)
    except Exception as exc:  # noqa: BLE001 — no store: no data runtime
        log.debug("runtime %s: no row (%s)", name, exc)
        return None
    if row is None:
        return None
    try:
        return verified_spec(row, tasks_dir=tasks_dir)
    except RuntimeDataError as exc:
        log.info("runtime row %s not honoured: %s", name, exc)
        return None


# ---- the manager's read -----------------------------------------------------------

def honoured(*, db=None, tasks_dir: Optional[Path] = None,
             exclude: Optional[set] = None) -> tuple[list, list[tuple[str, str]]]:
    """``(specs, refusals)``: a RuntimeSpec for every row
    :func:`verified_spec` accepts, and ``(name, why)`` for every other row.
    ``exclude`` = names the config already has (refused: the config wins)."""
    specs, refused = [], []
    try:
        rows = list_rows(db=db)
    except Exception as exc:  # noqa: BLE001 — no table (an old store): no data runtimes
        log.debug("runtime rows unreadable: %s", exc)
        return [], []
    for row in rows:
        name = str(row.get("name") or "")
        if exclude and name in exclude:
            refused.append((name, "a config runtime has this name — the config wins"))
            continue
        try:
            specs.append(parse_data_spec(verified_spec(row, tasks_dir=tasks_dir)))
        except (RuntimeDataError, ValueError) as exc:
            refused.append((name, str(exc)))
    return specs, refused


def digest_of(name: str, *, db=None, conv: Optional[dict] = None) -> Optional[str]:
    """The spec digest of the runtime ``name`` as it runs: a data row's
    ``spec_sha256`` when :func:`verified_spec` accepts it, else the config
    entry's (sha256 of its canonical JSON), else None (no such runtime here)."""
    spec = verified(name, db=db)
    if spec is not None:
        return spec_sha256(spec)
    from okuro.inference.gpu_governor import _conv

    for raw in _conv("gpu.runtimes", [], conv) or []:
        if isinstance(raw, dict) and str(raw.get("name") or "").strip() == name:
            return spec_sha256(raw)
    return None


def raw_spec(name: str, *, db=None, conv: Optional[dict] = None) -> Optional[dict]:
    """The raw spec of the runtime ``name`` as it runs: a data row
    :func:`verified_spec` accepts, else its config entry, else None."""
    raw = verified(name, db=db)
    if raw is None:
        from okuro.inference.gpu_governor import _conv

        raw = next((r for r in (_conv("gpu.runtimes", [], conv) or [])
                    if isinstance(r, dict) and str(r.get("name") or "").strip() == name), None)
    return raw


def door_url(name: str, *, db=None, conv: Optional[dict] = None) -> Optional[str]:
    """``http://127.0.0.1:<door port>`` of the runtime ``name`` (a data row
    :func:`verified_spec` accepts, or a config entry with a door), else None."""
    raw = raw_spec(name, db=db, conv=conv)
    door = (raw or {}).get("door") or {}
    if not door.get("port"):
        return None
    host = str(door.get("host") or LOOPBACK_HOST)
    if host in ("0.0.0.0", "::"):
        host = LOOPBACK_HOST
    return f"http://{host}:{int(door['port'])}"


__all__ = ["DATA_SOURCE", "LOOPBACK_HOST", "PROPOSED", "REGISTERED", "RuntimeDataError",
           "check_decision", "digest_of", "door_url", "events", "get", "honoured", "list_rows",
           "normalize_spec", "parse_data_spec", "propose", "proposed_sha256", "raw_spec", "register",
           "spec_sha256", "verified", "verified_spec"]
