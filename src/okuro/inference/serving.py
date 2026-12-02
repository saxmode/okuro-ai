# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: The serving door — okuro's OpenAI surface for tools OUTSIDE okuro
#          (Docker containers, the LAN, host scripts), hosted by the GPU owner
#          (okuro-gpu), which deploys do not restart mid-request. The same
#          gateway app as the loopback one, plus: scoped-token auth for every
#          peer not PROVEN to run as a trusted local user (peer socket UID),
#          the legacy model names mapped to okuro
#          bundles, an in-flight count that holds a restart back, and a
#          listening socket that can come from systemd so it outlives the
#          process.
# index:
#   def serving_config          (conventions gpu.serving → port, host, scope, aliases, trusted_uids)
#   def model_aliases           (built-in legacy table ⊕ config; null removes)
#   def match_aliases           (regenerate the table from a legacy /v1/models list)
#   class ServingGuard          (ASGI: trusted local UID free · token for everyone else ·
#                                in-flight count)
#   def inherited_socket        (sd_listen_fds: the socket systemd holds for us)
#   def open_socket             (inherited, else bound here)
#   def socket_unit_text        (the okuro-gpu-serve.socket user unit)
# AGENT_HEADER_END -->
"""The serving door.

Why it lives in the GPU owner and not in okuro-daemon: okuro-daemon restarts
on every auto-deploy, and every engine its gateway owns is stopped with it —
a tool mid-request gets a reset and the next one pays a cold load. okuro-gpu
restarts only when a deploy asked for it AND nothing is in flight through it
(:func:`okuro.inference.gpu_service._door_blockers` counts this door too).

Why the socket can come from systemd: even that idle restart leaves the port
closed for RestartSec + start-up (~3–8 s), and a tool that connects then gets
"connection refused". A ``.socket`` unit (:func:`socket_unit_text`) keeps the
listening socket open in systemd across the restart; a connection that
arrives in the gap waits in the kernel's accept queue and is served by the
new process. Without the unit the door binds the port itself — it works, with
that gap.

Auth (decision D5, by IDENTITY since K6): a loopback peer is trusted only when
the socket it connects from belongs to a trusted user — okuro's own UID, plus
``gpu.serving.trusted_uids`` — read from the kernel's TCP table
(:mod:`okuro.keys.peer_uid`, the same lookup the orchestrator's token endpoint
uses). An address alone proves nothing: a local reverse proxy running as its
own user forwards the LAN to 127.0.0.1, and before K6 every such request was
served token-free. Every other peer — another local user, a proxy, a Docker
bridge, the LAN, the tailnet — must present a scoped token with the
``inference`` scope (``okuro tokens issue --tool <name> --scope inference``) as
``Authorization: Bearer``. ``GET /health`` answers without one (it says nothing
but up/down).
"""

from __future__ import annotations

import json
import logging
import os
import socket
from pathlib import Path
from typing import Optional

from okuro.keys.local_trust import IdentityGuard

log = logging.getLogger("okuro.inference.serving")

SERVING_CALLER_PREFIX = "serving"
SOCKET_UNIT = "okuro-gpu-serve.socket"
SD_LISTEN_FDS_START = 3
_OPEN_PATHS = ("/health",)

#: Legacy model id → okuro bundle id. Generated 2026-10-02 from the legacy
#: OpenAI gateway's live /v1/models (27 ids) by matching each id's GGUF file
#: name against the bundles' source files (:func:`match_aliases`); every id
#: matched exactly one bundle. Config ``gpu.serving.aliases`` adds to it and
#: overrides it.
LEGACY_ALIASES = {
    "deepreinforce-ai-ornith-1-0-35b": "text.deepreinforce-ai-ornith-1-0-35b.q5-k-m",
    "deepseek-r1-qwen-32b": "text.deepseek-r1-distill-qwen-32b-uncensored.q8-0",
    "dolphin3-0-r1-mistral-24b": "text.dolphin3-0-r1-mistral-24b-abliterated-i1.q6-k",
    "gemma-4-31b-it-qat-ud": "vision.gemma-4-31b-it-qat-ud.q4-k-xl",
    "glm-4-7-flash": "text.glm-4-7-flash.q8-0",
    "jebadiah-27b": "text.jebadiah-27b.q8-0",
    "l3-2-8x3b-moe-dark-champion-inst-18-4b-uncen-ablit-d-au":
        "text.l3-2-8x3b-moe-dark-champion-inst-18-4b-uncen-ablit-d-au.q8-0",
    "llama-3-1-8b": "text.meta-llama-3-1-8b-instruct.q8-0",
    "llama-3-2-3b": "text.llama-3-2-3b-instruct.q4-k-m",
    "llama-3-3-70b": "text.llama-3-3-70b-instruct.q4-k-m",
    "mistral-7b-v0-3": "text.mistral-7b-instruct-v0-3.q8-0",
    "mlabonne-gemma-3-27b-it": "text.mlabonne-gemma-3-27b-it-abliterated.q6-k",
    "qwen2-5-7b-00001-of-00003": "text.qwen2-5-7b-instruct.q8-0",
    "qwen2-5-coder-7b": "text.qwen2-5-coder-7b-instruct.q8-0",
    "qwen3-0-6b": "text.qwen3-0-6b.q8-0",
    "qwen3-32b": "text.qwen3-32b.q4-k-m",
    "qwen3-32b-q4-k-m": "text.qwen3-32b.q4-k-m",
    "qwen3-6-35b-a3b-claude-4-7-opus": "vision.huihui-qwen3-6-35b-a3b-claude-4-7-opus-abliterated-i1.q5-k-m",
    "qwen3-6-35b-a3b-ud": "vision.qwen3-6-35b-a3b-ud.q5-k-m",
    "qwen3-8-27b-obliterated": "text.qwen3-8-27b-obliterated.q4-k-m",
    "qwen3-8b-v2": "text.huihui-qwen3-8b-abliterated-v2-i1.q6-k",
    "qwen3-coder-next": "text.qwen3-coder-next.q4-k-m",
    "qwen3-next-80b-a3b": "text.qwen3-next-80b-a3b-instruct.q4-k-s",
    "qwen3-omni-30b-a3b": "vision.qwen3-omni-30b-a3b-thinking.q4-k-m",
    "qwen3-vl-30b-a3b": "vision.qwen3-vl-30b-a3b-thinking.q8-0",
    "qwen3-vl-30b-a3b-q6-k": "vision.huihui-qwen3-vl-30b-a3b-instruct-abliterated.q6-k",
    "qwen3vl-8b": "vision.qwen3vl-8b-instruct.f16",
}


def serving_config(conv: Optional[dict] = None) -> dict:
    """``conventions.gpu.serving``. The door is OFF unless a port is set:

    ``port`` (required to serve) · ``host`` (default 0.0.0.0) · ``scope``
    (token scope, default ``inference``) · ``aliases`` {legacy id: bundle id
    | null} · ``builtin_aliases`` (default true) · ``trusted_uids`` (local
    users served without a token besides okuro's own; default none).
    """
    from okuro.inference.gpu_governor import _conv
    from okuro.keys.scoped_tokens import INFERENCE

    raw = _conv("gpu.serving", None, conv) or {}
    if not isinstance(raw, dict):
        raw = {}
    port = raw.get("port")
    return {
        "enabled": bool(port) and raw.get("enabled", True) is not False,
        "port": int(port) if port else None,
        "host": str(raw.get("host") or "0.0.0.0"),
        "scope": str(raw.get("scope") or INFERENCE),
        "aliases": model_aliases(raw),
        "trusted_uids": [int(u) for u in (raw.get("trusted_uids") or [])
                         if str(u).strip().lstrip("-").isdigit()],
    }


def model_aliases(raw: Optional[dict] = None) -> dict:
    """The built-in legacy table, then the config's ``aliases`` on top (a
    null value removes a built-in name)."""
    raw = raw or {}
    out = dict(LEGACY_ALIASES) if raw.get("builtin_aliases", True) is not False else {}
    for name, target in (raw.get("aliases") or {}).items():
        if target in (None, "", False):
            out.pop(str(name), None)
        else:
            out[str(name)] = str(target)
    return out


def match_aliases(legacy_models: list[dict], bundles: list[tuple[str, list[str]]]) -> dict:
    """``{"mapped": {legacy id: bundle id}, "ambiguous": {...}, "unmapped": [...]}``.

    ``legacy_models`` are /v1/models rows carrying ``root`` (the GGUF path
    the legacy server loaded); ``bundles`` are ``(bundle id, [source file
    paths])``. Matched on the file name, case-insensitive — the legacy store
    and okuro's adopted bundles point at the same files under different
    directories."""
    by_name: dict[str, set[str]] = {}
    for bid, files in bundles:
        for f in files:
            if f:
                by_name.setdefault(Path(str(f)).name.lower(), set()).add(bid)
    mapped, ambiguous, unmapped = {}, {}, []
    for m in legacy_models:
        mid, root = m.get("id"), m.get("root") or ""
        hits = sorted(by_name.get(Path(str(root)).name.lower(), ()))
        if len(hits) == 1:
            mapped[mid] = hits[0]
        elif hits:
            ambiguous[mid] = hits
        else:
            unmapped.append(mid)
    return {"mapped": mapped, "ambiguous": ambiguous, "unmapped": unmapped}


def bundle_source_files() -> list[tuple[str, list[str]]]:
    """``(bundle id, [file paths it came from or holds])`` for every text
    bundle — what :func:`match_aliases` matches against."""
    from okuro.ai_models.bundle import bundles_root, scan_bundles

    root = bundles_root()
    out = []
    for b in scan_bundles():
        if b.capability not in ("llm", "vlm", "decide"):
            continue
        files: list[str] = []
        try:
            src = json.loads((root / b.id / "bundle.json").read_text()).get("source") or {}
        except (OSError, ValueError):
            src = {}
        for key in ("catalog_id", "adopted_from"):
            v = str(src.get(key) or "")
            if v:
                files.append(v.split(":", 1)[1] if v.startswith("local:") else v)
        fdir = root / b.id / "files"
        if fdir.is_dir():
            files += [str(p) for p in fdir.rglob("*.gguf")]
        out.append((b.id, files))
    return out


def _is_loopback(host: Optional[str]) -> bool:
    from okuro.keys.peer_uid import is_loopback

    return is_loopback(host)


class ServingGuard(IdentityGuard):
    """The serving door's guard: :class:`okuro.keys.local_trust.IdentityGuard`
    (a trusted local UID passes, everyone else needs a scoped token with
    ``scope``) with the 401 in the OpenAI error shape, so client libraries
    print the reason. Also guards the loopback gateway door
    (``surface="gateway"``; okuro-gpu's, or okuro-daemon's where it was not moved). ``trusted_uids`` None = the configured set
    (``security.trusted_uids`` + ``gpu.serving.trusted_uids``)."""

    def __init__(self, app, *, tokens=None, scope: Optional[str] = None, trusted_uids=None,
                 uid_of=None, surface: str = "serving", conv: Optional[dict] = None):
        super().__init__(app, surface=surface, tokens=tokens, scope=scope,
                         trusted_uids=trusted_uids, uid_of=uid_of, open_paths=_OPEN_PATHS, conv=conv)

    def _deny_body(self) -> dict:
        return {"error": {
            "message": f"okuro {self.surface}: a scoped token with the {self.scope!r} scope is "
                       f"required (Authorization: Bearer <token>; issue one with `okuro tokens "
                       f"issue --tool <name> --scope {self.scope}`)",
            "type": "authentication_error", "code": "invalid_api_key"}}


def inherited_socket(port: int, *, env=None) -> Optional[socket.socket]:
    """The listening socket systemd passed us for ``port`` (sd_listen_fds
    protocol: LISTEN_PID = us, LISTEN_FDS = n, fds 3..3+n-1), or None."""
    env = os.environ if env is None else env
    try:
        if int(env.get("LISTEN_PID", "0")) != os.getpid():
            return None
        n = int(env.get("LISTEN_FDS", "0"))
    except ValueError:
        return None
    for fd in range(SD_LISTEN_FDS_START, SD_LISTEN_FDS_START + n):
        try:
            sock = socket.socket(fileno=fd)
        except OSError:
            continue
        try:
            if sock.type == socket.SOCK_STREAM and sock.getsockname()[1] == int(port):
                sock.set_inheritable(False)
                return sock
        except (OSError, IndexError, TypeError):
            pass
        sock.detach()       # not ours to close: another unit's fd
    return None


def open_socket(host: str, port: int) -> tuple[socket.socket, bool]:
    """``(listening socket, inherited)`` — systemd's when it holds one for
    ``port``, else bound here (OSError while the port is taken)."""
    sock = inherited_socket(port)
    if sock is not None:
        return sock, True
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, int(port)))
        sock.listen(1024)
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(False)
    return sock, False


def socket_unit_text(host: str, port: int) -> str:
    """The user ``.socket`` unit that holds the serving port for okuro-gpu
    across its restarts (``Service=`` passes the fd to okuro-gpu.service)."""
    return (
        "[Unit]\n"
        "Description=okuro serving door — listening socket held across okuro-gpu restarts\n\n"
        "[Socket]\n"
        f"ListenStream={host}:{int(port)}\n"
        "Service=okuro-gpu.service\n"
        "FileDescriptorName=serving\n"
        "Backlog=1024\n"
        "ReusePort=false\n\n"
        "[Install]\n"
        "WantedBy=sockets.target\n")


def socket_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / SOCKET_UNIT


__all__ = ["LEGACY_ALIASES", "SERVING_CALLER_PREFIX", "SOCKET_UNIT", "ServingGuard",
           "bundle_source_files", "inherited_socket", "match_aliases", "model_aliases",
           "open_socket", "serving_config", "socket_unit_path", "socket_unit_text"]
