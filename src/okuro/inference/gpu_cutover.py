# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Cutover from the legacy GPU arbiter to okuro's stand-in — and the
#          switch-back — as code: preflight, the exact steps, verification,
#          automatic switch-back when verification fails, protocol replay
#          (legacy vs stand-in), consumer list and post-cutover measurements.
#          Nothing here runs by itself; the CLI runs it with --yes.
# index:
#   class CutoverConfig          (ports, units, quiet hours from conventions)
#   def who_answers              (legacy / okuro / nobody on a port)
#   def compat_check             (replay the safe request set on both, compare)
#   def consumers                (distinct callers from a history endpoint)
#   def plan / preflight / apply / switch_back / measure
#   def unit_text                (the okuro-gpu user unit)
# AGENT_HEADER_END -->
"""Cutover and switch-back for the GPU arbiter.

Cutover (``okuro gpu cutover apply --yes``):

1. preflight — config present; the legacy daemon answers on its port and is
   not okuro; it holds no active lease; not inside the quiet hours (nightly
   jobs); snapshot (legacy history + VRAM) saved as the measurement baseline;
2. ``sudo systemctl stop <legacy unit>`` then ``disable`` (a reboot must not
   bring it back onto the port);
3. ``systemctl --user enable --now okuro-gpu.service`` (the stand-in serves
   the port, and comes back after a reboot);
4. verify: the port answers ``provider: okuro`` and ``/api/v1/gpus`` has the
   protocol shape within 30 s — otherwise switch back automatically.

Switch-back (``okuro gpu cutover switch-back --yes``): disable --now okuro-gpu, then
``sudo systemctl enable --now <legacy unit>``, verify the port answers
without ``provider: okuro``.

Every command goes through an injectable runner; ``plan`` prints the steps
and runs nothing.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from okuro.clock import local_now

GPU_UNIT = "okuro-gpu.service"
#: ``okuro gpu serve`` exits with this (EX_CONFIG) on an edition without GPU
#: management (air); the unit does not restart it.
EXIT_NO_GPU_MANAGEMENT = 78


@dataclass
class CutoverConfig:
    port: int = 0                       # the legacy port the stand-in takes over
    legacy_unit: str = ""               # system unit of the legacy daemon
    test_port: int = 0                  # stand-in side by side (before cutover)
    quiet_hours: tuple = ()             # ("03:30", "06:30") — no cutover inside
    api_port: int = 13339

    @classmethod
    def load(cls, conv: Optional[dict] = None) -> "CutoverConfig":
        from okuro.inference.gpu_governor import _conv
        from okuro.inference.gpu_service import api_port

        q = _conv("gpu.gaso_compat.quiet_hours", None, conv)
        return cls(port=int(_conv("gpu.gaso_compat.port", 0, conv) or 0),
                   legacy_unit=str(_conv("gpu.gaso_compat.legacy_unit", "", conv) or ""),
                   test_port=int(_conv("gpu.gaso_compat.test_port", 0, conv) or 0),
                   quiet_hours=tuple(str(x) for x in q) if isinstance(q, (list, tuple)) and len(q) == 2 else (),
                   api_port=api_port(conv))


# ---- http ------------------------------------------------------------------

def _req(method: str, url: str, body=None, *, raw: Optional[bytes] = None, timeout: float = 10.0):
    """(status, parsed JSON or text) — never raises for HTTP errors."""
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        status = exc.code
    except (urllib.error.URLError, OSError) as exc:
        return 0, f"unreachable: {exc}"
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def who_answers(port: int, *, http=_req) -> str:
    """``okuro`` / ``legacy`` / ``nobody`` on 127.0.0.1:<port>."""
    status, body = http("GET", f"http://127.0.0.1:{port}/health")
    if status != 200 or not isinstance(body, dict):
        return "nobody"
    return "okuro" if body.get("provider") == "okuro" else "legacy"


# ---- protocol replay ---------------------------------------------------------

def shape(v):
    """Structural signature of a JSON value: dict → sorted keys with value
    shapes; list → shape of its first element; scalars → type name (None is
    its own type, so a nullable field compares equal only when both are set
    or both are null)."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [shape(v[0])] if v else []
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if v is None:
        return "null"
    return "str"


def _loose(a, b) -> bool:
    """Is shape ``b`` (stand-in) compatible with shape ``a`` (legacy)?

    Every key the legacy side returns must be there with a compatible shape;
    EXTRA keys on the stand-in are allowed (clients ignore unknown keys).
    Null on one side matches any type (a field unset right now), an empty
    list matches any list."""
    if a == b:
        return True
    if a == "null" or b == "null":
        return True
    if isinstance(a, list) and isinstance(b, list):
        return not a or not b or _loose(a[0], b[0])
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) <= set(b) and all(_loose(a[k], b[k]) for k in a)
    return False


def _safe_cases(first_lease: dict) -> list[tuple]:
    """Requests that change nothing on either side (no acquire succeeds, no
    cleanup runs, no lease is ended). ``{hist}`` = the side's own newest
    history lease id (already ended)."""
    return [
        ("health", "GET", "/health", None, None, "shape"),
        ("gpus", "GET", "/api/v1/gpus", None, None, "shape"),
        ("leases", "GET", "/api/v1/leases", None, None, "shape"),
        ("queue", "GET", "/api/v1/queue", None, None, "shape"),
        ("history", "GET", "/api/v1/history?limit=3", None, None, "shape"),
        ("lease-detail (ended)", "GET", "/api/v1/leases/{hist}", None, None, "shape"),
        ("lease-detail unknown", "GET", "/api/v1/leases/zz00zz00", None, None, "exact"),
        ("acquire no prefer", "POST", "/api/v1/acquire", {}, None, "exact"),
        ("acquire unknown gpu", "POST", "/api/v1/acquire", {"prefer": "NO_SUCH_GPU"}, None, "exact"),
        ("acquire invalid json", "POST", "/api/v1/acquire", None, b"{not json", "exact"),
        ("release unknown", "POST", "/api/v1/release/zz00zz00", None, None, "exact"),
        ("release ended", "POST", "/api/v1/release/{hist}", None, None, "status+prefix"),
        ("kill unknown", "POST", "/api/v1/kill/zz00zz00", None, None, "exact"),
        ("cleanup unknown gpu", "POST", "/api/v1/cleanup/NO_SUCH_GPU", None, None, "exact"),
        ("legacy status", "POST", "/api/v1/legacy", {"action": "status"}, None, "shape"),
        ("legacy unknown action", "POST", "/api/v1/legacy", {"action": "nope"}, None, "exact"),
        ("legacy cleanup unknown gpu", "POST", "/api/v1/legacy",
         {"action": "cleanup", "gpu": "NO_SUCH_GPU"}, None, "exact"),
        ("legacy invalid json", "POST", "/api/v1/legacy", None, b"{not json", "exact"),
    ]


def compat_check(legacy: str, standin: str, *, http=_req) -> dict:
    """Replay the safe request set on both daemons and compare status codes
    and JSON (shape, or exact text for errors). ``standin`` must have at
    least one ended lease in its history (the lifecycle replay makes one)."""
    hist = {}
    for side, base in (("legacy", legacy), ("standin", standin)):
        _, h = http("GET", f"{base}/api/v1/history?limit=50")
        ended = [x for x in (h or []) if isinstance(x, dict) and x.get("status") != "active"]
        hist[side] = ended[0]["lease_id"] if ended else "zz00zz00"
    rows = []
    for name, method, path, body, raw, how in _safe_cases({}):
        res = {}
        for side, base in (("legacy", legacy), ("standin", standin)):
            res[side] = http(method, base + path.replace("{hist}", hist[side]), body, raw=raw)
        (ls, lb), (ss, sb) = res["legacy"], res["standin"]
        if how == "exact":
            ok = ls == ss and lb == sb
        elif how == "status+prefix":
            ok = ls == ss and isinstance(lb, dict) and isinstance(sb, dict) and \
                str(lb.get("error", "")).split(" is not active")[0].split(" ")[0] == \
                str(sb.get("error", "")).split(" is not active")[0].split(" ")[0]
        else:
            ok = ls == ss and _loose(shape(lb), shape(sb))
        rows.append({"case": name, "request": f"{method} {path}", "legacy": [ls, _brief(lb)],
                     "standin": [ss, _brief(sb)], "match": ok, "compare": how})
    return {"legacy": legacy, "standin": standin, "cases": rows,
            "matched": sum(r["match"] for r in rows), "total": len(rows)}


def _brief(v, n: int = 160):
    s = json.dumps(v, default=str) if not isinstance(v, str) else v
    return s if len(s) <= n else s[:n] + "…"


def lifecycle_check(standin: str, gpu: str, legacy_lease_example: Optional[dict] = None, *,
                    http=_req) -> dict:
    """The mutating request types, on the STAND-IN only: acquire (no wait),
    lease detail, gpus while held, second acquire → 409, release, release
    again → 404, kill of an ended lease. Compares the lease shape with a
    lease the legacy daemon returned (from its history) when given."""
    steps = []
    s, lease = http("POST", f"{standin}/api/v1/acquire",
                    {"prefer": gpu, "name": "okuro-compat-check", "wait": False,
                     "purpose": "protocol replay", "timeout": 120})
    steps.append(("acquire", s, lease))
    if s != 200 or not isinstance(lease, dict):
        return {"ok": False, "steps": steps}
    lid = lease["lease_id"]
    steps.append(("lease detail", *http("GET", f"{standin}/api/v1/leases/{lid}")))
    steps.append(("gpus while held", *http("GET", f"{standin}/api/v1/gpus")))
    steps.append(("second acquire (busy)", *http("POST", f"{standin}/api/v1/acquire",
                                                  {"prefer": gpu, "name": "okuro-compat-check-2"})))
    steps.append(("release", *http("POST", f"{standin}/api/v1/release/{lid}")))
    steps.append(("release again", *http("POST", f"{standin}/api/v1/release/{lid}")))
    steps.append(("kill ended", *http("POST", f"{standin}/api/v1/kill/{lid}")))
    expect = [200, 200, 200, 409, 200, 404, 200]
    ok = [st for _, st, _ in steps] == expect
    shape_ok = None
    if legacy_lease_example:
        shape_ok = _loose(shape(legacy_lease_example), shape(lease))
    return {"ok": ok and shape_ok is not False, "lease_shape_matches_legacy": shape_ok,
            "steps": [{"step": n, "status": st, "body": _brief(b)} for n, st, b in steps],
            "expected_status": expect}


def consumers(history: list[dict]) -> list[dict]:
    """Distinct callers in a history (name up to the first ':'), newest first."""
    seen: dict[str, dict] = {}
    for x in history or []:
        name = str(x.get("name") or "unnamed").split(":", 1)[0]
        row = seen.setdefault(name, {"consumer": name, "leases": 0, "last": None, "gpus": set(),
                                     "statuses": {}})
        row["leases"] += 1
        row["gpus"].add(x.get("gpu"))
        st = x.get("status")
        row["statuses"][st] = row["statuses"].get(st, 0) + 1
        at = x.get("acquired_at")
        if at and (row["last"] is None or at > row["last"]):
            row["last"] = at
    out = []
    for r in seen.values():
        r["gpus"] = sorted(g for g in r["gpus"] if g)
        out.append(r)
    return sorted(out, key=lambda r: r["last"] or "", reverse=True)


# ---- steps -------------------------------------------------------------------

def _in_quiet_hours(q: tuple, now: Optional[datetime] = None) -> bool:
    if not q:
        return False
    now = now or local_now()
    hm = now.strftime("%H:%M")
    start, end = q
    return start <= hm < end if start <= end else (hm >= start or hm < end)


def plan_steps(cfg: CutoverConfig) -> dict:
    unit = cfg.legacy_unit or "<gpu.gaso_compat.legacy_unit>"
    return {
        "preflight": [
            f"config: gpu.gaso_compat.port={cfg.port or '<unset>'}, legacy_unit={unit}, "
            f"gpu.governor.mode=enforce, comfyui.endpoint + comfyui.container",
            f"GET 127.0.0.1:{cfg.port}/health answers and is NOT okuro",
            f"GET 127.0.0.1:{cfg.port}/api/v1/leases == [] (no job running)",
            f"not inside quiet hours {cfg.quiet_hours or '(none set)'}",
            "snapshot: legacy history (consumers) + nvidia-smi per GPU → baseline file",
        ],
        "apply": [
            f"sudo systemctl stop {unit}",
            f"sudo systemctl disable {unit}",
            f"systemctl --user enable --now {GPU_UNIT} (enabled: with the legacy unit disabled, "
            "okuro-gpu must come back after a reboot)",
            f"verify within 30 s: 127.0.0.1:{cfg.port}/health provider=okuro + /api/v1/gpus shape "
            "— else automatic switch-back",
        ],
        "switch_back": [
            f"systemctl --user disable --now {GPU_UNIT}",
            f"sudo systemctl enable --now {unit}",
            f"verify within 30 s: 127.0.0.1:{cfg.port}/health answers, provider != okuro",
        ],
        "measure": [
            "per consumer since cutover: leases granted, 409s, wait time (requested→acquired), "
            "hold time, end status (released/expired/killed)",
            "consumers seen in the legacy history but not yet since cutover (one real job each)",
            "governor actions (ComfyUI /free sent / freed GB), VRAM per GPU vs baseline",
            "legacy kill path never used: no process of another tool ended by okuro",
        ],
    }


Runner = Callable[[list[str]], tuple[int, str]]


def _run(argv: list[str]) -> tuple[int, str]:
    p = subprocess.run(argv, capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def _wait_for(port: int, want: str, *, http=_req, timeout_s: float = 30.0,
              sleep=time.sleep, clock=time.monotonic) -> bool:
    end = clock() + timeout_s
    while True:
        if who_answers(port, http=http) == want:
            return True
        if clock() >= end:
            return False
        sleep(1.0)


def preflight(cfg: CutoverConfig, *, http=_req, now: Optional[datetime] = None) -> list[str]:
    """Problems that block a cutover (empty = go)."""
    problems = []
    if not cfg.port:
        problems.append("gpu.gaso_compat.port is not set")
    if not cfg.legacy_unit:
        problems.append("gpu.gaso_compat.legacy_unit is not set")
    if cfg.port:
        who = who_answers(cfg.port, http=http)
        if who != "legacy":
            problems.append(f"port {cfg.port} is answered by {who}, not the legacy daemon")
        else:
            st, leases = http("GET", f"http://127.0.0.1:{cfg.port}/api/v1/leases")
            if st != 200 or leases:
                problems.append(f"legacy daemon holds active lease(s): {_brief(leases)}")
    if _in_quiet_hours(cfg.quiet_hours, now):
        problems.append(f"inside quiet hours {cfg.quiet_hours}")
    return problems


def snapshot(cfg: CutoverConfig, dest: Path, *, http=_req, run: Runner = _run) -> Path:
    st, hist = http("GET", f"http://127.0.0.1:{cfg.port}/api/v1/history?limit=2000")
    rc, smi = run(["nvidia-smi", "--query-gpu=index,memory.used,memory.total", "--format=csv,noheader"])
    data = {"at": datetime.now(timezone.utc).isoformat(), "legacy_history": hist if st == 200 else [],
            "consumers": consumers(hist if st == 200 else []), "nvidia_smi": smi if rc == 0 else ""}
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(data, indent=2, default=list))
    return dest


def apply(cfg: CutoverConfig, *, run: Runner = _run, http=_req, sleep=time.sleep,
          clock=time.monotonic, log=print) -> dict:
    """Stop + disable the legacy unit, start okuro-gpu, verify — switch back
    automatically when verification fails. Call :func:`preflight` first."""
    done = []
    for argv in (["sudo", "systemctl", "stop", cfg.legacy_unit],
                 ["sudo", "systemctl", "disable", cfg.legacy_unit],
                 ["systemctl", "--user", "enable", "--now", GPU_UNIT]):
        rc, out = run(argv)
        done.append({"cmd": " ".join(argv), "rc": rc, "out": out})
        log(f"$ {' '.join(argv)} → {rc}")
        if rc != 0:
            back = switch_back(cfg, run=run, http=http, sleep=sleep, clock=clock, log=log)
            return {"ok": False, "steps": done, "switched_back": back}
    ok = _wait_for(cfg.port, "okuro", http=http, sleep=sleep, clock=clock)
    if ok:
        st, gpus = http("GET", f"http://127.0.0.1:{cfg.port}/api/v1/gpus")
        ok = st == 200 and isinstance(gpus, list) and all("active_lease" in g for g in gpus)
    if not ok:
        log("verification failed — switching back")
        back = switch_back(cfg, run=run, http=http, sleep=sleep, clock=clock, log=log)
        return {"ok": False, "steps": done, "switched_back": back}
    return {"ok": True, "steps": done}


def switch_back(cfg: CutoverConfig, *, run: Runner = _run, http=_req, sleep=time.sleep,
                clock=time.monotonic, log=print) -> dict:
    """Stop okuro-gpu, re-enable and start the legacy unit, verify."""
    done = []
    for argv in (["systemctl", "--user", "disable", "--now", GPU_UNIT],
                 ["sudo", "systemctl", "enable", "--now", cfg.legacy_unit]):
        rc, out = run(argv)
        done.append({"cmd": " ".join(argv), "rc": rc, "out": out})
        log(f"$ {' '.join(argv)} → {rc}")
    ok = _wait_for(cfg.port, "legacy", http=http, sleep=sleep, clock=clock)
    return {"ok": ok, "steps": done}


def measure(since_iso: str, *, standin: str, baseline: Optional[dict] = None, http=_req,
            governor_actions: Optional[list] = None) -> dict:
    """Post-cutover numbers per consumer from the stand-in's history."""
    st, hist = http("GET", f"{standin}/api/v1/history?limit=2000")
    rows = [x for x in (hist or []) if (x.get("acquired_at") or "") >= since_iso]
    now = consumers(rows)
    expected = [c["consumer"] for c in (baseline or {}).get("consumers", [])]
    seen = {c["consumer"] for c in now}
    return {"since": since_iso, "consumers": now,
            "not_seen_yet": [c for c in expected if c not in seen],
            "governor_actions": governor_actions or []}


def unit_text(python: str = sys.executable, *, workdir: Optional[str] = None,
              path_env: Optional[str] = None) -> str:
    """The okuro-gpu user unit. ``Restart=always`` doubles as the restart-on-
    deploy mechanism: the service exits by itself when a deploy asked for a
    restart and no acquire is waiting (gpu_service.request_restart)."""
    if workdir is None and "/.venv/" in python:
        workdir = python.split("/.venv/", 1)[0]          # the install root (no symlink resolve)
    # fixed, minimal: llama-server (~/.local/bin), nvidia-smi + docker (/usr/bin)
    path_env = path_env if path_env is not None else (
        f"{Path.home()}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    return (
        "[Unit]\n"
        "Description=okuro GPU owner — lease API + GASO-protocol stand-in + governor\n"
        "After=network.target docker.service\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"ExecStart={python} -m okuro gpu serve\n"
        + (f"WorkingDirectory={workdir}\n" if workdir else "")
        + f'Environment="PATH={path_env}"\n'
        "Restart=always\n"
        "RestartSec=3\n"
        # exit 78 = this edition has no GPU management (air): do not restart
        f"RestartPreventExitStatus={EXIT_NO_GPU_MANAGEMENT}\n\n"
        "[Install]\n"
        "WantedBy=default.target\n")


def unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / GPU_UNIT


def install_unit(*, run: Runner = _run, path: Optional[Path] = None, text: Optional[str] = None) -> dict:
    """Write the okuro-gpu user unit and reload systemd. NEVER enables or
    starts it — starting it is the cutover. Idempotent (unchanged file →
    nothing written, no reload)."""
    path = path or unit_path()
    text = text or unit_text()
    if path.exists() and path.read_text() == text:
        return {"written": False, "path": str(path), "reason": "unchanged"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    rc, out = run(["systemctl", "--user", "daemon-reload"])
    return {"written": True, "path": str(path), "daemon_reload_rc": rc}


__all__ = ["CutoverConfig", "GPU_UNIT", "apply", "compat_check", "consumers", "lifecycle_check",
           "install_unit", "measure", "plan_steps", "preflight", "shape", "snapshot", "switch_back",
           "unit_path", "unit_text",
           "who_answers"]
