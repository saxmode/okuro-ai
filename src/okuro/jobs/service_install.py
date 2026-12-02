# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The `service_install` job kind (Onboarding v2 P2, owner decision W6
#          d7dab330): the install steps of a MODEL SERVICE the onboarding agent
#          packages — pip into its venv, a docker image, files from Hugging
#          Face, a git clone — run as ONE okuro job, so every byte it fetches
#          stands behind the owner's consent-download answer (the same
#          question with the size shown) and the same byte cap / "allow N GB
#          more" flow as a pull. Bytes are MEASURED (what landed on disk, what
#          the docker daemon reports transferred, what huggingface_hub writes),
#          never taken from the step's own words.
# index: STEP_KINDS / class StepError | canonical (the subject a yes binds to) |
#        validate | measured writers: _dir_bytes / _watch (pip, git) /
#        _docker_pull (Engine API stream) / _hf (ByteCap + no_xet) | run
# AGENT_HEADER_END -->
"""service_install — a model service's downloads, consented and capped.

**Args**::

    {service: <name>, size_gb: <the size the owner is asked about>,
     steps: [
       {kind: pip, venv: /abs/dir, packages: ["torch==2.6", ...], index_url?},
       {kind: docker, image: "org/server:1.2"},
       {kind: hf, repo: "Org/Name", dest: /abs/dir, files?: [...], revision?},
       {kind: git, url: "https://...", dest: /abs/dir, ref?}],
     max_bytes?: <set by job_step.start from the owner's answer>}

Every target directory is absolute and outside okuro's own trees
(``product_guard.protected_paths``): a model service lives in the user's own
folder, never in okuro.

**The cap.** ``max_bytes`` is ONE :class:`~okuro.ai_models.byte_cap.ByteCap`
over all steps. pip and git are watched (their target directory measured
every half second) and stopped (by PID) once it would pass; docker's own
transfer report is counted and the pull's stream closed; Hugging Face counts
each chunk before it is written (the pull's own mechanism). Past the cap the
job ends ``EXIT_OVER_CAP`` with ``over_cap {written_bytes, cap_bytes,
needed_bytes: None, passed: True}`` — the engine asks the owner again ("allow
up to N GB more", ``job_step.settle_over_cap``). What landed stays.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("okuro.jobs.service_install")

STEP_KINDS = ("pip", "docker", "hf", "git")
_KEYS = {"pip": ("venv", "packages", "index_url"), "docker": ("image",),
         "hf": ("repo", "dest", "files", "revision"), "git": ("url", "dest", "ref")}
_REQUIRED = {"pip": ("venv", "packages"), "docker": ("image",), "hf": ("repo", "dest"),
             "git": ("url", "dest")}
WATCH_S = 0.5
DOCKER_SOCKET = "/var/run/docker.sock"


class StepError(ValueError):
    """A step the contract refuses."""


#: (step kind, pattern, error_class, error_cause) — read off the TOOL's own
#: verdict where the step ends (its exit output / the daemon's message), so
#: the job's failure is typed where it is raised, never guessed later from
#: the job's summary. First match wins; no match is transient install_failed.
_STEP_VERDICTS: tuple = (
    ("pip", r"No matching distribution found|Could not find a version that satisfies|"
            r"Invalid requirement|ResolutionImpossible", "permanent", "invalid_args"),
    ("git", r"does not exist|does not appear to be a git repository|Repository not found|"
            r"not found", "permanent", "gone"),
    ("git", r"Authentication failed|could not read Username|terminal prompts disabled|"
            r"Permission denied \(publickey\)", "permanent", "credential"),
    ("docker", r"repository does not exist|manifest unknown|not found", "permanent", "gone"),
    ("docker", r"unauthorized|authentication required|access denied|denied:",
     "permanent", "credential"),
    ("docker", r"toomanyrequests|rate limit", "transient", "rate_limited"),
)


def step_failure(kind: str, text: str):
    """The typed failure of a step that ended with ``text`` (its tool's
    own words): permanent when the tool says the package / repo / image does
    not exist or the credential is refused, else transient install_failed."""
    import re as _re

    from okuro.jobs.failure import TRANSIENT, TypedFailure

    for k, pattern, cls, cause in _STEP_VERDICTS:
        if k == kind and _re.search(pattern, text or "", _re.I):
            return TypedFailure(text, error_class=cls, error_cause=cause)
    return TypedFailure(text, error_class=TRANSIENT, error_cause="install_failed")


def canonical(step: dict) -> dict:
    """One step as the subject a yes binds to: its kind and its own keys,
    sorted, lists in order (a reordered package list is another install)."""
    if not isinstance(step, dict):
        raise StepError("a step is a mapping {kind, ...}")
    kind = str(step.get("kind") or "")
    if kind not in STEP_KINDS:
        raise StepError(f"step kind {kind!r} — one of {', '.join(STEP_KINDS)}")
    unknown = sorted(set(step) - {"kind", *_KEYS[kind]})
    if unknown:
        raise StepError(f"{kind} step: unknown key(s) {unknown}")
    out: dict = {"kind": kind}
    for k in _KEYS[kind]:
        v = step.get(k)
        if v in (None, "", []):
            continue
        out[k] = [str(x) for x in v] if isinstance(v, (list, tuple)) else str(v)
    missing = [k for k in _REQUIRED[kind] if k not in out]
    if missing:
        raise StepError(f"{kind} step needs {', '.join(missing)}")
    return out


def subject(args: dict) -> dict:
    """What an owner's yes to this install is about (authority.job_subject)."""
    a = args or {}
    steps = []
    for s in a.get("steps") or []:
        try:
            steps.append(canonical(s))
        except StepError:
            steps.append({"invalid": json.dumps(s, sort_keys=True, default=str)})
    return {"service": str(a.get("service") or "").strip(), "steps": steps}


def words(args: dict) -> str:
    """The install in the owner's words: ``<service>: pip torch, docker x``."""
    s = subject(args)
    parts = []
    for st in s["steps"]:
        kind = st.get("kind", "?")
        what = {"pip": lambda: ", ".join(st.get("packages") or []),
                "docker": lambda: st.get("image"), "hf": lambda: st.get("repo"),
                "git": lambda: st.get("url")}.get(kind, lambda: "?")()
        parts.append(f"{kind} {what}")
    return f"{s['service'] or 'a model service'} ({'; '.join(parts) or 'no steps'})"


def _protected(path: Path) -> Optional[str]:
    from okuro.orchestrator.product_guard import protected_paths

    try:
        roots = protected_paths()
    except Exception:  # noqa: BLE001 — no guard read: refuse rather than guess
        return "okuro's protected paths could not be read"
    p = path.resolve()
    for r in roots:
        rp = Path(r)
        if p == rp or rp in p.parents:
            return f"{path} is inside okuro's own tree {r}"
    return None


def validate(args: dict) -> None:
    a = args or {}
    if not str(a.get("service") or "").strip():
        raise StepError("a service_install names its service")
    steps = a.get("steps")
    if not isinstance(steps, list) or not steps:
        raise StepError("a service_install lists its steps")
    for s in steps:
        c = canonical(s)
        for key in ("venv", "dest"):
            if key in c:
                p = Path(c[key])
                if not p.is_absolute():
                    raise StepError(f"{c['kind']} step: {key} {c[key]!r} is not an absolute path")
                why = _protected(p)
                if why:
                    raise StepError(f"{c['kind']} step: {why} — a model service lives in "
                                    "the user's own folder")
        if c["kind"] == "git" and not c["url"].startswith(("https://", "http://")):
            raise StepError("git step: url is an http(s) URL")
    if a.get("max_bytes") is not None and int(a["max_bytes"]) <= 0:
        raise StepError("max_bytes is more than 0")


# ---- measured writers -----------------------------------------------------------------

def _dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                continue
    return total


def _kill(proc: subprocess.Popen) -> None:
    """Stop a step's process group by PID (never by pattern) — its tree on Windows."""
    from okuro.system.proc_group import signal_group

    try:
        signal_group(proc.pid)
    except OSError:
        proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        try:
            signal_group(proc.pid, kill=True)
        except OSError:
            proc.kill()
        proc.wait(10)


def _watch(argv: list[str], target: Path, cap, on_bytes: Callable[[int], None],
           *, env: Optional[dict] = None, sleep: Callable[[float], None] = time.sleep,
           kind: str = "") -> int:
    """Run ``argv``; every :data:`WATCH_S` add what ``target`` grew by to
    ``cap`` (raises ByteCapExceeded after stopping the process). Returns the
    bytes the step landed; a non-zero exit raises the step's TYPED failure
    (:func:`step_failure`, read off the tool's own output)."""
    from okuro.ai_models.byte_cap import ByteCapExceeded

    import tempfile

    target.mkdir(parents=True, exist_ok=True)
    base = _dir_bytes(target)
    counted = 0
    # The output goes to a file, never a pipe: this loop only polls, so a
    # pipe would fill (64 KB) and block the tool mid-download — pip's progress
    # bar on a large wheel did exactly that for 22 h (2026-11-08).
    log = tempfile.TemporaryFile()
    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                            env={**os.environ, **(env or {})}, start_new_session=True)

    def measure() -> None:
        nonlocal counted
        now = max(0, _dir_bytes(target) - base)
        if now > counted:
            if cap is not None:
                try:
                    cap.add(now - counted)
                except ByteCapExceeded:
                    _kill(proc)
                    raise
            counted = now
            on_bytes(now)

    try:
        while proc.poll() is None:
            sleep(WATCH_S)
            measure()
        measure()
        size = log.seek(0, os.SEEK_END)
        log.seek(max(0, size - 4096))
        out = log.read().decode("utf-8", "replace")
    finally:
        log.close()
    if proc.returncode != 0:
        raise step_failure(kind, f"{argv[0]} exited {proc.returncode}: {out[-400:]}")
    return counted


def _pip(step: dict, cap, on_bytes) -> int:
    venv = Path(step["venv"])
    py = venv / "bin" / "python"
    if not py.exists():
        made = subprocess.run([sys.executable, "-m", "venv", str(venv)], capture_output=True,
                              text=True)
        if made.returncode != 0:
            from okuro.jobs.failure import PERMANENT, TypedFailure

            raise TypedFailure(f"the venv {venv} could not be made: {made.stderr[-300:]}",
                               error_class=PERMANENT, error_cause="not_runnable")
    argv = [str(py), "-m", "pip", "install", "--no-cache-dir", "--no-input"]
    if step.get("index_url"):
        argv += ["--index-url", step["index_url"]]
    return WATCH(argv + list(step["packages"]), venv, cap, on_bytes, kind="pip")


def _git(step: dict, cap, on_bytes) -> int:
    dest = Path(step["dest"])
    argv = ["git", "clone", "--depth", "1"]
    if step.get("ref"):
        argv += ["--branch", step["ref"]]
    return WATCH(argv + [step["url"], str(dest)], dest, cap, on_bytes, kind="git")


def _docker_pull(step: dict, cap, on_bytes, *, socket_path: Optional[str] = None) -> int:
    """``POST /images/create`` on the docker daemon's socket; its stream
    reports each layer's transferred bytes (``Downloading`` progressDetail
    current) — counted into ``cap``; past it the stream is closed, which
    stops the pull."""
    import httpx

    from okuro.ai_models.byte_cap import ByteCapExceeded

    image = step["image"]
    name, _, tag = image.rpartition(":") if ":" in image.rsplit("/", 1)[-1] else (image, "", "")
    params = {"fromImage": name or image, "tag": tag or "latest"}
    layers: dict[str, int] = {}
    counted = 0
    transport = httpx.HTTPTransport(uds=socket_path or SOCKET())
    with httpx.Client(transport=transport, timeout=httpx.Timeout(None, connect=10.0)) as c:
        with c.stream("POST", "http://docker/images/create", params=params) as r:
            if r.status_code >= 400:
                said = r.read()[:300].decode("utf-8", "replace")
                err = step_failure("docker", f"docker refused the pull of {image} "
                                             f"(HTTP {r.status_code}): {said}")
                if r.status_code == 404 and err.error_class != "permanent":
                    err.error_class, err.error_cause = "permanent", "gone"
                raise err
            for line in r.iter_lines():
                if not line.strip():
                    continue
                ev = json.loads(line)
                if ev.get("error"):
                    raise step_failure("docker", f"docker pull {image}: {ev['error']}")
                cur = (ev.get("progressDetail") or {}).get("current")
                if ev.get("status") == "Downloading" and ev.get("id") and cur:
                    layers[ev["id"]] = max(layers.get(ev["id"], 0), int(cur))
                now = sum(layers.values())
                if now > counted:
                    if cap is not None:
                        try:
                            cap.add(now - counted)
                        except ByteCapExceeded:
                            r.close()
                            raise
                    counted = now
                    on_bytes(now)
    return counted


def _hf(step: dict, cap, on_bytes) -> int:
    """huggingface_hub.snapshot_download into the service's own dir, every
    chunk counted BEFORE it is written (the pull's ByteCap + no_xet)."""
    import contextlib

    from okuro.ai_models.byte_cap import ByteCap, no_xet

    dest = Path(step["dest"])
    before = cap.written if cap is not None else 0
    counter = cap if cap is not None else ByteCap(1 << 62)
    with (no_xet() if cap is not None else contextlib.nullcontext()):
        SNAPSHOT(repo_id=step["repo"], local_dir=str(dest), revision=step.get("revision"),
                 allow_patterns=step.get("files") or None, tqdm_class=counter.hf_tqdm_class())
    got = counter.written - (before if cap is not None else 0)
    on_bytes(got)
    return got


#: Test seams.
WATCH: Callable[..., int] = _watch
SOCKET: Callable[[], str] = lambda: DOCKER_SOCKET  # noqa: E731


def _snapshot(**kw):
    """huggingface_hub's snapshot with okuro's one identity
    (``source_http.hf_identity``) and its failures typed where raised
    (401/403/404 permanent with their cause)."""
    from huggingface_hub import snapshot_download

    from okuro.ai_models.source_http import hf_errors, hf_identity

    with hf_errors():
        return snapshot_download(**{**hf_identity("model-service-install"), **kw})


SNAPSHOT: Callable[..., object] = _snapshot
RUNNERS = {"pip": _pip, "docker": _docker_pull, "hf": _hf, "git": _git}


def run(args: dict, *, job_id: str = "") -> tuple[int, dict]:
    """Inside the unit: every step in order. ``(exit code, result)``; the
    result's ``bytes`` is what was MEASURED, per step and in total."""
    from okuro.ai_models.byte_cap import ByteCap, ByteCapExceeded
    from okuro.jobs.kinds import EXIT_OVER_CAP
    from okuro.units import gb_of

    validate(args)
    service = str(args["service"]).strip()
    cap = ByteCap(int(args["max_bytes"])) if args.get("max_bytes") else None
    progress = None
    if job_id and job_id != "local":
        from okuro.jobs.progress import ProgressFile

        progress = ProgressFile(job_id, unit="bytes", label=service)
    done_before = 0
    out: dict = {"service": service, "steps": [], "bytes": 0}

    def on_bytes(n: int) -> None:
        if progress is not None:
            progress.update(done_before + n)

    for raw in args["steps"]:
        step = canonical(raw)
        row = {"kind": step["kind"], "target": step.get("venv") or step.get("dest")
               or step.get("image"), "bytes": 0}
        out["steps"].append(row)
        try:
            row["bytes"] = int(RUNNERS[step["kind"]](step, cap, on_bytes) or 0)
            row["status"] = "done"
        except ByteCapExceeded as exc:
            row["status"] = "stopped at the cap"
            written = int(exc.written_bytes)
            out["bytes"] = written
            out["over_cap"] = {"written_bytes": written, "cap_bytes": int(exc.cap_bytes),
                               "needed_bytes": None, "passed": True}
            out["summary"] = (f"stopped: the install of {service} is bigger than you allowed "
                              f"({gb_of(exc.cap_bytes):.1f} GB) — its full size is unknown; "
                              f"{gb_of(written):.1f} GB written and kept")
            if progress is not None:
                progress.update(written, force=True)
            return EXIT_OVER_CAP, out
        except Exception as exc:  # noqa: BLE001 — the verdict reaches the result file
            from okuro.jobs.failure import TRANSIENT, failed, typed

            row["status"] = "failed"
            out["bytes"] = done_before + row["bytes"]
            out["error"] = f"{step['kind']} step failed: {exc}"
            out["summary"] = f"{service}: {out['error']}"
            # typed where it was raised (a step's tool verdict, a source's
            # 401/403/404); a failure nobody typed is transient WITH a cause
            own = typed(exc)
            out.update(own.to_dict() if own is not None else
                       failed(TRANSIENT, "install_failed", out["error"]))
            if own is not None and not out.get("error_reason"):
                out["error_reason"] = out["error"]
            return 1, out
        done_before += row["bytes"]
    out["bytes"] = cap.written if cap is not None else done_before
    if progress is not None:
        progress.update(out["bytes"], out["bytes"], force=True)
    out["summary"] = (f"{service} installed: {len(out['steps'])} step(s), "
                      f"{gb_of(out['bytes']):.2f} GB measured")
    return 0, out


__all__ = ["DOCKER_SOCKET", "RUNNERS", "SNAPSHOT", "SOCKET", "STEP_KINDS", "StepError",
           "WATCH", "canonical", "run", "subject", "validate", "words"]
