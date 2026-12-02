# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Docker GPU gate (P5 N5) — a Docker authorization plugin: a container
#          create that asks for a GPU (--gpus / DeviceRequests, CDI devices, the
#          nvidia runtime, /dev/nvidia* devices, --privileged, NVIDIA_VISIBLE_DEVICES)
#          must carry the label okuro.lease=<id> of an ACTIVE okuro lease.
#          Mode audit (log + one note per image a day, never deny) until
#          enforce_after, then enforce. Every other request is allowed at once.
#          A note to the owner is an okuro.notify.owner item (GPU page), never ntfy.
#          Standard library only: dockerd blocks on this plugin, so it must
#          start fast and never fail on an import.
# index:
#   detection   def gpu_reasons (create body → why it wants a GPU) / def lease_label
#   config      def load_config (JSON file: mode, enforce_after, on_owner_down, notify)
#   lease       def owner_lease_check (okuro-gpu control socket: is the lease active?)
#   notes       def _notifier (owner notice → okuro.notify.owner item; test → ntfy) · OWNER_TTL_S
#   class Gate  (authz_req / authz_res / activate; audit log; notes)
#   server      def serve (unix socket: systemd's fd 3, or a path) / def main
# AGENT_HEADER_END -->
"""Docker GPU gate — the authorization plugin.

Protocol (Docker's authz plugin API, JSON over HTTP on a unix socket that
dockerd finds as ``/run/docker/plugins/<name>.sock``):

=======================================  ===========================================
POST /Plugin.Activate                    ``{"Implements": ["authz"]}``
POST /AuthZPlugin.AuthZReq                request → ``{"Allow": bool, "Msg": str}``
POST /AuthZPlugin.AuthZRes                response → ``{"Allow": true}`` (never blocks)
=======================================  ===========================================

Only ``POST /containers/create`` is inspected. A create asks for a GPU when
its body has any of: a ``HostConfig.DeviceRequests`` entry (``--gpus``; the
nvidia driver, a ``gpu`` capability or a CDI ``nvidia.com/gpu`` id),
``HostConfig.Runtime == "nvidia"``, a ``HostConfig.Devices`` path under
``/dev/nvidia``, ``HostConfig.Privileged`` (sees every device), or an
``NVIDIA_VISIBLE_DEVICES`` environment value other than ``void``/``none``.

Such a create needs ``Labels["okuro.lease"]`` naming an ACTIVE okuro lease —
``okuro gpu run --docker`` adds it; compose reads ``${OKURO_LEASE_ID}``.

Modes (config ``mode``): ``audit`` allows everything and logs what enforce
WOULD deny (plus one note per image per day); ``enforce`` denies. A note to
the owner is ONE okuro.notify.owner item per image, linked to okuro's GPU page
(owner ruling 2026-11-03: okuro's own notifications, not ntfy).
``enforce_after`` (ISO date-time) switches audit to enforce by itself — the
owner's "7 days audit, then enforce". When okuro-gpu cannot be asked
(``on_owner_down``, default ``allow``): the create is allowed and logged —
a stopped okuro must not stop Docker.

Failure mode stated plainly: dockerd refuses EVERY API request while a
configured authorization plugin does not answer. The socket unit keeps the
socket open (systemd restarts the service on the next connection); the
uninstall script removes the plugin from ``daemon.json`` and reloads dockerd.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import socket
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from pathlib import Path
from typing import Callable, Optional

from okuro.notify import templates as T

log = logging.getLogger("okuro.inference.docker_gate")

PLUGIN_NAME = "okuro-gpu-gate"
LABEL = "okuro.lease"            # lease_client.LABEL (kept literal: no okuro import here)
AUDIT, ENFORCE = "audit", "enforce"
_CREATE = re.compile(r"^(/v[0-9.]+)?/containers/create(\?|$)")
_NOTE_EVERY_S = 24 * 3600.0


# ---- detection ------------------------------------------------------------------

def gpu_reasons(body: dict) -> list[str]:
    """Why a container create body asks for a GPU ([] = it does not)."""
    if not isinstance(body, dict):
        return []
    host = body.get("HostConfig") or {}
    out: list[str] = []
    for dr in host.get("DeviceRequests") or []:
        dr = dr or {}
        caps = [c for group in (dr.get("Capabilities") or []) for c in (group or [])]
        ids = [str(i) for i in (dr.get("DeviceIDs") or [])]
        if str(dr.get("Driver") or "").lower() == "nvidia" or "gpu" in caps \
                or any(i.startswith("nvidia.com/gpu") for i in ids):
            out.append("DeviceRequests (--gpus)")
            break
        if str(dr.get("Driver") or "").lower() == "cdi" and any("nvidia" in i for i in ids):
            out.append("CDI nvidia device")
            break
    if str(host.get("Runtime") or "").lower() == "nvidia":
        out.append("runtime nvidia")
    for dev in host.get("Devices") or []:
        if str((dev or {}).get("PathOnHost") or "").startswith("/dev/nvidia"):
            out.append(f"device {dev.get('PathOnHost')}")
            break
    if host.get("Privileged"):
        out.append("privileged (sees every device)")
    for env in body.get("Env") or []:
        k, _, v = str(env).partition("=")
        if k == "NVIDIA_VISIBLE_DEVICES" and v.strip().lower() not in ("", "void", "none"):
            out.append(f"NVIDIA_VISIBLE_DEVICES={v}")
            break
    return out


def lease_label(body: dict) -> Optional[str]:
    labels = (body or {}).get("Labels") or {}
    val = labels.get(LABEL) if isinstance(labels, dict) else None
    return str(val).strip() or None if val is not None else None


# ---- config ------------------------------------------------------------------------

DEFAULT_CONFIG = {"mode": AUDIT, "enforce_after": None, "on_owner_down": "allow",
                  "log": None, "notify": {}}


def load_config(path: Optional[str]) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if path:
        try:
            raw = json.loads(Path(path).read_text())
            if isinstance(raw, dict):
                cfg.update({k: v for k, v in raw.items() if k in DEFAULT_CONFIG})
        except (OSError, ValueError) as exc:
            log.error("gate config %s unreadable (%s) — audit mode", path, exc)
            cfg = dict(DEFAULT_CONFIG)
    if cfg["mode"] not in (AUDIT, ENFORCE):
        cfg["mode"] = AUDIT
    return cfg


def _parse_when(raw) -> Optional[float]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


# ---- lease check (okuro-gpu control socket) --------------------------------------------

def _control_socket() -> str:
    home = Path(os.environ.get("OKURO_HOME") or Path.home() / ".okuro")
    path = home / "gpu-control.sock"
    if len(str(path)) <= 100:
        return str(path)
    import hashlib

    run = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/okuro-{os.getuid()}"
    return f"{run}/okuro-gpu-{hashlib.sha256(str(home).encode()).hexdigest()[:12]}.sock"


def owner_lease_check(lease_id: str, *, sock_path: Optional[str] = None,
                      timeout: float = 3.0) -> Optional[bool]:
    """True = an active okuro lease, False = unknown or ended, None = okuro-gpu
    could not be asked. ``GET /v1/gpu/leases/{id}`` on the control socket
    (mode 0600: the gate runs as okuro's user)."""
    import http.client

    class _UnixConn(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect(sock_path or _control_socket())

    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", lease_id or ""):
        return False
    try:
        conn = _UnixConn("okuro-gpu", timeout=timeout)
        conn.request("GET", f"/v1/gpu/leases/{lease_id}")
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
    except OSError:
        return None
    if resp.status == 404:
        return False
    if resp.status != 200:
        return None
    try:
        return json.loads(data).get("state") == "active"
    except ValueError:
        return None


# ---- the gate ------------------------------------------------------------------------

class Gate:
    def __init__(self, config: Optional[dict] = None, *,
                 lease_check: Callable[[str], Optional[bool]] = owner_lease_check,
                 clock: Callable[[], float] = time.time,
                 notify: Optional[Callable[[object], object]] = None):
        self.cfg = dict(DEFAULT_CONFIG, **(config or {}))
        self.lease_check = lease_check
        self._clock = clock
        self._notify = notify if notify is not None else _notifier(self.cfg.get("notify") or {})
        self.log_path = Path(self.cfg["log"]) if self.cfg.get("log") else _default_log()
        self._noted: dict[str, float] = {}
        self._announced_enforce = False

    def mode(self) -> str:
        after = _parse_when(self.cfg.get("enforce_after"))
        if self.cfg.get("mode") == ENFORCE or (after is not None and self._clock() >= after):
            if not self._announced_enforce and self.cfg.get("mode") != ENFORCE:
                self._announced_enforce = True
                self._say(T.docker_gate(enforcing_now=True, label=f"{LABEL}=<active okuro lease>"))
            return ENFORCE
        return AUDIT

    # ---- plugin calls ----
    def activate(self) -> dict:
        return {"Implements": ["authz"]}

    def authz_res(self, req: dict) -> dict:
        return {"Allow": True}

    def authz_req(self, req: dict) -> dict:
        method = str(req.get("RequestMethod") or "").upper()
        uri = str(req.get("RequestUri") or "")
        if method != "POST" or not _CREATE.match(uri):
            return {"Allow": True}
        body = _body(req.get("RequestBody"))
        if body is None:
            return {"Allow": True}
        reasons = gpu_reasons(body)
        if not reasons:
            return {"Allow": True}
        image = str(body.get("Image") or "?")
        lease = lease_label(body)
        verdict, why = self._judge(lease)
        mode = self.mode()
        allow = verdict or mode == AUDIT
        event = {"at": datetime.now(timezone.utc).isoformat(), "mode": mode, "image": image,
                 "user": req.get("User") or "", "gpu": reasons, "lease": lease,
                 "verdict": "ok" if verdict else "no lease", "why": why,
                 "allowed": allow}
        self._log(event)
        if verdict:
            return {"Allow": True}
        msg = (f"{PLUGIN_NAME}: a container that asks for a GPU ({', '.join(reasons)}) needs the "
               f"label {LABEL}=<active okuro lease> — {why}. Run it with "
               f"`okuro gpu run --docker -- docker run ...` (compose: labels: "
               f"{{{LABEL}: ${{OKURO_LEASE_ID}}}}).")
        if mode == AUDIT:
            self._note(image, T.docker_gate(image=image, why=why, reasons=reasons))
            return {"Allow": True}
        self._note(image, T.docker_gate(image=image, why=why, reasons=reasons, denied=True))
        return {"Allow": False, "Msg": msg}

    def _judge(self, lease: Optional[str]) -> tuple[bool, str]:
        if not lease:
            return False, f"no {LABEL} label"
        try:
            ok = self.lease_check(lease)
        except Exception as exc:  # noqa: BLE001 — a failing check is "owner down"
            log.exception("lease check failed")
            ok = None
            why = f"lease check failed: {exc}"
        else:
            why = ""
        if ok is True:
            return True, f"lease {lease} is active"
        if ok is None:
            down = str(self.cfg.get("on_owner_down") or "allow").lower()
            return down != "deny", why or "okuro-gpu could not be asked (on_owner_down: " + down + ")"
        return False, f"lease {lease} is not an active okuro lease"

    def _note(self, image: str, notice) -> None:
        now = self._clock()
        if now - self._noted.get(image, 0.0) < _NOTE_EVERY_S:
            return
        self._noted[image] = now
        self._say(notice)

    def _say(self, notice) -> None:
        try:
            self._notify(notice)
        except Exception:  # noqa: BLE001 — a note never blocks Docker
            log.exception("gate note failed")

    def _log(self, event: dict) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, default=str) + "\n")
        except OSError:
            log.exception("gate log write failed")


def _body(raw) -> Optional[dict]:
    if not raw:
        return None
    try:
        data = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
        out = json.loads(data)
    except (ValueError, TypeError):
        return None
    return out if isinstance(out, dict) else None


def _default_log() -> Path:
    home = Path(os.environ.get("OKURO_HOME") or Path.home() / ".okuro")
    return home / "logs" / "docker-gpu-gate.jsonl"


#: A blocked container's owner-notice item lives this long without another
#: note: it is about one start attempt, and the gate notes an image at most
#: once a day (_NOTE_EVERY_S) — a day and a margin.
OWNER_TTL_S = 26 * 3600.0


def _notifier(cfg: dict, *, transports=None, sent_log=None) -> Callable[[object], object]:
    """``send(notice)`` → an owner notice becomes its okuro.notify.owner item
    (imported on the first note, never at plugin start); a test or agent
    notice goes to the configured ntfy topic (logged only when no URL is set)."""
    url = str((cfg or {}).get("url") or "").rstrip("/")
    topic = str((cfg or {}).get("topic") or "")

    def send(notice):
        if notice.audience == "owner" and not notice.test:
            from okuro.notify.owner import notify_owner

            return notify_owner(notice, ttl_s=OWNER_TTL_S, transports=transports)["rows"]
        if not url:
            log.info("%s — %s", notice.headline, notice.action)
            return None
        from okuro.notify.deliver import send as deliver

        return deliver(notice, ["ntfy"], ntfy_url=f"{url}/{topic}" if topic else url,
                       transports=transports, sent_log=sent_log)

    return send


# ---- server --------------------------------------------------------------------------

def make_handler(gate: Gate):
    routes = {"/Plugin.Activate": lambda _: gate.activate(),
              "/AuthZPlugin.AuthZReq": gate.authz_req,
              "/AuthZPlugin.AuthZRes": gate.authz_res}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def address_string(self):          # a unix peer has no (host, port)
            return "dockerd"

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def do_POST(self):
            fn = routes.get(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            if fn is None:
                out, status = {"Err": f"unknown call {self.path}"}, 404
            else:
                try:
                    req = json.loads(raw or b"{}")
                    out, status = fn(req if isinstance(req, dict) else {}), 200
                except Exception as exc:  # noqa: BLE001 — answer, never hang dockerd
                    log.exception("gate call %s failed", self.path)
                    # a broken gate must not deny: allow and say why
                    out, status = {"Allow": True, "Msg": f"gate error: {exc}"}, 200
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/vnd.docker.plugins.v1.2+json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


class _UnixHTTPServer(ThreadingMixIn, HTTPServer):
    """One thread per connection. dockerd keeps a plugin connection open
    (HTTP/1.1 keep-alive) and opens more in parallel — e.g. for ``exec``. A
    single-threaded server served the held connection forever and every new
    one waited: every ``docker exec`` hung (measured 2026-10-04)."""
    address_family = socket.AF_UNIX
    daemon_threads = True

    def server_bind(self):                 # the socket is bound already (systemd / serve)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = PLUGIN_NAME, 0


def serve(gate: Gate, *, path: Optional[str] = None) -> None:
    """Serve on systemd's socket (``LISTEN_FDS``, fd 3) or bind ``path``."""
    if os.environ.get("LISTEN_FDS") and int(os.environ.get("LISTEN_PID") or os.getpid()) == os.getpid():
        sock = socket.socket(fileno=3)
    else:
        if not path:
            raise SystemExit("no systemd socket and no --socket path")
        Path(path).unlink(missing_ok=True)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(path)
        os.chmod(path, 0o600)
        sock.listen(16)
    srv = _UnixHTTPServer(sock.getsockname() or "gate", make_handler(gate),
                          bind_and_activate=False)
    srv.socket.close()
    srv.socket = sock
    srv.server_bind()
    log.info("%s serving (mode %s)", PLUGIN_NAME, gate.mode())
    srv.serve_forever()


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m okuro.inference.docker_gate",
                                 description="okuro Docker GPU gate (authz plugin)")
    ap.add_argument("--config", default=os.environ.get("OKURO_DOCKER_GATE_CONFIG"))
    ap.add_argument("--socket", default=None, help="bind this path (else systemd's fd 3)")
    ap.add_argument("--check", metavar="CREATE_BODY_JSON",
                    help="print the verdict for a container create body (no server)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    gate = Gate(load_config(args.config))
    if args.check:
        body = json.loads(Path(args.check).read_text())
        req = {"RequestMethod": "POST", "RequestUri": "/v1.47/containers/create",
               "RequestBody": base64.b64encode(json.dumps(body).encode()).decode()}
        print(json.dumps({"mode": gate.mode(), "gpu": gpu_reasons(body),
                          "lease": lease_label(body), **gate.authz_req(req)}, indent=2))
        return 0
    serve(gate, path=args.socket)
    return 0


if __name__ == "__main__":
    sys.exit(main())
