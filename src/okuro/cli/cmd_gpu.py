# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro gpu — GPU status, and okuro as the machine's GPU owner: run
#          the owner service (lease API + GASO stand-in + governor), replay the
#          protocol against the legacy daemon, cut over / switch back, extract
#          a Blackwell-capable llama.cpp build, one governor tick.
# index:
#   def gpu (group; bare `okuro gpu` = status)   def _status
#   def serve / compat_check / governor_tick / engine_extract
#   group cutover: plan / preflight / apply / switch_back / measure / unit
#   group runtime: list / start / stop / unload (through okuro-gpu's control socket)
#   def peaks (learned VRAM peaks, K4; --forget)
#   group serving: unload / aliases / socket-unit (the serving door, P2)
#   def run_cmd (`okuro gpu run`: any command under a GPU lease, P4)   group lease: acquire / release
#   group guard (cmd_gpu_guard: the slotline invariant guard, P1)
# AGENT_HEADER_END -->
"""okuro gpu — GPU status and GPU ownership."""

import json

import click

from .output import console, data_table


@click.group(invoke_without_command=True)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
@click.pass_context
def gpu(ctx, as_json):
    """GPU allocation and VRAM status (and okuro as the GPU owner)."""
    if ctx.invoked_subcommand is None:
        _status(as_json)


def _status(as_json: bool) -> None:
    from okuro.system.gpu import get_gpu_status

    status = get_gpu_status()

    if as_json:
        click.echo(json.dumps(status, indent=2, default=str))
        return

    gpus = status.get("gpus", [])
    if not gpus:
        console.print("[dim]No GPUs detected[/dim]")
        return

    rows = []
    for g in gpus:
        idx = str(g.get("id", "?"))
        name = g.get("name", "?")
        model = g.get("model", "")
        vram = g.get("vram", {})
        used = vram.get("used_mb", 0)
        total = vram.get("total_mb", 0)
        temp = f"{g.get('temperature_c', '?')}°C"
        pct = f"{vram.get('utilization_percent', 0)}%"
        util = f"{g.get('utilization_percent', 0)}%"
        rows.append([idx, name, model, f"{used}/{total} MB", pct, temp, util])

    table = data_table(
        ["ID", "NAME", "MODEL", "VRAM", "USED", "TEMP", "UTIL"],
        rows,
    )
    console.print(table)


@gpu.command("serve")
@click.option("--port", type=int, default=None, help="Native lease API port (default gpu.api_port / 13339).")
@click.option("--gaso-port", type=int, default=None,
              help="Also answer the GASO protocol here (default gpu.gaso_compat.port; unset = off).")
@click.option("--no-idle", is_flag=True, help="Do not run the governor's idle unload.")
@click.option("--record-only", is_flag=True,
              help="Governor records every ComfyUI /free it would send, sends none (dry-run).")
def serve(port, gaso_port, no_idle, record_only):
    """Run the GPU owner service (loopback only) until SIGTERM/SIGINT."""
    import asyncio
    import logging
    import signal

    from okuro.inference import gpu_service
    from okuro.system import exit_deadline

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    gport = gaso_port if gaso_port is not None else gpu_service.gaso_port()

    async def main():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        def _stop() -> None:
            exit_deadline.arm("okuro-gpu")
            stop.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, _stop)
        svc = None
        if record_only:
            from okuro.inference.broker import Broker
            from okuro.inference.gpu_governor import DRY_RUN, Governor

            broker = Broker()
            svc = gpu_service.GpuService(broker=broker,
                                         governor=Governor(broker.db_path, broker=broker, mode=DRY_RUN))
        await gpu_service.serve(port=port, gaso_port_=gport, stop_event=stop, idle=not no_idle, svc=svc)

    try:
        asyncio.run(main())
    except gpu_service.GpuManagementOff as exc:
        from okuro.inference.gpu_cutover import EXIT_NO_GPU_MANAGEMENT

        click.echo(f"okuro gpu serve: {exc}", err=True)
        raise SystemExit(EXIT_NO_GPU_MANAGEMENT) from None


@gpu.command("status")
@click.option("--json", "as_json", is_flag=True)
def owner_status(as_json):
    """Every GPU holder by identity and class, okuro leases + booking, queue,
    user programs, the night rule, governor."""
    from okuro.inference.gpu_service import GpuService

    st = GpuService().status()
    if as_json:
        click.echo(json.dumps(st, indent=2, default=str))
        return
    from okuro.notify.vocab import gpu_name, plain, program_name

    adm = st.get("admission") or {}
    blocked = adm.get("blocked") or []
    # The answer first: is anything waiting, and why (plain words, okuro.notify).
    # Two places hold waiting work: the broker's queue (blocked) and the Make
    # lines (a job waits there, or in a runtime's door, until it asks).
    lines = st.get("make") or []
    for b in blocked:
        console.print(f"[yellow]Waiting:[/yellow] {b.get('text')}")
    for ln in lines:
        name = "Make" if ln.get("line") == "make" else "A private Make line"
        parts = [f"{ln.get('running', 0)} running", f"{ln.get('waiting', 0)} waiting"]
        if ln.get("gpu_waiting"):
            parts.append(f"{ln['gpu_waiting']} of them for GPU room")
        if ln.get("paused"):
            parts.append(f"{ln['paused']} paused")
        console.print(f"[yellow]{name}:[/yellow] " + ", ".join(parts))
        for says in ln.get("says") or []:
            console.print(f"  {plain(says)}")
    if not blocked and not any(ln.get("waiting") for ln in lines):
        console.print("No job is waiting for a GPU.")
    rows = []
    for idx, g in sorted(st["gpus"].items()):
        for ln in g["okuro_leases"] + g.get("standing_leases", []):
            b = ln.get("booking") or {}
            note = b.get("booking") or ("whole GPU" if ln.get("exclusive") else ln["phase"])
            if b.get("why"):
                note += f" — {plain(b['why'])}"
            elif b.get("attributed_gb") is not None:
                note += f" (uses {b['attributed_gb']:.1f} GB)"
            rows.append([gpu_name(idx), f"okuro · {ln['kind']}", ln["model_id"],
                         ln["lease_id"], f"{ln['vram_gb']:.1f} GB", plain(note)])
        for p in g.get("holders", []):
            cls = _CLASS_WORDS.get(p.get("class", ""), plain(str(p.get("class", "?"))))
            who = (program_name(p.get("identity")) if p.get("class") in ("intruder", "user_program",
                                                                         "desktop")
                   else str(p.get("identity")))
            note = (f"{p['lease_kind']} ({p['link']})" if p.get("lease_id")
                    else f"managed by okuro ({p['governed']})" if p.get("governed") else "")
            rows.append([gpu_name(idx), cls, who, p.get("lease_id") or "",
                         f"{p.get('used_mb', 0) / 1024:.1f} GB", note])
    console.print(data_table(["GPU", "WHAT", "WHO", "RESERVATION", "MEMORY", "NOTE"], rows))
    if st.get("runtimes"):
        _print_runtimes(st["runtimes"])
    progs = st.get("user_programs") or st.get("intruders") or {}
    night = (f" · night rule {adm['night']}{' (now)' if adm.get('is_night') else ''}"
             if adm.get("night") else "")
    console.print(f"Idle unloader: {st['governor']['mode']} · programs using a GPU: "
                  f"{len(progs.get('active') or [])} (okuro never stops them){night} · "
                  f"ComfyUI: {st['comfyui']}")


#: gpu_truth classes → what the owner reads in `okuro gpu status`.
_CLASS_WORDS = {"leased": "okuro · reserved", "governed": "okuro service", "okuro": "okuro",
                "desktop": "screen", "user_program": "program", "intruder": "program"}


@gpu.command("governor-tick")
@click.option("--live", is_flag=True, help="Really send /free (default for this command: record only).")
def governor_tick(live):
    """One idle-unload pass now. Records what it would do unless --live."""
    from okuro.inference.gpu_governor import DRY_RUN, Governor, governor_mode

    gov = Governor(mode=governor_mode() if live else DRY_RUN)
    out = {"idle": gov.idle_tick()}
    if live:
        # okuro's own ComfyUI: bring the lease ledger in line (adopt/heartbeat/release)
        out["own_comfyui"] = gov.own_tick()
    click.echo(json.dumps(out, indent=2, default=str))


@gpu.command("reclaim")
@click.option("--gpu", "which", default="all", show_default=True,
              help="all, a GPU index, or a list best-first (0,1).")
@click.option("--dry-run", is_flag=True, help="Say what would be released; change nothing.")
@click.option("--json", "as_json", is_flag=True)
def reclaim(which, dry_run, as_json):
    """Make room now: release every GPU holder that is doing nothing.

    Idle runtimes are stopped (lease released), idle okuro engines evicted,
    idle governed services get their free call — each by the rule its own
    verb uses, so nothing with a request in flight, an open WebSocket or a
    working queue is touched. Standing services, job leases and programs
    okuro does not govern are kept and listed."""
    status, body = _control("POST", f"/v1/gpu/reclaim?gpu={which}" + ("&dry_run=1" if dry_run else ""),
                            timeout=600.0)
    if status != 200:
        raise click.ClickException(body.get("error") or f"HTTP {status}")
    if as_json:
        click.echo(json.dumps(body, indent=2, default=str))
        return
    for g in body.get("gpus") or []:
        free = (f"{g['free_before_gb']:.1f} GB free" if body.get("dry_run")
                else f"{g['free_before_gb']:.1f} → {g['free_after_gb']:.1f} GB free")
        console.print(f"[bold]GPU{g['gpu']}[/bold] · {free}" + (" · dry run" if body.get("dry_run") else ""))
        rows = [[r["how"], r["holder"], r["kind"], f"{float(r.get('gb') or 0):.1f}", ""]
                for r in g["released"]]
        rows += [["kept", r["holder"], r["kind"], f"{float(r.get('gb') or 0):.1f}", r.get("why") or ""]
                 for r in g["kept"]]
        rows += [["left alone", r.get("label") or "?", _CLASS_WORDS.get(r.get("class") or "", "program"),
                  f"{float(r.get('gb') or 0):.1f}", "not okuro's — never touched"]
                 for r in g["left_alone"]]
        console.print(data_table(["ACTION", "HOLDER", "KIND", "GB", "WHY"], rows) if rows
                      else "[dim]nothing holds this GPU[/dim]")


@gpu.command("compat-check")
@click.option("--legacy", required=True, help="Legacy daemon base URL, e.g. http://127.0.0.1:13206")
@click.option("--standin", required=True, help="Stand-in base URL, e.g. http://127.0.0.1:13216")
@click.option("--lifecycle-gpu", default=None,
              help="Also run acquire/release/kill against the STAND-IN on this GPU name.")
@click.option("--json", "as_json", is_flag=True)
def compat_check(legacy, standin, lifecycle_gpu, as_json):
    """Replay the protocol's request types on both daemons and compare.

    Against the legacy daemon only requests that change nothing are sent
    (reads, and requests it refuses before acting)."""
    from okuro.inference import gpu_cutover as C

    out = {}
    if lifecycle_gpu:
        _, hist = C._req("GET", f"{legacy}/api/v1/history?limit=1")
        example = hist[0] if isinstance(hist, list) and hist else None
        out["lifecycle"] = C.lifecycle_check(standin, lifecycle_gpu, example)
    out["replay"] = C.compat_check(legacy, standin)
    if as_json:
        click.echo(json.dumps(out, indent=2, default=str))
        return
    rows = [[r["case"], str(r["legacy"][0]), str(r["standin"][0]), "yes" if r["match"] else "NO"]
            for r in out["replay"]["cases"]]
    console.print(data_table(["CASE", "LEGACY", "STAND-IN", "MATCH"], rows))
    console.print(f"{out['replay']['matched']}/{out['replay']['total']} match")
    if "lifecycle" in out:
        console.print(f"lifecycle on stand-in: {'ok' if out['lifecycle']['ok'] else 'FAILED'}")


@gpu.command("engine-extract")
@click.option("--image", required=True, help="llama.cpp server image, e.g. llama-cpp-server:local")
@click.option("--dest", required=True, type=click.Path(), help="Directory for app/ and cuda/")
def engine_extract(image, dest):
    """Copy a llama.cpp build (+ CUDA runtime libs) out of an image; print the config."""
    from pathlib import Path

    from okuro.inference.llama_builds import extract_from_image

    b = extract_from_image(image, Path(dest))
    console.print("add to conventions in ~/.okuro/config.yaml:")
    console.print("inference:\n  llama_server_builds:\n"
                  f"    - path: {b.path}\n      lib_dirs: [{', '.join(b.lib_dirs)}]")


@gpu.command("engine-install")
@click.option("--image", default="llama-cpp-server:local", show_default=True,
              help="llama.cpp server image to take the build from.")
@click.option("--name", default=None, help="Directory name under the engines dir.")
@click.option("--force", is_flag=True, help="Re-extract even when an identical build verifies.")
@click.option("--verify", "verify_only", is_flag=True, help="Only re-check sha256 of installed builds.")
def engine_install(image, name, force, verify_only):
    """Install a llama.cpp build (e.g. Blackwell sm_120) under
    ~/.local/share/okuro/engines — idempotent, sha256 per file. It is used
    only once conventions.inference.llama_server_builds is set to 'installed'."""
    from okuro.inference import llama_builds as LB

    if verify_only:
        root = LB.engines_dir()
        for d in sorted(root.glob("*")) if root.exists() else []:
            if (d / LB.MANIFEST).exists():
                v = LB.verify(d, deep=True)
                click.echo(f"{d.name}: {'ok' if v['ok'] else 'FAILED'} "
                           f"missing={v['missing']} changed={v['changed']}")
        return
    res = LB.install_from_image(image, name=name, force=force)
    b = res.pop("build", None)
    click.echo(json.dumps({**res, "binary": b.path if b else None,
                           "lib_dirs": list(b.lib_dirs) if b else []}, indent=2))
    click.echo("to use it: conventions.inference.llama_server_builds: installed")


@gpu.group("cutover")
def cutover():
    """Legacy GPU arbiter → okuro stand-in, and back. Runs nothing without --yes."""


@cutover.command("plan")
def cutover_plan():
    """Print every step, the switch-back and what gets measured."""
    from okuro.inference import gpu_cutover as C

    cfg = C.CutoverConfig.load()
    for section, steps in C.plan_steps(cfg).items():
        console.print(f"[bold]{section}[/bold]")
        for n, s in enumerate(steps, 1):
            console.print(f"  {n}. {s}")
    if cfg.port and C.who_answers(cfg.port) == "legacy":
        _, hist = C._req("GET", f"http://127.0.0.1:{cfg.port}/api/v1/history?limit=2000")
        rows = [[c["consumer"], str(c["leases"]), ",".join(c["gpus"]), c["last"] or ""]
                for c in C.consumers(hist if isinstance(hist, list) else [])]
        console.print("[bold]consumers in the legacy history[/bold]")
        console.print(data_table(["CONSUMER", "LEASES", "GPUS", "LAST"], rows))


@cutover.command("preflight")
def cutover_preflight():
    """Check whether a cutover may start now."""
    from okuro.inference import gpu_cutover as C

    problems = C.preflight(C.CutoverConfig.load())
    console.print("go" if not problems else "\n".join(f"- {p}" for p in problems))


@cutover.command("apply")
@click.option("--yes", is_flag=True, help="Really stop the legacy unit and start okuro-gpu.")
def cutover_apply(yes):
    """Preflight, snapshot, stop+disable legacy, start okuro-gpu, verify (auto switch-back)."""
    from okuro.clock import local_now
    from okuro.db.engine import okuro_home
    from okuro.inference import gpu_cutover as C

    cfg = C.CutoverConfig.load()
    problems = C.preflight(cfg)
    if problems:
        raise click.ClickException("preflight: " + "; ".join(problems))
    if not yes:
        raise click.ClickException("preflight is clean; re-run with --yes to cut over")
    snap = C.snapshot(cfg, okuro_home() / "gpu-cutover" /
                      f"baseline-{local_now().strftime('%Y%m%d-%H%M%S')}.json")
    console.print(f"baseline: {snap}")
    res = C.apply(cfg)
    click.echo(json.dumps(res, indent=2))
    if not res["ok"]:
        raise click.ClickException("cutover failed and was switched back")


@cutover.command("switch-back")
@click.option("--yes", is_flag=True, help="Really stop okuro-gpu and start the legacy unit.")
def cutover_switch_back(yes):
    """Stop okuro-gpu, re-enable + start the legacy unit, verify."""
    from okuro.inference import gpu_cutover as C

    cfg = C.CutoverConfig.load()
    if not cfg.legacy_unit or not cfg.port:
        raise click.ClickException("gpu.gaso_compat.port / legacy_unit not set")
    if not yes:
        for s in C.plan_steps(cfg)["switch_back"]:
            console.print(f"- {s}")
        raise click.ClickException("re-run with --yes to switch back")
    res = C.switch_back(cfg)
    click.echo(json.dumps(res, indent=2))
    if not res["ok"]:
        raise click.ClickException("switch-back did not verify — check the legacy unit")


@cutover.command("measure")
@click.option("--since", required=True, help="ISO time of the cutover")
@click.option("--baseline", type=click.Path(exists=True), default=None)
def cutover_measure(since, baseline):
    """Per consumer since the cutover: grants, waits, holds, end states."""
    from okuro.inference import gpu_cutover as C
    from okuro.inference.gpu_governor import Governor
    from okuro.inference.gpu_service import GpuService

    cfg = C.CutoverConfig.load()
    base = json.loads(open(baseline).read()) if baseline else None
    out = C.measure(since, standin=f"http://127.0.0.1:{cfg.port}", baseline=base,
                    governor_actions=Governor().actions(50))
    out["waits"] = GpuService().compat.waits(since)
    click.echo(json.dumps(out, indent=2, default=list))


@cutover.command("unit")
@click.option("--install", is_flag=True, help="Write it to ~/.config/systemd/user and daemon-reload.")
def cutover_unit(install):
    """Print (or --install) the okuro-gpu user unit. Never enables or starts it."""
    from okuro.inference.gpu_cutover import install_unit, unit_text

    if install:
        click.echo(json.dumps(install_unit(), indent=2))
        click.echo("not enabled, not started — `okuro gpu cutover apply --yes` starts it")
        return
    click.echo(unit_text())


@gpu.command("request-restart")
def request_restart_cmd():
    """Ask a running okuro-gpu to restart onto new code once no request waits
    (called by the auto-deploy hook; no effect when the service is not running)."""
    import subprocess

    from okuro.inference.gpu_cutover import GPU_UNIT
    from okuro.inference.gpu_service import request_restart

    from okuro.inference.gateway_host import ensure_socket

    # The gateway socket (when installed) must be listening BEFORE the restart,
    # so the new process inherits it: the deploy runs this after okuro-daemon
    # restarted, i.e. once the port the daemon used to serve is free.
    armed = ensure_socket()
    if armed:
        click.echo(armed)
    active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", GPU_UNIT]).returncode == 0
    if not active:
        click.echo(f"{GPU_UNIT} not active — nothing to restart")
        return
    click.echo(f"restart requested ({request_restart()}); the service exits when idle")


@gpu.command("restart-needed")
@click.option("--base", required=True, help="The revision the deploy started from (ORIG_HEAD).")
@click.option("--head", default="HEAD", show_default=True)
def restart_needed_cmd(base, head):
    """Does the change BASE..HEAD touch code okuro-gpu runs? Exit 0 = yes (restart
    it), 1 = no. Decided against okuro-gpu's own import record (system/gpu_reach);
    no record or an unreadable diff = yes."""
    import sys

    from okuro.system.gpu_reach import changed_paths, read_reach, restart_needed

    try:
        changed = changed_paths(base, head)
    except Exception as exc:  # noqa: BLE001 — cannot tell: restart, as before
        click.echo(f"okuro-gpu: diff {base}..{head} unreadable ({type(exc).__name__}) — restart")
        sys.exit(0)
    need, why = restart_needed(changed, read_reach())
    click.echo(f"okuro-gpu: {'restart' if need else 'unchanged'} — {why}")
    sys.exit(0 if need else 1)


# ---- runtimes (P1) --------------------------------------------------------------

def _print_runtimes(rows: list) -> None:
    out = []
    for r in rows:
        lease = r.get("lease_id") or (f"starter {r['owner_lease']}" if r.get("owner_lease") else "")
        if r.get("booked_gb") is not None:
            lease += f" {r['booked_gb']:.1f} GB"
        idle = ""
        if r.get("idle_s") is not None and r.get("state") == "running":
            idle = f"{r['idle_s'] / 60:.1f} min"
            if r.get("idle_stop_in_s") is not None:
                idle += f" (stop in {r['idle_stop_in_s'] / 60:.1f})"
        plan = ""
        if r.get("planned_gb") is not None:
            plan = f"{r['planned_gb']:.1f}"
            if r.get("plan_basis") == "learned":
                plan += f" learned (cfg {r.get('configured_gb', 0):.1f})"
        out.append([r["name"], f"{r.get('backend')}:{r.get('target') or '-'}", r.get("manage", ""),
                    r.get("state", "?"), "" if r.get("gpu") is None else str(r["gpu"]), lease.strip(),
                    plan, idle, r.get("door") or "", f"{r.get('in_flight', 0)}/{r.get('ws_open', 0)}",
                    (r.get("last_error") or r.get("config_warning") or "")[:60]])
    console.print(data_table(["RUNTIME", "BACKEND", "MANAGE", "STATE", "GPU", "LEASE", "PLAN GB", "IDLE",
                              "DOOR", "REQ/WS", "NOTE"], out))


def _control(method: str, path: str, timeout: float = 30.0):
    """Call okuro-gpu over its control socket → (status, json)."""
    import httpx

    from okuro.inference.gpu_service import control_socket_path

    sock = control_socket_path()
    if not sock.exists():
        raise click.ClickException(f"okuro-gpu is not running (no control socket at {sock})")
    with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock)), timeout=timeout) as c:
        r = c.request(method, f"http://okuro-gpu{path}")
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"error": r.text}


@gpu.group("runtime")
def runtime():
    """AI runtimes okuro starts, stops and leases (conventions.gpu.runtimes)."""


@runtime.command("list")
@click.option("--json", "as_json", is_flag=True)
def runtime_list(as_json):
    """Every runtime: state, lease, idle timer, door, requests in flight."""
    from okuro.inference.gpu_service import GpuService, control_socket_path

    rows = _control("GET", "/v1/gpu/runtimes")[1] if control_socket_path().exists() \
        else GpuService().runtime_status()
    if as_json:
        click.echo(json.dumps(rows, indent=2, default=str))
        return
    if not rows:
        console.print("[dim]no runtimes configured (conventions.gpu.runtimes)[/dim]")
        return
    _print_runtimes(rows)


@runtime.command("start")
@click.argument("name")
@click.option("--timeout", type=float, default=None,
              help="Seconds to wait for queue + start + health (default: as long as the "
                   "GPU owner may take — its patient queue wait + the start budget).")
@click.option("--priority", type=click.Choice(["interactive", "background"]), default="interactive",
              show_default=True, help="background = a scheduled job (skipped at night when user "
                                      "programs hold the GPU; exit 79).")
def runtime_start(name, timeout, priority):
    """Start NAME through okuro (lease, start, wait for health)."""
    import sys

    from okuro.inference.gpu_run import EXIT_SKIPPED

    if timeout is None:
        from okuro.inference.comfy import door_hold

        timeout = door_hold(name) or 900.0
    status, body = _control("POST", f"/v1/gpu/runtimes/{name}/start?priority={priority}",
                            timeout=timeout)
    click.echo(json.dumps(body, indent=2, default=str))
    if status != 200 and body.get("kind") == "skipped":
        sys.exit(EXIT_SKIPPED)
    if status != 200:
        raise click.ClickException(body.get("error") or f"HTTP {status}")


@runtime.command("stop")
@click.argument("name")
@click.option("--force", is_flag=True, help="Stop even with requests in flight or its starter's lease.")
def runtime_stop(name, force):
    """Stop NAME and release its lease (refused while it is busy)."""
    status, body = _control("POST", f"/v1/gpu/runtimes/{name}/stop" + ("?force=1" if force else ""),
                            timeout=180.0)
    click.echo(json.dumps(body, indent=2, default=str))
    if status != 200:
        raise click.ClickException(body.get("why") or body.get("error") or f"HTTP {status}")


@runtime.command("unload")
@click.argument("name")
@click.option("--force", is_flag=True, help="Unload even while it reports work in progress.")
def runtime_unload(name, force):
    """Unload NAME's models (its own free call); the runtime keeps running."""
    _unload("runtimes", name, force)


def _unload(kind: str, name: str, force: bool) -> None:
    status, body = _control("POST", f"/v1/gpu/{kind}/{name}/unload" + ("?force=1" if force else ""),
                            timeout=600.0)
    click.echo(json.dumps(body, indent=2, default=str))
    if status != 200:
        raise click.ClickException(body.get("why") or body.get("error") or f"HTTP {status}")


@gpu.command("peaks")
@click.option("--forget", "forget", default=None, metavar="MODEL",
              help="Drop MODEL's learned peaks (e.g. runtime:comfyui) — its configured value rules again.")
@click.option("--json", "as_json", is_flag=True)
def peaks(forget, as_json):
    """Learned VRAM peaks per model (runtimes, serving bundles, leased tools)."""
    from okuro.inference.gpu_peaks import PeakBook

    book = PeakBook()
    if forget:
        from okuro.inference.profiles import ProfileStore

        n = book.forget(forget)
        # R3 (slotline step 3a): the measured profile rows of that subject too
        rows = ProfileStore(book.db_path).forget(forget)
        click.echo(f"forgot {n} lease peak(s) of {forget} and {rows} profile row(s)")
        return
    rows = book.rows()
    if as_json:
        click.echo(json.dumps(rows, indent=2, default=str))
        return
    if not rows:
        console.print("[dim]no peaks recorded yet[/dim]")
        return
    console.print(data_table(["MODEL", "LEASES", "P95 GB", "PEAK GB"],
                             [[r["model_id"], str(r["n"]), f"{r['p95_gb']:.1f}", f"{r['peak_gb']:.1f}"]
                              for r in rows]))


# ---- serving door (P2) ------------------------------------------------------------

@gpu.group("serving")
def serving():
    """okuro's OpenAI surface for tools (conventions.gpu.serving), hosted by okuro-gpu."""


@serving.command("unload")
@click.argument("bundle")
@click.option("--force", is_flag=True, help="Stop it even with a request in flight.")
def serving_unload(bundle, force):
    """Unload the engine serving BUNDLE (a bundle id or a legacy model name)."""
    _unload("serving", bundle, force)


@serving.command("aliases")
@click.option("--legacy-url", default=None,
              help="A legacy OpenAI /v1/models URL to match against the bundles "
                   "(prints the table for gpu.serving.aliases). Without it: the active table.")
@click.option("--json", "as_json", is_flag=True)
def serving_aliases(legacy_url, as_json):
    """Legacy model name → okuro bundle id."""
    from okuro.inference.serving import bundle_source_files, match_aliases, serving_config

    if legacy_url:
        import httpx

        rows = httpx.get(legacy_url, timeout=10).json().get("data") or []
        out = match_aliases(rows, bundle_source_files())
    else:
        out = {"mapped": serving_config()["aliases"]}
    if as_json:
        click.echo(json.dumps(out, indent=2))
        return
    console.print(data_table(["LEGACY NAME", "BUNDLE"], [[k, v] for k, v in sorted(out["mapped"].items())]))
    for name, hits in (out.get("ambiguous") or {}).items():
        console.print(f"[yellow]ambiguous[/yellow] {name}: {', '.join(hits)}")
    for name in out.get("unmapped") or []:
        console.print(f"[red]unmapped[/red] {name}")


@serving.command("socket-unit")
@click.option("--install", is_flag=True,
              help="Write the unit and reload systemd. Never starts it: starting it is the activation.")
def serving_socket_unit(install):
    """The okuro-gpu-serve.socket user unit (holds the serving port across okuro-gpu restarts)."""
    import subprocess

    from okuro.inference.serving import serving_config, socket_unit_path, socket_unit_text

    cfg = serving_config()
    if not cfg["enabled"]:
        raise click.ClickException("gpu.serving.port is not configured")
    text = socket_unit_text(cfg["host"], cfg["port"])
    if not install:
        click.echo(text, nl=False)
        return
    path = socket_unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    rc = subprocess.run(["systemctl", "--user", "daemon-reload"]).returncode
    click.echo(f"wrote {path} (daemon-reload rc={rc}); start it with "
               f"`systemctl --user enable --now {path.name}`, then restart okuro-gpu")


# ---- the loopback gateway door (option C) ----------------------------------------------

@gpu.group("gateway")
def gateway_group():
    """The loopback local-model gateway (127.0.0.1:13337) — hosted by okuro-gpu
    once its socket unit is installed, by okuro-daemon otherwise."""


@gateway_group.command("socket-unit")
@click.option("--install", is_flag=True,
              help="Write the unit and reload systemd. Never starts it: the port is "
                   "okuro-daemon's until the daemon restarts on code that no longer serves it.")
def gateway_socket_unit(install):
    """The okuro-gpu-gateway.socket user unit (holds 127.0.0.1:13337 across okuro-gpu
    restarts). Installing it is what moves the gateway into okuro-gpu."""
    import subprocess

    from okuro.ai_models.edition import gpu_management_enabled, host_edition
    from okuro.inference.gateway_host import socket_unit_path, socket_unit_text
    from okuro.system.port_registry import local_gateway_port

    text = socket_unit_text(local_gateway_port())
    if not install:
        click.echo(text, nl=False)
        return
    if not gpu_management_enabled():
        raise click.ClickException(f"edition {host_edition()} has no okuro-gpu: the gateway "
                                   f"stays in okuro-daemon")
    path = socket_unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    rc = subprocess.run(["systemctl", "--user", "daemon-reload"]).returncode
    click.echo(f"wrote {path} (daemon-reload rc={rc}); `systemctl --user enable {path.name}`; "
               f"it is started by the next `okuro gpu request-restart` (the deploy) or "
               f"okuro-daemon's start, once the daemon no longer holds the port")


@gateway_group.command("where")
def gateway_where():
    """Which process serves the gateway on this install (gpu | daemon)."""
    from okuro.inference.gateway_host import gateway_host

    click.echo(gateway_host())


# ---- every GPU user under a lease (P4) ------------------------------------------------

@gpu.command("run", context_settings={"ignore_unknown_options": True,
                                      "allow_interspersed_args": False})
@click.option("--gpu", "gpu_", default="any", show_default=True,
              help="any, a GPU index, or a list best-first (0,1).")
@click.option("--vram", type=float, default=None,
              help="GB to book. Default: the learned peak of --name, else the whole GPU "
                   "(booked down to real use once the job is stable).")
@click.option("--name", default=None, help="Job name (its learned VRAM peak). Default: the script.")
@click.option("--wait", "wait_s", type=float, default=7200.0, show_default=True,
              help="Seconds to wait in the GPU queue for room (a busy GPU is waited for).")
@click.option("--priority", type=click.Choice(["background", "interactive"]), default="background",
              show_default=True)
@click.option("--docker", is_flag=True,
              help="The command is `docker run|create` (labelled okuro.lease, pinned to the "
                   "granted GPU) or docker compose (reads $OKURO_LEASE_ID / $OKURO_GPU).")
@click.argument("cmd", nargs=-1, type=click.UNPROCESSED, required=True)
def run_cmd(gpu_, vram, name, wait_s, priority, docker, cmd):
    """Run CMD under an okuro GPU lease: wait for room, run it in its own unit
    (okuro-lease-<id>) with only the granted GPU visible, release on exit.

    \b
      okuro gpu run --gpu 1 --vram 8 --name upscale -- python upscale.py in/ out/
      okuro gpu run --docker -- docker run --rm --gpus all img:tag
    Exit code: the command's; 2 never fits, 69 okuro-gpu down, 75 no grant in --wait,
    79 skipped by the night rule (a background job blocked by user programs)."""
    import sys

    from okuro.inference.gpu_run import run_leased

    args = list(cmd)
    if args and args[0] == "--":
        args = args[1:]
    sys.exit(run_leased(args, name=name, gpu=gpu_, vram_gb=vram, wait_s=wait_s,
                        docker=docker, priority=priority))


@gpu.group("lease")
def lease_group():
    """Leases for a process that holds the GPU itself (a Python tool in its own
    venv calls these through subprocess; okuro code uses lease_client.GpuLease)."""


@lease_group.command("acquire")
@click.option("--name", required=True, help="Who leases (its learned VRAM peak).")
@click.option("--holder-pid", type=int, required=True,
              help="The process whose exit ends the lease (a shell passes $$, Python os.getpid()).")
@click.option("--gpu", "gpu_", default="any", show_default=True)
@click.option("--vram", type=float, default=None, help="GB (default: learned peak, else whole GPU).")
@click.option("--wait", "wait_s", type=float, default=7200.0, show_default=True)
@click.option("--priority", type=click.Choice(["background", "interactive"]), default="background",
              show_default=True)
def lease_acquire(name, holder_pid, gpu_, vram, wait_s, priority):
    """Wait for a lease; print it as JSON (lease_id, gpu_index, env).

    Exit 0 lease · 2 never fits · 69 okuro-gpu down · 75 no grant in --wait ·
    79 skipped by the night rule (JSON kind "skipped" + explain)."""
    import sys

    from okuro.inference import gpu_run
    from okuro.inference import lease_client as LC

    try:
        lease = LC.acquire(name, gpu=gpu_, vram_gb=vram, wait_s=wait_s, holder_pid=holder_pid,
                           ttl_s=LC.HOLDER_TTL_S, priority=priority)
    except LC.LeaseNeverFits as exc:
        click.echo(json.dumps({"error": str(exc), "kind": "never_fits"}))
        sys.exit(gpu_run.EXIT_NEVER_FITS)
    except LC.LeaseSkipped as exc:
        click.echo(json.dumps({"error": str(exc), "kind": "skipped", "explain": exc.explain},
                              default=str))
        sys.exit(gpu_run.EXIT_SKIPPED)
    except LC.OwnerUnavailable as exc:
        click.echo(json.dumps({"error": str(exc), "kind": "unavailable"}))
        sys.exit(gpu_run.EXIT_UNAVAILABLE)
    except LC.LeaseTimeout as exc:
        click.echo(json.dumps({"error": str(exc), "kind": "timeout"}))
        sys.exit(gpu_run.EXIT_TIMEOUT)
    env = LC.lease_env(lease, base={})
    click.echo(json.dumps({k: lease.get(k) for k in ("lease_id", "gpu_index", "gpus", "vram_gb",
                                                      "model_id", "holder_pid", "booking")}
                          | {"env": env}, default=str))


@lease_group.command("release")
@click.argument("lease_id")
def lease_release(lease_id):
    """Release LEASE_ID (exit 1 when it was already gone)."""
    import sys

    from okuro.inference import lease_client as LC

    ok = LC.release(lease_id)
    click.echo(json.dumps({"lease_id": lease_id, "released": ok}))
    sys.exit(0 if ok else 1)


# ---- the invariant guard (slotline P1) ---------------------------------------------------

from .cmd_gpu_guard import guard as _guard  # noqa: E402 — registered last, its own module

gpu.add_command(_guard)
