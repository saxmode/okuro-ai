# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro models — registry + catalog search + acquisition.
# index:
#   imports
#   def models (group, lists when bare)
#   def _render_list
#   def models_search
#   def models_pull  (P6: store-aware, --dry-run, --store, --to, --file)
#   def models_adopt (a model already on disk -> servable bundle)
#   def models_probe_sources (live 1-byte proof of every source's download)
#   def models_inventory
#   def models_rederive_family  (repair: image family from the weights)
#   def models_modes / models_classify_installed   (D2b installed modes)
#   def models_chains                               (D4 chains a discovery unlocks)
#   def models_swap (group: propose/list/show/tick/apply/reject)
#   def models_parked (group: list / need / bring-back — parked models)
# AGENT_HEADER_END -->
"""okuro models — list local/subscription models, search the OSS catalog, and
pull a model into the bundle store."""

import click

from .output import console, data_table, fail, kv_table, ok, warn
from okuro.ai_models.licensing import DISCLAIMER, READING


@click.group(invoke_without_command=True)
@click.option("--loaded", is_flag=True, help="Show only currently loaded models.")
@click.option("--scan", is_flag=True, help="Re-scan model directories.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
@click.pass_context
def models(ctx, loaded, scan, as_json):
    """List available AI models (bundles + local + subscription).

    Subcommands: `search` the OSS catalog, `pull` a model into the store,
    `adopt` a model already on disk.
    """
    if ctx.invoked_subcommand is not None:
        return
    _render_list(loaded, scan, as_json)


def _render_list(loaded, scan, as_json):
    from okuro.ai_models import list_models, scan_models

    result = scan_models() if scan else list_models()
    if loaded:
        result = [m for m in result if m.get("loaded")]

    if as_json:
        import json

        console.print(json.dumps(result, indent=2, default=str))
        return

    if not result:
        console.print("[dim]No models found[/dim]")
        return

    rows = []
    for m in result:
        rows.append([
            m.get("name", "?"),
            m.get("source", "?"),
            str(m.get("parameters") or m.get("params") or "?"),
            m.get("quantization", "") or "",
            "•" if m.get("loaded") else "",
        ])
    console.print(data_table(["NAME", "SOURCE", "PARAMS", "QUANT", "LOADED"], rows))


@models.command("name")
@click.argument("raw", nargs=-1, required=True)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON (label, size, tags).")
def models_name(raw, as_json):
    """A model's name as a person reads it — NAME VERSION (SIZE).

    okuro's one model-name humanizer, for any id, file or display name:
    `okuro models name text.gemma-4-12b-it-heretic-gguf.q4-k-m` -> Gemma 4 (12B).
    One line per name; other okuro modules call this instead of naming models
    their own way."""
    import json

    from okuro.ai_models.model_names import parse

    rows = [parse(r) for r in raw]
    if as_json:
        click.echo(json.dumps(rows if len(rows) > 1 else rows[0], ensure_ascii=False))
        return
    for r in rows:
        click.echo(r["label"])


@models.command("search")
@click.argument("query")
@click.option("--modality", default="text",
              help="text | image | audio | embedding | video (default: text).")
@click.option("--limit", default=10, help="Max results to fetch per source.")
@click.option("--sort", default="popular", type=click.Choice(["popular", "new"]),
              help="popular = most-downloaded (default); new = recently published.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_search(query, modality, limit, sort, as_json):
    """Search the OSS catalog (HuggingFace + Civitai), ranked for THIS box."""
    from okuro.ai_models import discover, rank
    from okuro.capability import capabilities

    entries = discover(query, modality=modality, limit=limit, sort=sort)
    detection = capabilities()
    ranked = rank(entries, detection, modality=modality)

    if as_json:
        import json

        console.print(json.dumps([e.to_dict() for e in ranked], indent=2, default=str))
        return

    if not ranked:
        console.print(f"[dim]No runnable {modality} models found for '{query}'.[/dim]")
        return

    rows = []
    for e in ranked:
        best = e.best_runnable_format
        rows.append([
            e.catalog_id,
            e.display_name,
            f"{e.min_vram_gb:.0f}GB" if best else "?",
            str(e.quality_signals.get("downloads", 0)),
            "likely" if e.license.get("commercial_use") else "unclear",
            "•" if e.gated else "",
        ])
    console.print(data_table(
        ["CATALOG_ID", "NAME", "VRAM", "DOWNLOADS", "COMMERCIAL (okuro's reading)", "GATED"],
        rows))
    console.print(f"[dim]{DISCLAIMER}[/dim]")


@models.command("pull")
@click.argument("catalog_id")
@click.option("--store", default=None,
              help="Which declared store to pull into (e.g. nvme, raid). "
                   "Default: the first HOT store.")
@click.option("--to", "to_rel", default=None,
              help="Destination RELATIVE to the store root, overriding the "
                   "modality bucket.")
@click.option("--file", "only_file", default=None,
              help="Exact filename or glob to fetch — the answer to a repo "
                   "that ships 27 quants (e.g. '*Q4_K_M*').")
@click.option("--kind", default=None,
              help="The runtime model folder the file belongs in (a ComfyUI "
                   "model folder, e.g. diffusion_models, loras) when its path "
                   "and its source do not say.")
@click.option("--dry-run", "dry_run", is_flag=True,
              help="Destination, headroom and the file list. Downloads nothing.")
@click.option("--bundle", "as_bundle", is_flag=True,
              help="Pull into okuro's own bundle store instead of a model "
                   "store (the pre-P6 behaviour).")
@click.option("--force", is_flag=True, help="Proceed despite a VRAM-fit warning.")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_pull(catalog_id, store, to_rel, only_file, kind, dry_run, as_bundle,
                force, yes, as_json):
    """Download a model into a declared store (e.g. Qwen/Qwen3-8B-GGUF).

    Accepts a bare HuggingFace repo id, ``huggingface:Org/Name`` or
    ``civitai:<id>``. The destination is the first HOT store plus the bucket
    the model's modality belongs in, and a headroom shortfall WARNS with the
    numbers rather than refusing — there is no headroom floor.

    With no store declared (or ``--bundle``) this falls back to okuro's own
    bundle store, which is what it did before P6.
    """
    from okuro.ai_models import acquire
    from okuro.ai_models.acquire import AcquisitionError

    stores_declared = bool(acquire.pick_store()[0])
    if as_bundle or not stores_declared:
        if not stores_declared and not as_bundle:
            warn("no model stores declared — falling back to the bundle store. "
                 "Set conventions.ai_models.model_stores to pull into a store.")
        _pull_into_bundle_store(catalog_id, force, yes)
        return

    try:
        res = acquire.pull_model(catalog_id, store=store, to=to_rel,
                                 file=only_file, kind=kind, dry_run=True)
    except AcquisitionError as exc:
        fail(str(exc))
        return

    if as_json and dry_run:
        import json

        click.echo(json.dumps(res, indent=2, default=str))
        return

    if not res.get("ok"):
        fail(res.get("reason") or "could not plan this pull")
        return

    _render_pull_plan(res)

    if dry_run:
        return
    if not yes and not click.confirm("Download now?", default=True):
        return

    try:
        res = acquire.pull_model(catalog_id, store=store, to=to_rel,
                                 file=only_file, kind=kind, dry_run=False)
    except AcquisitionError as exc:
        fail(str(exc))
        return

    if as_json:
        import json

        click.echo(json.dumps(res, indent=2, default=str))
        return
    _render_pull_result(res)


@models.command("store")
@click.argument("target", required=False)
@click.option("--move", is_flag=True,
              help="Move okuro's models and the model folders its downloads put in the "
                   "store you leave (one transaction; nothing changes if it fails).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_store(target, move, as_json):
    """Show, or set, where NEW models land (the model store).

    Without TARGET, prints the store new pulls land in, its path and free
    space, then every declared store. With TARGET (a declared store's name,
    or an absolute folder — a new folder is declared as a store), writes
    ``conventions.ai_models.pull_store`` to config.yaml. okuro's own models
    (its bundle store) follow the store, in <store>/okuro/bundles; --move
    brings them, and the model folders okuro downloaded into the store you
    leave, as one transaction (any failure undoes it). Runs in the
    foreground; files okuro did not download stay.
    """
    from okuro.ai_models import model_store as ms

    def _gb(b):
        return "?" if b is None else f"{b / 1e9:,.0f} GB free"

    if target:
        try:
            res = ms.set_store(target, move=move)
        except ValueError as e:
            fail(str(e))
            raise SystemExit(1)
        if as_json:
            import json

            click.echo(json.dumps(res, indent=2, default=str))
            if not res.get("ok", True):
                raise SystemExit(1)
            return
        if not res.get("ok", True):
            fail(f"Nothing moved, the store is unchanged: {res['error']}")
            for n in res["not_moved"]:
                console.print(f"[dim]  {n['name']}: {n['why']}[/dim]")
            raise SystemExit(1)
        ok(f"New models now land in {res['store']} ({res['path']})")
        if res["declared"]:
            console.print(f"[dim]declared {res['path']} as store {res['declared']['name']} "
                          f"(tier hot)[/dim]")
        console.print(f"[dim]okuro's own models: {res['bundles_root']}[/dim]")
        if res["moved"]:
            console.print(f"[dim]moved {len(res['moved'])} item(s) from "
                          f"{res['previous_bundles_root']}[/dim]")
        for f in res.get("moved_files") or []:
            console.print(f"[dim]moved model folder {f['from']} → {f['to']}[/dim]")
        for n in res["not_moved"]:
            console.print(f"[yellow]not moved {n['name']}: {n['why']}[/yellow]")
        for w in res["warnings"]:
            console.print(f"[yellow]{w}[/yellow]")
        if res["left_behind"]:
            console.print(
                f"[dim]{len(res['left_behind'])} okuro model item(s) still in "
                f"{res['previous_bundles_root']} — not used from here; re-run with --move "
                f"to bring them[/dim]")
        if res["bundles_pinned"]:
            console.print(f"[yellow]{res['bundles_pinned']} holds okuro's own models in "
                          f"place — they do not follow the store[/yellow]")
        if res["env_override"]:
            console.print(f"[yellow]{ms.ENV_KEY}={res['env_override']} is set and wins "
                          f"over config.yaml[/yellow]")
        return
    loc = ms.location()
    if as_json:
        import json

        click.echo(json.dumps(loc, indent=2, default=str))
        return
    cur = loc["current"]
    if cur is None:
        fail(loc["why"])
        return
    click.echo(f"{cur['path']}")
    console.print(f"[dim]{cur['name']} · {_gb(cur['free_bytes'])} · {loc['why']}[/dim]")
    console.print(data_table(["store", "path", "tier", "free", "ComfyUI folders", ""],
               [[c["name"], c["path"], c["tier"], _gb(c["free_bytes"]),
                 str(c["runtime_dirs"]), "in use" if c["in_use"] else ""]
                for c in loc["candidates"]]))
    left = (loc.get("bundles") or {}).get("leftovers") or []
    if left:
        stores = ", ".join(sorted({str(r["store"]) for r in left}))
        console.print(f"[yellow]{len(left)} model(s) still in the old store ({stores}) — "
                      f"`okuro models store {cur['name']} --move` moves them[/yellow]")


@models.command("adopt")
@click.argument("target", required=False)
@click.option("--components", "components", multiple=True, metavar="ROLE=PATH",
              help="A multi-file model by role, one per file (repeat): "
                   "unet_high=/path/a.safetensors text_encoder=/path/b.safetensors … "
                   "Needs --id and --capability; no TARGET.")
@click.option("--id", "bundle_id", default=None, help="Bundle id for --components.")
@click.option("--capability", default=None, help="Capability for --components (e.g. video).")
@click.option("--family", default=None, help="Lineage family label for --components (optional).")
@click.option("--dry-run", "dry_run", is_flag=True,
              help="With --components: show the bundle that would be written; write nothing.")
@click.option("--source", default=None,
              help="Catalog id the files came from (e.g. huggingface:Org/Name). "
                   "Default: the discovery row a pull of this path came from.")
@click.option("--no-queue", "no_queue", is_flag=True,
              help="Write the bundle but do not queue its test (run it later, one at a time).")
@click.option("--mine", is_flag=True,
              help="Your own model (e.g. a checkpoint you downloaded): Make offers it by "
                   "name, it is never Quick / Best.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_adopt(target, components, bundle_id, capability, family, dry_run, source,
                 no_queue, mine, as_json):
    """Make a model already on disk servable (path or store unit id).

    Writes the same bundle a pull writes — weights SYMLINKED, never copied,
    plus the serving recipe (upstream chat template, MTP flag). A picture
    model's family is read from its weights; one shipped as the denoiser
    alone borrows the encoders + VAE of a tested engine of its family.
    Re-running updates the bundle in place.
    """
    from okuro.ai_models import acquire

    if components:
        _adopt_components(components, bundle_id, capability, family, dry_run,
                          no_queue, as_json)
        return
    if not target:
        fail("give a TARGET path, or --components ROLE=PATH … with --id and --capability")
        return
    res = acquire.adopt_path(target, source=source, queue=not no_queue, own=mine)
    if as_json:
        import json

        click.echo(json.dumps(res, indent=2, default=str))
        return
    if not res.get("ok"):
        fail(res.get("reason") or "could not adopt this path")
        return
    for w in res.get("warnings") or []:
        warn(w)
    console.print(f"[dim]entry from {res.get('entry_from')}:[/dim] "
                  f"{res.get('catalog_id')}")
    if res.get("companions"):
        c = res["companions"]
        console.print(f"[dim]encoders + VAE from {c['from']}:[/dim] {', '.join(c['files'])}")
    b = res.get("bundle") or {}
    _render_bundle(b)
    if b.get("ok") and b.get("supports_tools") is False:
        warn("chat template cannot do tools — see prompting.chat_template.repair "
             "in bundle.json, or pass --source")


def _adopt_components(components, bundle_id, capability, family, dry_run, no_queue,
                      as_json) -> None:
    """``okuro models adopt --components role=path …`` (one multi-file model)."""
    from okuro.ai_models import acquire

    comps: dict[str, str] = {}
    for item in components:
        role, sep, path = str(item).partition("=")
        if not sep or not role.strip() or not path.strip():
            fail(f"--components takes ROLE=PATH, got {item!r}")
            return
        if role.strip() in comps:
            fail(f"role {role.strip()!r} given twice")
            return
        comps[role.strip()] = path.strip()
    if not (bundle_id and capability):
        fail("--components needs --id and --capability")
        return
    res = acquire.adopt_components(comps, bundle_id=bundle_id, capability=capability,
                                   family=family, dry_run=dry_run, queue=not no_queue)
    if as_json:
        import json

        click.echo(json.dumps(res, indent=2, default=str))
        return
    rows = [[f["role"], f["name"], f"{f['size_bytes'] / 1024**3:,.2f}", f["src"]]
            for f in res.get("files") or []]
    if rows:
        console.print(data_table(["ROLE", "FILE", "GB", "FROM"], rows))
    if not res.get("ok"):
        fail(res.get("reason") or "could not adopt these components")
        return
    if dry_run:
        ok(f"dry run — would {'update' if res.get('exists') else 'write'} "
           f"{res['path']} (symlinks only, nothing copied); nothing written")
        return
    _render_bundle(res.get("bundle"))


def _render_pull_plan(res: dict) -> None:
    """Destination, headroom and the file list — the dry-run body."""
    d = res["destination"]
    f = res["files"]
    console.print(
        f"[bold]{res.get('display_name')}[/bold] "
        f"({res.get('format') or '?'}{'/' + res['quant'] if res.get('quant') else ''})")
    console.print(kv_table([
        ("destination", d["path"]),
        ("store", f"{d['store']} ({d['tier']})"),
        ("why", d["why"]),
        ("files", f"{len(f['files'])} file(s)"
                  + (f", {f['total_gb']} GB" if f.get("total_gb") else
                     ", size not published")),
        ("selection", f["why"]),
    ]))
    for row in f["files"][:20]:
        size = row.get("size_bytes")
        console.print(f"  [dim]{(str(round(size / 1024**3, 2)) + ' GB') if size else '     ?'}[/dim]  {row['name']}")
    if len(f["files"]) > 20:
        console.print(f"  [dim]… {len(f['files']) - 20} more[/dim]")

    h = res["headroom"]
    (warn if h["warn"] or not h["size_known"] else ok)(h["text"])


def _render_pull_result(res: dict) -> None:
    """What landed, what okuro now knows about it, and where to see it."""
    if not res.get("ok"):
        fail(res.get("reason")
             or (res.get("registration") or {}).get("reason")
             or "the pull did not complete")
        return
    d = res["destination"]
    ok(f"pulled {res.get('display_name')} → {d['path']} "
       f"({res.get('downloaded_gb')} GB)")
    rows = []
    for u in res.get("units") or []:
        best = (u.get("best_fit") or {})
        rows.append([u["unit_id"], f"{u.get('size_gb', 0):,.1f}",
                     u.get("family") or "-", u.get("quant") or "-",
                     f"{best.get('mode', '-')}"
                     + (f" · {best['gpu']}" if best.get("gpu") else "")])
    if rows:
        console.print(data_table(["UNIT", "GB", "FAMILY", "QUANT",
                                  "BEST PLACEMENT"], rows))
    if res.get("discovery_marked_installed"):
        console.print("[dim]discovery row marked installed[/dim]")
    _render_bundle(res.get("bundle"))
    for r in res.get("results") or []:
        console.print(f"[dim]see results ({r['label']}):[/dim] {r['url']}")


def _render_bundle(b) -> None:
    """The servable bundle a pull / adopt wrote — or why there is none."""
    if not b:
        return
    if not b.get("ok"):
        warn(f"not servable yet: {b.get('reason') or 'no bundle written'}")
        return
    args = " ".join(f"--{k}" + ("" if v is True else f" {v}")
                    for k, v in (b.get("engine_args") or {}).items()
                    if v is not False and v is not None)
    ok(f"servable bundle {b['id']} → {b['path']}")
    if args:
        console.print(f"[dim]engine args:[/dim] {args}")
    if b.get("activation") == "pending":
        console.print(f"[dim]activation queued — the daemon runs it when a GPU is free; "
                      f"`okuro models activate {b['id']}` runs it now[/dim]")


def _pull_into_bundle_store(catalog_id, force, yes) -> None:
    """The pre-P6 path: acquire into okuro's own bundle store."""
    from okuro.ai_models import pull
    from okuro.ai_models.acquire import AcquisitionError, plan
    from okuro.ai_models.discovery import resolve_entry
    from okuro.capability import capabilities

    entry = resolve_entry(catalog_id)
    if entry is None:
        fail(f"Could not resolve '{catalog_id}'. Use '<source>:<ref>' or an HF repo id.")
        return

    try:
        acq = plan(entry)
    except AcquisitionError as exc:
        fail(str(exc))
        return

    console.print(
        f"[bold]{entry.display_name}[/bold] → bundle [cyan]{acq.bundle_id}[/cyan] "
        f"(~{acq.est_size_gb:.1f} GB, {acq.variant.format})"
    )
    if not yes and not click.confirm("Download now?", default=True):
        return

    try:
        bundle = pull(entry, detection=capabilities(), allow_oversize=force)
    except AcquisitionError as exc:
        fail(str(exc))
        return

    ok(f"Pulled {bundle.id} ({bundle.size_gb:.1f} GB) → {bundle.path}")


@models.command("suggest")
@click.option("--modality", default="text", help="text | image | audio | ... (default: text).")
@click.option("-k", "k", default=5, help="How many top fit models to research.")
@click.option("--no-publish", is_flag=True, help="Research + print only; don't file signals.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_suggest(modality, k, no_publish, as_json):
    """Research box-fit OSS models against your goals and file them as suggestions."""
    from okuro.ai_models.suggest import suggest_models, publish, _profile_goals
    from okuro.ai_models.edition import detect_edition, effective_detection, local_inference_enabled
    from okuro.capability import capabilities

    detection = capabilities()
    if not local_inference_enabled(detection):
        fail(f"Local inference is off on okuro-{detect_edition(detection)} (no local GPU). "
             f"Model suggestions need okuro-advanced or okuro-pro.")
        return

    sugs = suggest_models(effective_detection(detection), _profile_goals(), modality=modality, k=k)

    if as_json:
        import json

        console.print(json.dumps([s.to_evidence() for s in sugs], indent=2))
    else:
        rows = [[s.display_name[:36], f"{s.min_vram_gb:.0f}GB", s.fit_gpu,
                 "LLM" if s.researched else "auto", s.rationale[:60]] for s in sugs]
        console.print(data_table(["NAME", "VRAM", "FITS", "SRC", "WHY"], rows))

    if no_publish:
        return
    created = publish(sugs)
    ok(f"Filed {len(created)} new suggestion(s) → signals (Now page / inbox / digest)")


@models.command("gpu")
def models_gpu():
    """Show GPU tenants — okuro's leased models (phase, requests in flight), external
    holders (tm-inference / comfyui / ollama), and the queue waiting for each GPU."""
    from okuro.inference.broker import Broker

    report = Broker().tenants_report()
    if not report:
        console.print("[dim]No GPUs detected.[/dim]")
        return
    for idx, g in report.items():
        free = g["smi_free_gb"]
        console.print(
            f"[bold]GPU {idx}[/bold]  total {g['total_gb']:.0f}GB · "
            f"free {free:.1f}GB" if free is not None else f"[bold]GPU {idx}[/bold]  total {g['total_gb']:.0f}GB"
        )
        for lease in g["okuro_leases"]:
            state = lease.get("phase", "ready")
            if lease.get("in_flight"):
                state += f", {lease['in_flight']} in flight"
            elif lease.get("evictable"):
                state += ", idle — evictable"
            console.print(f"  [green]okuro[/green]  {lease['model_id']} "
                          f"({lease['tier']}, {lease['vram_gb']:.1f}GB, {state})")
        for ext in g["external"]:
            console.print(f"  [yellow]{ext['tenant']}[/yellow]  {ext['name']} "
                          f"pid={ext['pid']} ({ext['used_mb']}MB)")
        if not g["okuro_leases"] and not g["external"]:
            console.print("  [dim]idle[/dim]")
        for w in g.get("queue", []):
            console.print(f"  [cyan]queue #{w['position']}[/cyan]  {w['model_id']} "
                          f"({w['priority']}, {w['caller'] or '?'}, waiting {w['waited_s']:.0f}s)"
                          + (f" — {w['reason']}" if w.get("reason") else ""))


def _print_wait():
    """on_wait callback: print the queue status once per change of reason."""
    seen = {"reason": None}

    def show(status: dict) -> None:
        reason = status.get("reason")
        if reason != seen["reason"]:
            seen["reason"] = reason
            console.print(f"[dim]waiting for the GPU ({status.get('waited_s', 0):.0f}s): "
                          f"{reason}[/dim]")

    return show


@models.command("probe")
@click.argument("bundle_id")
@click.option("--gpu", "gpu_index", default=0, help="GPU index to probe on (default 0).")
@click.option("--ctx", "ctx", default=None, type=int, help="Context length to verify (default: bundle's).")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
def models_probe(bundle_id, gpu_index, ctx, yes):
    """Load-probe a bundle: actually run it, MEASURE VRAM, stamp qualification.

    Manual only — this spawns an engine and uses GPU/VRAM on this box. okuro
    never probes automatically (the analytic KV-aware estimate is the default
    fit signal; this is the measured confirmation, on demand).
    """
    from okuro.ai_models.bundle import bundles_root, load_bundle, write_bundle
    from okuro.ai_models.edition import detect_edition, local_inference_enabled
    from okuro.capability import capabilities

    detection = capabilities()
    if not local_inference_enabled(detection):
        fail(f"Local inference is off on okuro-{detect_edition(detection)} (no local GPU).")
        return

    bundle = load_bundle(bundles_root() / bundle_id)
    if bundle is None:
        fail(f"Unknown bundle: {bundle_id}")
        return

    target = ctx or bundle.context_length or 8192
    console.print(
        f"[bold]{bundle.id}[/bold] — will load on GPU {gpu_index} @ {target} ctx "
        f"(analytic estimate [cyan]{bundle.vram_gb:.1f}GB[/cyan]) and measure real VRAM."
    )
    if not yes and not click.confirm("Run the load-probe now? (uses GPU)", default=False):
        return

    from okuro.inference.activation import ACTIVATION_WAIT_S
    from okuro.inference.broker import INTERACTIVE
    from okuro.inference.probe import probe_bundle

    # Through the lease cycle like every load: waits its turn on that GPU.
    res = probe_bundle(bundle, gpu_index=gpu_index, context_length=target,
                       priority=INTERACTIVE, wait_s=ACTIVATION_WAIT_S, on_wait=_print_wait())
    if res.get("serving_ready"):
        write_bundle(bundle)  # persist the qualification scorecard
        ok(f"serving-ready ✓  measured {res['measured_vram_gb']}GB @ {res['max_context_verified']} ctx "
           f"(latency {res['latency_s']}s) — qualification saved")
    else:
        fail(f"probe failed: {res.get('error')}")


@models.command("probe-sources")
@click.option("--ref", "refs", multiple=True,
              help="A model reference to probe (<source>:<repo>[:<file>]); repeatable. "
                   "Default: one popular file per registered source, picked by the source.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_probe_sources(refs, as_json):
    """Prove every model source's DOWNLOAD works, live, without downloading.

    Each reference goes the way a pull goes (reference -> entry -> the file
    list -> the picked file) and ONE byte of the file is read through the
    download's own request (Range 0-0: okuro's User-Agent, the source's token
    from the keyring by name, its redirects). Exits 1 when any source fails.
    """
    import json

    from okuro.ai_models import sources as S

    results = ([S.probe(ref=r) for r in refs] if refs
               else [S.probe(source=name) for name in S.names()])
    if as_json:
        console.print(json.dumps(results, indent=2, default=str))
    else:
        rows = []
        for r in results:
            chain = " -> ".join(f"{h.get('host')} {h.get('status')}" for h in r.get("hops") or [])
            rows.append([r.get("source", "?"), "ok" if r.get("ok") else "FAIL",
                         chain or "-", (r.get("file") or r.get("ref") or "")[:60],
                         "" if r.get("ok") else (r.get("reason") or "")[:120]])
        console.print(data_table(["SOURCE", "DOWNLOAD", "HOPS", "FILE", "WHY"], rows))
        for r in results:
            for w in r.get("warnings") or []:
                warn(f"{r.get('source', '?')}: {w}")
    if not all(r.get("ok") for r in results):
        raise SystemExit(1)


@models.command("abilities")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_abilities(as_json):
    """What this computer can do: eight abilities, one state each."""
    import json

    from okuro.ai_models.abilities import ability_map

    m = ability_map()
    if as_json:
        click.echo(json.dumps(m, indent=2, default=str))
        return
    for a in m["abilities"]:
        extra = a.get("message") or a.get("stage") or ""
        console.print(f"[bold]{a['name']:<8}[/bold] {a['label']:<14} [dim]{extra}[/dim]")
        if a.get("notice"):
            warn(f"  {a['notice']['text']}")
        for e in a["details"]["engines"]:
            console.print(f"  [dim]{e['status']:<11} {e['id']}[/dim]")


@models.command("space")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_space(as_json):
    """Disk space by ability, and what removing each engine would free (ranked)."""
    import json

    from okuro.ai_models.ability_page import overview

    o = overview(with_best=False)
    if as_json:
        click.echo(json.dumps({"space": o["space"], "cleanup": o["cleanup"]},
                              indent=2, default=str))
        return
    for d in o["space"]["disks"]:
        parts = " · ".join(f"{a['name']} {a['gb']:.0f} GB" for a in d["abilities"])
        console.print(f"[bold]{d['mount']}[/bold] {parts} · other {d['other_gb']} GB "
                      f"· {d['free_gb']} GB free")
    console.print("[bold]What can go[/bold]")
    for r in o["cleanup"]["items"]:
        console.print(f"  {r['frees_gb']:>6.1f} GB  {r['engine']}  [dim]{r['cost']} "
                      f"{r['uses'] or ''}[/dim]")
    console.print(f"[dim]{o['cleanup']['kept_gb']} GB were on this computer before okuro "
                  "used them; okuro never deletes those.[/dim]")


@models.command("remove")
@click.argument("engine_id")
@click.option("--dry-run", "dry_run", is_flag=True, help="Show what would go, change nothing.")
@click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_remove(engine_id, dry_run, yes, as_json):
    """Remove one engine. It stays listed as "Can add again".

    Deletes only what okuro owns: its own copies, and files it downloaded that
    no other engine or tool uses. Files that were on this computer before okuro
    used them stay. Things you made are never touched.
    """
    import json

    from okuro.ai_models.space import remove_engine, removal_plan

    try:
        plan = removal_plan(engine_id)
    except KeyError:
        fail(f"no engine {engine_id!r}")
        raise SystemExit(1)
    if as_json and dry_run:
        click.echo(json.dumps(plan, indent=2))
        return
    console.print(f"frees {plan['frees_gb']} GB")
    for f in plan["delete"]:
        console.print(f"  delete {f['path']} ({f['gb']} GB)")
    for f in plan["keep"]:
        console.print(f"  keep   {f['path']} ({f['gb']} GB) — {f['why']}")
    if dry_run:
        return
    if not yes and not click.confirm("Remove this engine?", default=False):
        return
    res = remove_engine(engine_id, confirm=True)
    if as_json:
        click.echo(json.dumps(res, indent=2, default=str))
    else:
        ok(f"removed {engine_id}; freed {res['frees_gb']} GB")


@models.command("backfill-added")
@click.option("--dry-run", "dry_run", is_flag=True, help="Show the dates, write nothing.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_backfill_added(dry_run, as_json):
    """Give bundles made before "added on" existed their best estimate.

    Only bundles without a date are touched; each is labelled with the
    evidence it came from (estimate:weights-mtime / estimate:bundle-dir-ctime).
    """
    import json

    from okuro.ai_models.bundle import backfill_pulled_at

    rows = backfill_pulled_at(dry_run=dry_run)
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        ok("every bundle already has a date")
    for r in rows:
        console.print(f"{r['id']}: {r['pulled_at']} ({r['basis']})"
                      + ("" if r["written"] else " [dim]not written[/dim]"))


@models.command("rederive-family")
@click.option("--dry-run", "dry_run", is_flag=True, help="Show the changes, write nothing.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_rederive_family(dry_run, as_json):
    """Re-read each image bundle's family from its weights with today's rules.

    Only families the weights decided are touched; a model no rule recognises
    becomes unknown (never a default family).
    """
    import json

    from okuro.ai_models.ingest import rederive_image_families

    rows = rederive_image_families(dry_run=dry_run)
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        ok("every image bundle's family already matches its weights")
    for r in rows:
        if r.get("error"):
            warn(f"{r['id']}: {r['error']}")
            continue
        console.print(f"{r['id']}: {r['before']} -> {r['after']}"
                      + ("" if r["written"] else " [dim]not written[/dim]"))


@models.command("queue-untested")
@click.option("--capability", "caps", multiple=True,
              help="Only these kinds (llm, vlm, image, video, tts). Repeatable.")
@click.option("--dry-run", "dry_run", is_flag=True, help="List them, queue nothing.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_queue_untested(caps, dry_run, as_json):
    """Queue every never-tested engine for its test (the daemon runs them one at a time).

    Explicit on purpose: each test is a GPU load. Complete bundles only —
    a half bundle is named by `okuro models abilities`, not queued.
    """
    import json

    from okuro.ai_models.bundle import activation_state_of, scan_bundles, write_bundle
    from okuro.ai_models.completeness import missing_parts
    from okuro.inference.activation import is_activatable, queue_activation

    rows = []
    for b in scan_bundles():
        if caps and b.capability not in caps:
            continue
        if activation_state_of(b.qualification) not in ("none", "probed"):
            continue
        if not is_activatable(b) or missing_parts(b):
            continue
        queued = False
        if not dry_run and queue_activation(b, reason="never tested — queued by hand"):
            write_bundle(b, root=b.path.parent)
            queued = True
        rows.append({"id": b.id, "capability": b.capability, "queued": queued})
    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        ok("no untested engines")
    for r in rows:
        console.print(f"{r['id']} ({r['capability']})"
                      + (" queued" if r["queued"] else " [dim]not queued[/dim]"))


@models.command("test-voice")
@click.option("--engine", "engines", multiple=True, help="Only these TTS engines.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_test_voice(engines, as_json):
    """Test Speak + Listen together: each voice engine speaks, the recogniser listens."""
    import json

    from okuro.inference.voice_qualify import qualify_builtin_voice

    res = qualify_builtin_voice(engines=list(engines) or None)
    if as_json:
        click.echo(json.dumps(res, indent=2))
        return
    for eid, st in res.items():
        (ok if st.get("ok") else fail)(
            f"{eid}: {'passed' if st.get('ok') else st.get('error')}"
            + (f" — rtf {st['rtf']}" if st.get("rtf") else ""))


@models.command("activate")
@click.argument("bundle_id", required=False)
@click.option("--pending", "run_pending", is_flag=True,
              help="Run the activation queue now (every bundle stamped pending), one at a time.")
@click.option("--retry-gpus", is_flag=True,
              help="Also try GPUs where this bundle's engine failed to start before.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_activate(bundle_id, run_pending, retry_gpus, as_json):
    """Activate a bundle: start it, prove chat (+ tools), measure, stop, stamp.

    Plans the serving context + placements for the servable GPUs its engine
    can run on, waits its turn in the GPU queue (background priority), falls
    back to the next placement when the engine cannot start on one, and never
    leaves an engine running. One bundle at a time — there is no bulk
    activation: downloads and adopts queue a bundle automatically and the
    daemon task ``local-model-activation`` works the queue.
    """
    import json

    from okuro.inference import activation as act

    if not bundle_id and not run_pending:
        fail("name a bundle, or pass --pending")
        return

    if bundle_id:
        results = {bundle_id: act.activate_bundle(bundle_id, retry_failed_gpus=retry_gpus,
                                                  on_wait=None if as_json else _print_wait())}
    else:
        summary = act.run_pending_activations()
        results = summary.get("results") or {}
        if not results:
            ok(f"nothing to activate ({summary.get('skipped') or 'queue empty'})")
            return
        from okuro.ai_models.bundle import bundles_root, load_bundle

        stamped = {}
        for bid in results:
            b = load_bundle(bundles_root() / bid)
            stamped[bid] = {"bundle_id": bid, **((b.qualification if b else None) or {})}
        results = stamped

    if as_json:
        click.echo(json.dumps(results, indent=2, default=str))
        return
    for bid, q in results.items():
        _render_activation(bid, q)


@models.command("decide-enable")
@click.argument("bundle_id")
@click.option("--protocol", default=None,
              help="Decision protocol (default: recognised from the bundle's source repo).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_decide_enable(bundle_id, protocol, as_json):
    """Make an installed text bundle a DECISION model (bridge decide mode).

    Sets capability ``decide`` — no chat tier routes to it any more — records
    the protocol the family was trained on, and clears the activation: the
    first /v1/decide (or ``okuro models activate``) proves it with decision
    probes under a GPU lease.
    """
    import json

    from okuro.inference.decide import PROTOCOLS, enable_bundle

    res = enable_bundle(bundle_id, protocol=protocol)
    if as_json:
        click.echo(json.dumps(res, indent=2))
        return
    if res.get("ok"):
        ok(f"{bundle_id} is a decision model (protocol {res['protocol']})")
    else:
        fail(res.get("error") or "failed")
        console.print(f"  [dim]known protocols: {', '.join(PROTOCOLS)}[/dim]")


def _render_activation(bundle_id: str, q: dict) -> None:
    """One bundle's activation stamp."""
    state = q.get("state") or ("activated" if q.get("activated") else None)
    if q.get("activated"):
        ok(f"{bundle_id} activated")
    elif state == "pending":
        warn(f"{bundle_id} pending — {q.get('reason')}")
    else:
        fail(f"{bundle_id} not activated — {q.get('error') or q.get('reason')}")
    mtp = q.get("mtp") or {}
    rows = [
        ("gpu", q.get("gpu")),
        ("serving ctx", q.get("serving_ctx")),
        ("measured VRAM", f"{q['measured_vram_gb']} GB" if q.get("measured_vram_gb") is not None else None),
        ("tok/s", q.get("tok_s")),
        ("tools", {True: "round trip OK", False: "FAILED", None: "not claimed"}.get(q.get("tools_ok"))),
        ("MTP acceptance", mtp.get("acceptance") if mtp else None),
        ("decision probe ms", (q.get("decide") or {}).get("probe_ms")),
        ("at", q.get("at")),
    ]
    console.print(kv_table([(k, str(v)) for k, v in rows if v is not None]))
    for gpu, res in sorted((q.get("gpu_results") or {}).items()):
        if not res.get("ok"):
            console.print(f"  [dim]gpu{gpu}: {res.get('kind')} — {res.get('error')}[/dim]")


@models.command("inventory")
@click.option("--store", default=None, help="Only this configured store (e.g. nvme, raid).")
@click.option("--format", "fmt", default=None,
              help="Only this weights format: gguf|safetensors|bin|pth|onnx|ckpt|other|mixed.")
@click.option("--twins", "show_twins", is_flag=True,
              help="Show units that exist on more than one store.")
@click.option("--broken", "only_broken", is_flag=True,
              help="Only units whose weights are stubs, runt shards or dangling links.")
@click.option("--refresh", "refresh_mode", default=None,
              type=click.Choice(["stat", "identity"]),
              help="Re-walk the stores first. stat = dir-stat only (never opens a "
                   "file); identity = also fingerprint each unit.")
@click.option("--limit", default=40, show_default=True, help="Rows to print.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_inventory(store, fmt, show_twins, only_broken, refresh_mode, limit, as_json):
    """Inventory the host's configured model stores at unit granularity.

    Reads the cached table by default; `--refresh stat` re-walks the stores
    live and merges the deltas.
    """
    from okuro.ai_models import store_scan

    inv = store_scan.inventory(
        store=store, fmt=fmt,
        status="broken" if only_broken else None,
        refresh_mode=refresh_mode, want_twins=show_twins,
        limit=10_000 if as_json else max(limit, 1),
    )

    if as_json:
        import json

        # click.echo, not console.print: rich hard-wraps at the terminal width
        # and a wrapped path inside a JSON string is no longer parseable JSON.
        click.echo(json.dumps(inv, indent=2, default=str))
        return

    if not inv.get("configured"):
        warn(inv["reason"])
        return

    scan = inv.get("scan") or {}
    for res in scan.get("stores", []) or []:
        if res.get("skipped"):
            console.print(f"[dim]{res['store']}: {res['skipped']}[/dim]")
        elif "identified" in res:
            console.print(f"[dim]{res['store']}: fingerprinted {res['identified']} "
                          f"of {res['candidates']} unidentified unit(s)[/dim]")
        elif "units" in res:
            console.print(
                f"[dim]{res['store']}: {res['units']} units, {res['unit_gb']} GB "
                f"(+{res['added']} new, {res['missing']} now missing) · tree "
                f"{res['tree_gb']} GB in {res['tree_files']} files, "
                f"{res['non_unit_gb']} GB outside units[/dim]")
        for err in (res.get("errors") or [])[:3]:
            warn(err)

    console.print(data_table(
        ["STORE", "TIER", "UNITS", "GB", "BROKEN", "MISSING", "IDENT", "LAST SCAN"],
        [[s["store"],
          next((c["tier"] for c in inv["stores"] if c["name"] == s["store"]), "?"),
          str(s["units"]), f"{s['size_gb']:,.1f}", str(s["broken"]),
          str(s["missing"]), str(s["identified"]), s["last_scanned"] or "never"]
         for s in inv["summary"]],
        title="Model stores"))

    if show_twins:
        for how in ("identity", "size"):
            rows = inv["twins"][how]
            if not rows:
                console.print(f"[dim]no cross-store twins by {how}[/dim]")
                continue
            console.print(data_table(
                ["GB", "STORES", "EVIDENCE", "UNITS"],
                [[f"{t['size_gb']:,.1f}", t["stores"], t["evidence"],
                  (t["unit_ids"] or "")[:70]] for t in rows[:limit]],
                title=f"Cross-store twins by {how}"))
        return

    units = inv["units"]
    if not units:
        console.print("[dim]No units — run with --refresh stat to walk the stores.[/dim]")
        return
    console.print(data_table(
        ["STORE", "GB", "FMT", "ST", "TIER", "CONSUMERS", "UNIT"],
        [[u["store"], f"{u['size_gb']:,.1f}", u["format"],
          "✓" if u["status"] == "ok" else u["status"],
          u.get("tier") or "—",
          ", ".join(u.get("consumers") or [])[:28] or "—",
          u["rel_path"][:52]]
         for u in units[:limit]],
        title=f"Model units ({inv['totals']['units']} shown, "
              f"{inv['totals']['size_gb']:,.1f} GB)"))
    for u in units[:limit]:
        if u["status"] != "ok" and u.get("note"):
            warn(f"{u['rel_path']}: {u['note']}")


@models.command("consumers")
@click.option("--unit", default=None,
              help="Only references that resolve to this unit (id or substring).")
@click.option("--consumer", default=None, help="Only this consumer, by name.")
@click.option("--tier", default=None, type=click.Choice(["PROTECTED", "ACTIVE", "ARCHIVE"]),
              help="Only consumers in this protection tier.")
@click.option("--dead", "only_dead", is_flag=True,
              help="Only references that resolve to no unit on this host.")
@click.option("--unreachable", "only_unreachable", is_flag=True,
              help="Only references the consumer's own mount cannot reach.")
@click.option("--unreferenced", "show_unreferenced", is_flag=True,
              help="Also list units no configured consumer names.")
@click.option("--refresh", "do_refresh", is_flag=True,
              help="Re-walk the consumer roots first and merge the deltas.")
@click.option("--limit", default=40, show_default=True, help="Rows to print.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_consumers(unit, consumer, tier, only_dead, only_unreachable,
                     show_unreferenced, do_refresh, limit, as_json):
    """Which tool on this host uses which model, with the file:line that proves it.

    Reads the cached table by default; `--refresh` re-walks the declared
    consumer roots. A reference that resolves to no unit is kept and shown as
    a DEAD ref — that is the finding, not an error.
    """
    from okuro.ai_models import consumers as consumer_scan

    res = consumer_scan.consumer_map(
        unit=unit, consumer=consumer, tier=tier, dead=only_dead,
        unreachable=only_unreachable, refresh=do_refresh,
        unreferenced=show_unreferenced,
        limit=10_000 if as_json else max(limit, 1),
    )

    if as_json:
        import json

        # click.echo, not console.print — rich hard-wraps at the terminal
        # width and a wrapped path inside a JSON string stops being JSON.
        click.echo(json.dumps(res, indent=2, default=str))
        return

    if not res.get("configured"):
        warn(res["reason"])
        return

    scan = res.get("scan") or {}
    if scan:
        console.print(f"[dim]scanned {scan.get('roots', 0)} root(s): "
                      f"{scan.get('rows', 0)} references over "
                      f"{scan.get('consumers', 0)} consumers "
                      f"(+{scan.get('added', 0)} new, {scan.get('removed', 0)} gone) · "
                      f"{scan.get('dead', 0)} dead, "
                      f"{scan.get('unreachable', 0)} unreachable[/dim]")
        for err in (scan.get("errors") or [])[:5]:
            warn(err)

    console.print(data_table(
        ["TIER", "CONSUMER", "RUN MODE", "STATE", "REFS", "UNITS", "DEAD", "UNREACH"],
        [[c["tier"], c["consumer"], c["run_mode"], c["state"], str(c["refs"]),
          str(c["units"]), str(c["dead"]), str(c["unreachable"])]
         for c in res["consumers"]],
        title="Model consumers"))

    rows = res["rows"]
    if rows:
        console.print(data_table(
            ["CONSUMER", "REF", "UNIT", "R", "LOCATION"],
            [[r["consumer"], r["model_ref"][-44:],
              (r["unit_id"] or "— DEAD REF")[-40:],
              "✓" if r["reachable"] else "✗",
              f"{r['config_path'].split('/')[-1]}:{r['line']}"]
             for r in rows[:limit]],
            title=f"References ({res['totals']['rows']} shown, "
                  f"{res['totals']['dead']} dead, "
                  f"{res['totals']['unreachable']} unreachable)"))
        for r in rows[:limit]:
            if r["note"] and r["note"] != "dead-ref":
                warn(f"{r['consumer']} · {r['model_ref']}: {r['note']}")
    else:
        console.print("[dim]No references — run with --refresh to walk the "
                      "consumer roots.[/dim]")

    if show_unreferenced:
        un = res.get("unreferenced") or []
        console.print(data_table(
            ["STORE", "GB", "UNIT"],
            [[u["store"], f"{u['size_gb']:,.1f}", u["rel_path"][:72]]
             for u in un[:limit]],
            title=f"Units no configured consumer names ({len(un)})"))
        console.print("[dim]Evidence for a conversation, never grounds for "
                      "deleting anything: a loader can build a path at runtime, "
                      "and such a model has no string reference anywhere.[/dim]")


# --- P3: lineage + placement-space fit --------------------------------------


def _subject_flags(unit, release):
    """Exactly one of --unit / --release, or a clear error."""
    if unit and release:
        fail("pass --unit or --release, not both")
        return None
    if not unit and not release:
        fail("pass --unit <id-or-path> or --release <hf-id>")
        return None
    return ("unit", unit) if unit else ("release", release)


@models.command("fit")
@click.option("--unit", default=None,
              help="An installed unit, by unit_id, rel_path or name.")
@click.option("--release", default=None,
              help="A discovery candidate, by HuggingFace id or name.")
@click.option("--size-gb", default=None, type=float,
              help="Card size for a --release that carries none.")
@click.option("--now", "as_now", is_flag=True,
              help="Also decide against what is free on the GPUs right now.")
@click.option("--ctx", "ctx", default=None, type=int,
              help="Context length to size the KV cache at (default: the host's).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_fit(unit, release, size_gb, as_now, ctx, as_json):
    """Where on this host's hardware a model could actually run.

    Not one GPU's verdict: the whole placement space — one card, both cards
    split, GPU plus system RAM, MoE expert offload, CPU alone — ranked fast to
    slow. "Runnable" is the OR over that set.
    """
    import json as _json

    from okuro.ai_models import fitting as F

    picked = _subject_flags(unit, release)
    if picked is None:
        return
    kind, value = picked
    hw = F.detect_hardware(now=as_now)
    if kind == "unit":
        res = F.fit_unit(value, hw, now=as_now, context=ctx)
    else:
        res = F.fit_release(value, hw, now=as_now, size_gb=size_gb, context=ctx)

    if as_json:
        click.echo(_json.dumps(res, indent=2))
        return

    if res.get("found") is False:
        fail(res.get("reason") or "not found")
        return
    if not res.get("placements"):
        warn(res.get("reason") or "nothing to place")
        return
    if res.get("warning"):
        warn(res["warning"])

    s, h = res["subject"], res["hardware"]
    cards = ", ".join(f"{g['name']} {g['total_gb']:g} GB" for g in h["gpus"])
    console.print(
        f"[bold]{s['name'] or s['subject_id']}[/bold] — {s['size_gb']:,.1f} GB "
        f"{s['quant'] or 'quant unknown'} · {s['modality']} · "
        f"{s['context']} ctx")
    console.print(f"[dim]{cards} · RAM {h['ram_available_gb']:g} of "
                  f"{h['ram_total_gb']:g} GB available · "
                  f"weights {res['weights_gb']:,.1f} GB "
                  f"({res['weights_basis']}) · KV {res['kv_gb']:,.1f} GB · "
                  f"basis {res['basis']}[/dim]")

    rows = []
    for p in res["placements"]:
        mark = "yes" if p["fits_idle"] else "no"
        if p["fits_idle"] and as_now:
            mark = "yes" if p["fits_now"] else "idle only"
        rows.append([
            p["mode"], p["gpu"] or "-",
            f"{p['est_vram_gb']:,.1f}" if p["est_vram_gb"] else "-",
            f"{p['est_ram_gb']:,.1f}" if p["est_ram_gb"] else "-",
            f"{p['offloaded_pct']:.0f}%" if p["offloaded_pct"] else "-",
            p["speed_class"], mark,
        ])
    console.print(data_table(
        ["MODE", "GPU", "VRAM GB", "RAM GB", "OFFLOAD", "SPEED",
         "FITS NOW" if as_now else "FITS"],
        rows, title="Placements, fastest first"))

    if res.get("placement_note"):
        warn(res["placement_note"])

    best = res.get("best")
    if best:
        ok(f"best when idle: {best['mode']}"
           + (f" on {best['gpu']}" if best["gpu"] else "")
           + f" — {best['speed_class']}")
        console.print(f"[dim]{best['why']}[/dim]")
    else:
        warn("no placement fits this host, even with CPU-only")
    if as_now:
        bn = res.get("best_now")
        if bn:
            ok(f"best right now: {bn['mode']}"
               + (f" on {bn['gpu']}" if bn["gpu"] else ""))
        elif res.get("runnable_now") is False:
            warn("nothing fits right now — the GPUs are busy; this is a queue, "
                 "not a no")


@models.command("lineage")
@click.option("--unit", default=None,
              help="An installed unit, by unit_id, rel_path or name.")
@click.option("--release", default=None,
              help="A candidate, by HuggingFace id or name.")
@click.option("--all", "show_all", is_flag=True,
              help="Also list units this candidate is unrelated to.")
@click.option("--limit", default=20, show_default=True, help="Rows to print.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_lineage(unit, release, show_all, limit, as_json):
    """What line a model is from, and how it relates to what is installed.

    For a --release this answers the question the discovery feed could not:
    is this an update to something here, another quant of it, a variant, or
    nothing to do with it.
    """
    import json as _json

    from okuro.ai_models import lineage as L

    picked = _subject_flags(unit, release)
    if picked is None:
        return
    kind, value = picked
    res = (L.unit_lineage(value) if kind == "unit"
           else L.relate_release(value, include_unrelated=show_all))

    if as_json:
        click.echo(_json.dumps(res, indent=2))
        return

    if kind == "unit":
        if not res.get("found"):
            fail(res.get("reason") or "not found")
            return
        u, p = res["unit"], res["lineage"]
        console.print(f"[bold]{u['rel_path']}[/bold] — {u['size_gb']:,.1f} GB "
                      f"on {u['store']}")
        console.print(
            f"[dim]family {p['family_label'] or 'unknown'} · "
            f"{_params(p)} · quant {p['quant'] or '-'} · "
            f"tags {', '.join(p['variant_tags']) or '-'} · "
            f"author {p['author'] or '-'} · confidence {p['confidence']}[/dim]")
        for n in p.get("notes") or []:
            console.print(f"[dim]  note: {n}[/dim]")
        rel = res.get("siblings") or []
        title = f"Other units in family {p['family'] or '?'} ({len(rel)})"
    else:
        c = res["candidate"]
        console.print(f"[bold]{c['raw'] if 'raw' in c else value}[/bold]")
        console.print(
            f"[dim]family {c['family_label'] or 'unknown'} · "
            f"{_params(c)} · quant {c['quant'] or '-'} · "
            f"tags {', '.join(c['variant_tags']) or '-'}[/dim]")
        if res.get("reason"):
            warn(res["reason"])
            return
        rel = res.get("relations") or []
        title = f"Relation to installed units ({len(rel)})"

    if not rel:
        console.print("[dim]No installed unit of this family — nothing to "
                      "relate it to. That is not the same as unrelated.[/dim]")
        return
    console.print(data_table(
        ["RELATION", "CONF", "STORE", "GB", "QUANT", "UNIT"],
        [[r["relation"], f"{r['confidence']:.2f}",
          r["unit"].get("store", "-"),
          f"{r['unit'].get('size_gb', 0):,.1f}",
          r["unit"].get("quant") or "-",
          (r["unit"].get("rel_path") or r["unit"].get("unit_id") or "")[:52]]
         for r in rel[:limit]],
        title=title))
    for r in rel[:limit]:
        console.print(f"[dim]{r['relation']}: {r['why']}[/dim]")


def _params(p: dict) -> str:
    t, a = p.get("params_total_b"), p.get("params_active_b")
    if t and a:
        return f"{t:g}B total / {a:g}B active (MoE)"
    if t:
        return f"{t:g}B"
    return "size unknown"


@models.command("discoveries")
@click.option("--category", default=None,
              help="One wanted bucket: text | text-abliterated | image | "
                   "video | music | vision | 3d | embedding.")
@click.option("--variants", type=click.Choice(["hide", "show"]), default="hide",
              show_default=True,
              help="Rows tagged abliterated / uncensored are TAGGED, never "
                   "dropped — this is whether they are printed. Rows okuro hides "
                   "from every view are never printed.")
@click.option("--interesting", "only_interesting", is_flag=True,
              help="Only rows the scan judged worth a look.")
@click.option("--status", default=None,
              type=click.Choice(["new", "acknowledged", "installed", "dismissed"]))
@click.option("--limit", default=40, show_default=True, help="Rows to print.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_discoveries(category, variants, only_interesting, status, limit, as_json):
    """What the weekly release scan found, per wanted category.

    A category that found nothing is PRINTED as a zero-result row rather than
    left out: an empty list is ambiguous between "nothing was released" and
    "this scanner is broken", and those need different actions.
    """
    import json as _json

    from okuro.ai_models import list_category_scans, list_discoveries

    rows = list_discoveries(category=category, variants=variants,
                            interesting_only=only_interesting,
                            status=status, limit=limit)
    ledger = [r for r in list_category_scans()
              if not category or r["category"] == category]

    if as_json:
        click.echo(_json.dumps({"discoveries": rows, "categories": ledger},
                               indent=2, default=str))
        return

    if ledger:
        console.print(data_table(
            ["CATEGORY", "SOURCE", "FETCHED", "GATE", "PUBLISHED", "INTERESTING", "STATE"],
            [[r["category"], r["source"], str(r["fetched"]), str(r["passed_gate"]),
              str(r["published"]), str(r["interesting"]),
              "[yellow]no reputable release[/yellow]" if r["zero_result"] else "ok"]
             for r in ledger],
            title=f"Last scan per category ({len(ledger)})"))

    if not rows:
        console.print("[dim]No discoveries match. `--variants show` includes "
                      "the tagged identity variants.[/dim]")
        return
    console.print(data_table(
        ["NAME", "CAT", "GB", "PLACEMENT", "RELATION", "TAGS", "CHAINS", "WHY"],
        [[(r.get("display_name") or r["catalog_id"])[:30],
          r.get("category") or "-",
          f"{(r.get('min_vram_gb') or 0):.1f}",
          _best_placement(r),
          (r.get("relation") or "-")[:26],
          ",".join(r.get("identity_variants") or []) or "-",
          "-" if r.get("chains_new") is None else str(r["chains_new"]),
          ("★ " if r.get("interesting") else "") + (r.get("interesting_why") or "")[:44]]
         for r in rows],
        title=f"Discoveries ({len(rows)}, variants={variants})"))


@models.command("digests")
@click.option("--limit", default=None, type=int, help="Rows to check (default: all due).")
@click.option("--budget", default=None, type=int,
              help="LLM digests allowed in the last 24 h (default: the daily budget).")
@click.option("--id", "ids", multiple=True, help="Only these catalog ids.")
def models_digests(limit, budget, ids):
    """Model-card digests for the discovery page's third level.

    Fetches each interesting model's card; within the daily budget an LLM
    writes what it does well, its limits and what the card says about use —
    every line quote-checked against the card — else the card's own sections
    are kept verbatim. The daily model-digests daemon task does the same."""
    from okuro.ai_models.digest import DAILY_BUDGET, build_digests

    res = build_digests(limit=limit, budget=DAILY_BUDGET if budget is None else budget,
                        ids=list(ids) or None)
    console.print(", ".join(f"{k} {v}" for k, v in res.items()))


@models.command("for-you")
@click.option("--limit", default=100, show_default=True, help="Rows to read.")
@click.option("--judge", "rejudge", is_flag=True,
              help="Re-run the one judgement first (verdicts only: no notice, "
                   "no offer).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_for_you(limit, rejudge, as_json):
    """New for you — interesting discoveries grouped by trigger.

    T1 new family · T2 new mode (a new Module) · T3 upgrade of a live engine ·
    T4 chains it unlocks · T5 a smaller version that fits. Same read model as
    GET /api/models/discoveries/for-you.
    """
    import json as _json

    from okuro.ai_models.judgement import for_you, judge_discoveries

    if rejudge:
        judge_discoveries(notify=False, offers=False)
    res = for_you(limit=limit)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if not res.get("judged"):
        console.print("[yellow]Not judged yet — run `okuro migrate`, then "
                      "`okuro models for-you --judge`.[/yellow]")
        return
    if not res["groups"]:
        console.print("[dim]Nothing new for you.[/dim]")
        return
    for g in res["groups"]:
        if g.get("modes"):
            console.print(data_table(
                ["NEW MODE", "CANDIDATES", "BEST", "SUMMARY"],
                [[m["label"][:34], str(m["candidate_count"]),
                  ", ".join(c["name"] for c in m["best"])[:60], m["summary"][:60]]
                 for m in g["modes"]],
                title=f"{g['trigger']} {g['label']} ({g['count']} modes, "
                      f"{g.get('candidates', 0)} candidates)"))
            continue
        console.print(data_table(
            ["MODEL", "MODES", "GOES TO", "LICENCE (okuro's reading)", "WHY"],
            [[i["name"][:30],
              ", ".join(m["label"] for m in i["modes"][:2])[:34] or "-",
              i["target"]["label"][:34],
              _licence_cell(i["licence"]),
              "; ".join(i.get("details") or i["reasons"])[:70]]
             for i in g["items"]],
            title=f"{g['trigger']} {g['label']} ({g['count']})"))
    console.print(f"[dim]{DISCLAIMER} Every Try asks you to confirm.[/dim]")


def _licence_cell(lic: dict) -> str:
    """The tag(s) and okuro's reading — never a verdict; a derivative's base
    licence on its own line, strictest first (the payload's order)."""
    lines = []
    for x in lic.get("licences") or []:
        who = "base: " if x.get("role") == "base" else ""
        lines.append(f"{who}{x.get('tag', '')} — "
                     f"{str(x.get('reading', '')).replace(READING, '')}")
    return "\n".join(lines) or (lic.get("reason") or "-")


@models.command("requests")
@click.option("--status", default=None,
              help="Only one status (queued, researching, testing, waiting, done, "
                   "failed, cancelled).")
@click.option("--limit", default=50, show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_requests(status, limit, as_json):
    """Onboarding requests created by "Try it" — status, outcome (live /
    rejected / stopped when done) and the onboarding task working it."""
    import json as _json

    from okuro.ai_models.judgement import list_requests

    rows = list_requests(status=status, limit=limit)
    if as_json:
        click.echo(_json.dumps({"requests": rows}, indent=2, default=str))
        return
    if not rows:
        console.print("[dim]No onboarding requests.[/dim]")
        return
    console.print(data_table(
        ["ID", "MODEL", "GOES TO", "LICENCE CHECKED", "DOWNLOAD", "STATUS", "OUTCOME", "TASK",
         "CREATED"],
        [[r["id"], (r.get("display_name") or r["catalog_id"])[:28],
          (r.get("target_label") or "-")[:34],
          _evidence_cell(r.get("licence_evidence") or []),
          (f"{(r.get('budget') or {}).get('download_gb')} GB"
           if (r.get("budget") or {}).get("download_gb") else "?"),
          r["status"], r.get("outcome") or "-", r.get("task_id") or "-",
          r["created_at"]] for r in rows],
        title=f"Onboarding requests ({len(rows)})"))
    console.print(f"[dim]Licence: {DISCLAIMER} `--json` lists every confirmation "
                  "(who, when, URLs, sha256).[/dim]")


def _evidence_cell(evidence: list[dict]) -> str:
    """The latest confirmation: who, when, and per licence document the
    sha256 of the text kept (or why none was)."""
    if not evidence:
        return "not recorded"
    last = evidence[-1]["acceptance_id"]
    docs = [e for e in evidence if e["acceptance_id"] == last]
    head = f"{docs[0]['accepted_by']} · {docs[0]['accepted_at']}"
    lines = [head]
    for e in docs:
        role = "base " if e.get("role") == "base" else ""
        lines.append(f"{role}{e.get('licence_id') or 'no tag'}: "
                     + (f"sha256 {e['snapshot_sha256'][:12]}" if e.get("snapshot_sha256")
                        else f"no text ({e.get('fetch_error') or 'not fetched'})"))
    return "\n".join(lines)


def _best_placement(row: dict) -> str:
    """The stored best placement for a candidate, from migration 152's table."""
    try:
        from okuro.ai_models.fitting import best_fits

        got = best_fits([row["catalog_id"]], subject_kind="release") or {}
        best = got.get(row["catalog_id"]) or {}
        return (best.get("mode") or "-")[:22]
    except Exception:
        return "-"


@models.command("scan")
@click.option("--task", default="model-suggestions", show_default=True,
              type=click.Choice(["model-suggestions", "model-store-scan"]),
              help="Which daemon task handler to run once, in this process.")
@click.option("--max-research", default=None, type=int,
              help="Cap the LLM research calls for this run (model-suggestions "
                   "only). 0 = none; the rationale degrades to the "
                   "deterministic purpose summary.")
@click.option("-k", "k", default=None, type=int,
              help="NEW candidates per category to publish (model-suggestions); "
                   "default = the category's own budget. Known rows are always "
                   "refreshed and never count.")
@click.option("--category", default=None,
              help="Run one category only (model-suggestions).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_scan(task, max_research, k, category, as_json):
    """Run a model daemon task ONCE, now, in this process.

    The gap this closes: every phase that adds a pass to a scheduled task
    leaves existing rows empty until the schedule next fires, and there was no
    trigger but waiting for the cron. Same handler, same code path — this is
    not a second implementation of the scan.
    """
    import json as _json

    if task == "model-store-scan":
        from okuro.ai_models.store_scan import scan_task

        result = scan_task()
    else:
        from okuro.ai_models.suggest import run_suggestions

        result = run_suggestions(k=k, max_research=max_research,
                                 only_category=category)

    if as_json:
        click.echo(_json.dumps(result, indent=2, default=str))
        return
    if isinstance(result, str):
        ok(result)
        return
    console.print(_json.dumps(result, indent=2, default=str))


@models.command("reconcile")
@click.option("--dry-run", is_flag=True,
              help="Compute the diff only. Read-only against the store (every "
                   "write raises), walks the units instead of the file index, "
                   "so it also runs before migration 173 is applied.")
@click.option("--no-network", is_flag=True,
              help="No manifest fetch and no HTTP Range reads — cached "
                   "manifests and local evidence only.")
@click.option("--only", "only", multiple=True,
              help="Reconcile these catalog_ids only (repeatable).")
@click.option("--keep-signals", is_flag=True,
              help="Do not expire open model signals whose row reads installed.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_reconcile(dry_run, no_network, only, keep_signals, as_json):
    """Re-derive which discoveries are on disk — both ways — and fix the table.

    One-shot backfill for the rows written before content identity existed;
    the daily model-store-scan runs the same pass afterwards. Identity is size
    + sha256 of the first and last 1 MiB on both sides (remote side by HTTP
    Range, at most 2 MiB per file) — never a download, never a full hash.
    """
    import json as _json

    from okuro.ai_models import store_scan
    from okuro.ai_models.reconcile import reconcile

    stores = None
    if not dry_run:
        stores = [s.name for s in store_scan.inventory_stores()]
    res = reconcile(dry_run=dry_run, network=not no_network,
                    catalog_ids=list(only) or None,
                    close_signals=not keep_signals, index_stores=stores)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if res.get("status") != "ok":
        warn(res.get("reason") or str(res))
        return
    head = "DRY RUN — nothing written" if res.get("dry_run") else "reconciled"
    ok(f"{head}: {res['rows']} rows · present {res.get('present', 0)} · "
       f"absent {res.get('absent', 0)} · gone {res.get('gone', 0)} · "
       f"unknown {res.get('unknown', 0)} · status changes "
       f"{res.get('status_changed', 0)} · signals to close "
       f"{res.get('signals_closed', 0)}")
    rows = []
    for d in res.get("diff") or []:
        ch = d["changed"]
        cell = lambda k: (f"{ch[k][0]} → {ch[k][1]}" if k in ch else "")  # noqa: E731
        rows.append([d["catalog_id"].split(":", 1)[-1][:44], cell("status"),
                     cell("install_state"),
                     (str((ch.get("relation_target") or (None, ""))[1] or ""))[:40],
                     (d.get("rung") or "-")])
    if rows:
        console.print(data_table(["release", "status", "on disk", "relation target",
                             "rung"], rows))


# --- model identity slice S1: presence per variant (shadow) -----------------


@models.command("presence")
@click.option("--dry-run", is_flag=True, help="Compute only; write nothing.")
@click.option("--only", "only", multiple=True, help="These catalog_ids only (repeatable).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_presence(dry_run, only, as_json):
    """Presence per release, model set and variant — the SHADOW of install_state.

    here · partly · cold · parked · absent · unknown, from the variants' files:
    sha256 where both sides know it, else the cached 2 MiB identity, else exact
    size + a non-generic name; hot vs cold by each file's realpath device; parked
    by the ledger's sha256. No network. Writes model_presence(_rows) only —
    install_state and status are not touched.
    """
    import json as _json

    from okuro.ai_models.presence import presence_pass

    res = presence_pass(catalog_ids=list(only) or None, dry_run=dry_run)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if res.get("status") != "ok":
        warn(res.get("reason") or str(res))
        return
    head = "DRY RUN — nothing written" if dry_run else "shadow presence written"
    c = res["counts"]
    ok(f"{head}: {res['rows']} rows · " + " · ".join(f"{k} {c[k]}" for k in c))
    led = res["ledger"]
    console.print(f"ledger: {led['parked_units']} parked units, {led['units_with_hashes']} "
                  f"with hashes, {led['units_missing_hashes']} missing some")


@models.command("identity-eval")
@click.option("--no-network", is_flag=True,
              help="No HTTP Range reads: same-size pairs no hash decides stay unproven.")
@click.option("--case", "cases", multiple=True,
              help="Also show this release in full, with its shadow Try sheet "
                   "(repeatable; a release without a stored file list is read live, "
                   "never stored).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_identity_eval(no_network, cases, as_json):
    """The model identity design's table over ALL rows, against proven truth.

    Read-only. Scores today's install_state and the shadow presence against
    content-proven truth (sha256, or exact size + the 2 MiB identity from HTTP
    Range reads on same-size candidates only).
    """
    import json as _json

    from okuro.ai_models.identity_eval import evaluate

    res = evaluate(network=not no_network, cases=list(cases))
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    keys = ["rows_here", "false_here", "false_here_raid_copy", "false_absent",
            "false_absent_lead_here", "false_absent_activated_bundles",
            "redownload_bytes_false_absent", "rows_cold_or_parked", "false_cold",
            "cold_missed", "rows_partly", "truly_partly_no_try"]
    console.print(data_table(["", "today", "shadow"],
                             [[k, str(res["today"].get(k)), str(res["shadow"].get(k))]
                              for k in keys]
                             + [["partly_offering_the_rest",
                                 str(res["today"].get("partly_offering_the_rest")),
                                 str(res["shadow"].get("partly_offering_the_rest"))],
                                ["rows_not_measured", str(res["today"].get("rows_not_measured")),
                                 str(res["shadow"].get("rows_not_measured"))]]))
    p, t, ld = res["parked"], res["truth"], res["leads"]
    ok(f"{res['rows_with_file_list']} of {res['rows']} rows with a file list · parked "
       f"refusals {p['refusals']} (false {p['false']}, not measured {p['not_measured']}) "
       f"over {p['lists']} lists · truth: {t['range_reads']} Range reads "
       f"({t['range_failed']} failed), {t['local_reads']} local reads, "
       f"{t['unproven_pairs']} unproven pairs · {res['seconds']} s")
    vc = res["variant_check"]
    console.print(f"variant check (the eval's own per-copy rule vs the truth): "
                  f"{vc['agree']} of {vc['variants']} agree · {vc['disagree']} disagree · "
                  f"{vc['not_measured']} not measured")
    console.print(f"leads: {ld['multi_set_releases']} multi-set releases · strict lead "
                  f"{ld['strict_lead']} · largest sets {ld['largest_sets']} · lead shaped "
                  f"like a shared file {ld['lead_shared_elsewhere']}, deciding "
                  f"{ld['decides_the_row']} row(s): {', '.join(ld['decided_rows']) or '-'}")


@models.command("raid-bytes")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_raid_bytes(as_json):
    """Files okuro treats as HOT whose bytes are on the cold device — read-only.

    Every indexed file of a hot store, the bundle store or an observe root whose
    realpath is on a cold store's device, with its model, size and last use where
    okuro has a record. Nothing is moved: you decide per model.
    """
    import json as _json

    from okuro.ai_models.presence import raid_bytes
    from okuro.db import get_db

    res = raid_bytes(get_db())
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    rows = [[f"{x['bytes'] / 1e9:.2f} GB", x["store"], str(x["model"] or "")[:40],
             x["file"][-48:], x["last_used"] or "no record"]
            for x in res["files"] if not x["dup"]]
    if rows:
        console.print(data_table(["size", "store", "model", "file", "last used"], rows))
    ok(f"{res['count']} files, {res['bytes'] / 1e9:.1f} GB on the cold device "
       f"({', '.join(f'{k} {v}' for k, v in res['by_store'].items())}) · cold-labelled "
       f"files whose bytes are on a hot device: {res['cold_labelled_on_hot']['count']}")


# --- D2b: installed modes ---------------------------------------------------


@models.command("modes")
@click.option("--installed", is_flag=True,
              help="Per mode: every unit and bundle on this computer that has it.")
@click.option("--untested", is_flag=True,
              help="Count an engine as live before it passed its test here.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_modes(installed, untested, as_json):
    """The mode registry against this computer — read only.

    Bare: every mode with how many installed models have it and which live
    ability serves it. `--installed`: the units and bundles behind each mode
    (from the last `classify-installed` / store-scan pass).
    """
    import json as _json

    from okuro.ai_models import modes as M
    from okuro.ai_models.installed_modes import covered_modes, installed_modes

    inst = installed_modes()
    cov = covered_modes(require_tested=not untested)
    if as_json:
        out = {"installed": inst, "covered": cov} if installed else {
            "modes": [{**M.MODES[m].to_dict(),
                       "installed": len(inst.get(m, [])),
                       "covered_by": cov.get(m)} for m in M.mode_ids()]}
        click.echo(_json.dumps(out, indent=2, default=str))
        return
    if installed:
        rows = []
        for m, entries in inst.items():
            for e in entries:
                rows.append([m, e["kind"], e["id"][:60], f"{e['confidence']}",
                             str(e["rung"]), str(e["source"] or "")[:48]])
        console.print(data_table(["mode", "kind", "unit / bundle", "conf", "rung",
                                  "source"], rows))
        return
    rows = []
    for m in M.mode_ids():
        c = cov.get(m)
        rows.append([m, M.MODES[m].label, str(len(inst.get(m, []))),
                     (", ".join(c["abilities"]) + (" (chain)" if c["via"] == "chain" else ""))
                     if c else ""])
    console.print(data_table(["mode", "what", "installed", "served by"], rows))


@models.command("classify-installed")
@click.option("--dry-run", is_flag=True,
              help="Compute only. Read-only against the store (every write "
                   "raises); runs before migration 176.")
@click.option("--store", "stores", multiple=True, help="Only these stores (repeatable).")
@click.option("--no-network", is_flag=True,
              help="Source-repo step reads caches only (no release-metadata GET).")
@click.option("--budget", type=int, default=None,
              help="New release-metadata reads this pass (default 20; cached are free).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_classify_installed(dry_run, stores, no_network, budget, as_json):
    """Give every installed unit and bundle its modes — the D2b backfill.

    The daily model-store-scan runs the same pass after reconcile. Evidence:
    the release the unit was matched to, the unit's own source repo (HF
    cache dir, local-dir ledger, bundle, GGUF repo_url … → its release
    metadata, cached), the model card on disk, the diffusers pipeline class,
    the weights header. No evidence → unknown.
    """
    import json as _json

    from okuro.ai_models.installed_modes import classify_units

    res = classify_units(dry_run=dry_run, stores=list(stores) or None,
                         network=not no_network, budget=budget)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if res.get("status") != "ok":
        warn(res.get("reason") or str(res))
        return
    head = "DRY RUN — nothing written" if res["dry_run"] else "classified"
    ok(f"{head}: {res['units']} units · with modes {res['classified']} · "
       f"components {res['component']} · unknown {res['unknown']} · "
       f"changed {res['changed']}")
    src = res.get("source") or {}
    if src:
        ok(f"source repos: {src.get('units_with_repo', 0)} units · "
           f"{src.get('network_calls', 0)} metadata reads · "
           f"{src.get('meta_cached', 0)} cached · {src.get('from_discovery', 0)} "
           f"from discovery · {src.get('over_budget', 0)} over budget")
    rows = [[r["unit_id"][:64], r["state"], ", ".join(r["modes"]),
             str(r["rung"] if r["rung"] is not None else "-")]
            for r in res["rows"] if r["state"] != "component"]
    if rows:
        console.print(data_table(["unit", "state", "modes", "rung"], rows))


@models.command("reclassify-discoveries")
@click.option("--dry-run", is_flag=True,
              help="Compute only. Read-only against the store (every write raises).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_reclassify_discoveries(dry_run, as_json):
    """Re-derive the modes of every stored HuggingFace discovery — the D2d backfill.

    Reads only what each row already holds (pipeline_tag, all tags, base
    model) plus the stored ComfyUI templates index; no network. The daily
    model-store-scan runs the same pass before the installed-modes pass.
    """
    import json as _json

    from okuro.ai_models.discoveries import reclassify_discoveries

    if dry_run:
        from okuro.ai_models.reconcile import read_only_db

        with read_only_db() as ro:
            res = reclassify_discoveries(dry_run=True, db=ro)
    else:
        res = reclassify_discoveries()
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if res.get("status") != "ok":
        warn(res.get("reason") or str(res))
        return
    head = "DRY RUN — nothing written" if res["dry_run"] else "re-classified"
    ok(f"{head}: {res['rows']} rows · changed {res['changed']}"
       + ("" if res.get("templates") else " · no stored templates index (rung 1 off)"))
    rows = [[c["catalog_id"][:64], ", ".join(c["before"] or []),
             ", ".join(c["after"])] for c in res["changes"]]
    if rows:
        console.print(data_table(["discovery", "before", "after"], rows))


@models.command("describe")
@click.option("--limit", type=int, default=400, show_default=True, help="At most this many rows.")
@click.option("--id", "ids", multiple=True, help="Only these catalog ids (again, even if described).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_describe(limit, ids, as_json):
    """Describe discovered models in their source's own words.

    Reads each model's card (or Civitai description) and keeps the paragraph
    that says what it is, verbatim — no language model. The daily
    model-descriptions task does the same for new rows.
    """
    import json as _json

    from okuro.ai_models.describe import describe_models

    res = describe_models(limit=limit, ids=list(ids) or None)
    if as_json:
        click.echo(_json.dumps(res, indent=2))
        return
    ok(f"described {res['described']} · none usable {res['none']} · unreachable "
       f"{res['errors']} · left {res['skipped']} (of {res['rows']})")


@models.command("fill-source-types")
@click.option("--dry-run", is_flag=True, help="Ask the source, write nothing.")
@click.option("--limit", type=int, default=None, help="At most this many rows.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_fill_source_types(dry_run, limit, as_json):
    """Add Civitai's upload type (Checkpoint, LORA …) to stored discoveries.

    Rows stored before okuro kept the type cannot tell a LoRA from a full
    model. One metadata request per row, a second apart; no weight byte.
    """
    import json as _json

    from okuro.ai_models.discoveries import fill_source_types

    res = fill_source_types(dry_run=dry_run, limit=limit)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    head = "DRY RUN — nothing written" if res["dry_run"] else "filled"
    ok(f"{head}: {res['filled']} of {res['rows']} rows · "
       + ", ".join(f"{k} {v}" for k, v in sorted(res["types"].items()))
       + (f" · {len(res['missed'])} without an answer" if res["missed"] else ""))


# --- D4: chains -------------------------------------------------------------


@models.command("chains")
@click.option("--candidate", "catalog_id", default=None,
              help="One discovery (catalog id) — every chain it takes part in.")
@click.option("--all", "show_all", is_flag=True,
              help="Also list alternatives (chains already possible without it).")
@click.option("--limit", default=5, show_default=True, help="Chains printed per candidate.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_chains(catalog_id, show_all, limit, as_json):
    """Chains a discovery makes possible with what is on this computer — read only.

    A chain is 1–2 typed hops (one mode's result is another's input) where the
    candidate is one step and every other step is installed or live here.
    "new" = nothing here does the candidate's step yet. Derived now from the
    installed modes and live abilities; nothing is written.
    """
    import json as _json

    from okuro.ai_models.chains import build_graph, chain_lines, refresh_discovery_chains

    res = refresh_discovery_chains(dry_run=True, catalog_id=catalog_id,
                                   graph=build_graph())
    if catalog_id and not res["rows"]:
        warn(f"no classified discovery '{catalog_id}' (it needs modes first)")
        return
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    ok(f"{res['candidates']} candidates · {res['with_new']} unlock new chains · "
       f"modes here: {', '.join(res['available_modes']) or '-'}")
    rows = sorted(res["rows"], key=lambda r: (-r["new"], -r["total"]))
    if catalog_id:
        for r in rows:
            chs = r["chains"] if show_all else [c for c in r["chains"] if c["new"]]
            for line in chain_lines(chs, limit=limit if not show_all else len(chs)):
                console.print(f"  {line}", markup=False)
        return
    table = []
    for r in rows:
        if not r["total"] or (not r["new"] and not show_all):
            continue
        best = [c for c in r["chains"] if c["new"] or show_all][:1]
        table.append([(r.get("display_name") or r["catalog_id"])[:32],
                      ", ".join(r["modes"])[:30], str(r["new"]), str(r["total"]),
                      best[0]["label"][:60] if best else "-"])
    console.print(data_table(["CANDIDATE", "MODES", "NEW", "ALL", "BEST CHAIN"], table,
                             title="Chains per discovery"))


# --- P5: swap plans ---------------------------------------------------------


@models.group("swap")
def models_swap():
    """Plan a model replacement — and never apply one.

    A swap plan is a set of PROPOSED line edits. okuro shows the exact
    `file:line` and the diff; a person makes the edit. `swap apply` records
    that it was applied and prints the patch — it writes no consumer file.
    """


def _render_plan(plan: dict, *, show_diff: bool = True, limit: int = 40):
    """One plan, rendered the same way by `show`, `tick`, `apply` and `reject`."""
    t = plan["totals"]
    console.print(kv_table([
        ("plan", plan["plan_group"]),
        ("consumer", f"{plan['consumer']}  [{plan['tier']}]"),
        ("mode", plan["mode"]),
        ("state", plan["state"]),
        ("old", plan["unit_old"]),
        ("new", f"{plan['new_ref']}  ({plan['new_kind']})"),
        ("relation", f"{plan['relation'] or '—'}"
                     f"{' · ' + plan['relation_why'] if plan['relation_why'] else ''}"),
        ("lines", f"{t['rows']} over {t['files']} file(s) — "
                  f"{t['rewritable']} rewritable, {t['unrewritable']} not"),
        ("gate", f"{t['checklist_done']}/{t['checklist_total']} ticked · "
                 f"{t['blocking']} blocker(s), {t['warnings']} warning(s)"),
    ], title="Swap plan"))

    console.print(data_table(
        ["#", "DONE", "CHECKLIST ITEM"],
        [[str(i), "✓" if c["done"] else " ", c["item"]]
         for i, c in enumerate(plan["checklist"], 1)],
        title=f"Gate — `okuro models swap tick {plan['plan_group']} N`"))

    for b in plan["blockers"]:
        (warn if b["severity"] == "warn" else fail)(f"[{b['severity']}] {b['text']}")

    console.print(data_table(
        ["LOCATION", "KIND", "RW", "NEW REFERENCE"],
        [[f"{r['config_path'].split('/')[-1]}:{r['line']}", r["match_kind"] or "—",
          "✓" if r["rewritable"] else "✗",
          (r["new_ref_written"] or "—")[-58:]]
         for r in plan["rows"][:limit]],
        title=f"Lines this swap would change ({t['rows']})"))
    for r in plan["rows"][:limit]:
        if r["rewrite_note"]:
            warn(f"{r['config_path']}:{r['line']} — {r['rewrite_note']}")

    if show_diff:
        for r in plan["rows"][:limit]:
            if r["diff"]:
                console.print(r["diff"].rstrip("\n"), highlight=False)


def _emit(res: dict, as_json: bool, *, show_diff: bool = True) -> None:
    import json as _json

    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if res.get("configured") is False:
        warn(res["reason"])
        return
    if not res.get("ok") and res.get("plan") is None:
        fail(res.get("reason") or "refused")
        return
    if not res.get("ok"):
        fail(res.get("reason") or "refused")
        console.print("")
    _render_plan(res["plan"], show_diff=show_diff)


@models_swap.command("propose")
@click.option("--consumer", required=True, help="The tool whose config would change.")
@click.option("--old", "unit_old", required=True,
              help="The unit being replaced (unit_id, rel_path or name).")
@click.option("--new", "new_ref", required=True,
              help="The replacement — an installed unit, or a HuggingFace id "
                   "for a release that is not downloaded yet.")
@click.option("--side-by-side", "side_by_side", is_flag=True,
              help="Keep both models. Nothing is rewritten; the diff still "
                   "shows what a replace would change, and the headroom "
                   "warning still applies because the new bytes are added.")
@click.option("--note", default=None, help="Free text stored with the plan.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_swap_propose(consumer, unit_old, new_ref, side_by_side, note, as_json):
    """Propose a swap. Writes a plan; writes no consumer file."""
    from okuro.ai_models import swap

    _emit(swap.propose(consumer, unit_old, new_ref,
                       mode="side-by-side" if side_by_side else "replace",
                       note=note), as_json)


@models_swap.command("list")
@click.option("--consumer", default=None, help="Only this consumer.")
@click.option("--state", default=None,
              type=click.Choice(["proposed", "testing", "applied", "rejected"]))
@click.option("--unit", default=None, help="Only plans replacing this unit.")
@click.option("--limit", default=50, show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_swap_list(consumer, state, unit, limit, as_json):
    """Every swap plan, newest first."""
    import json as _json

    from okuro.ai_models import swap

    res = swap.list_plans(consumer=consumer, state=state, unit=unit, limit=limit)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if not res.get("configured"):
        warn(res["reason"])
        return
    if not res["plans"]:
        console.print("[dim]No swap plans — `okuro models swap propose "
                      "--consumer C --old U --new N`.[/dim]")
        return
    console.print(data_table(
        ["PLAN", "STATE", "CONSUMER", "TIER", "MODE", "GATE", "LINES", "NEW"],
        [[p["plan_group"], p["state"], p["consumer"], p["tier"], p["mode"],
          f"{p['totals']['checklist_done']}/{p['totals']['checklist_total']}",
          f"{p['totals']['rewritable']}/{p['totals']['rows']}",
          p["new_ref"][-34:]]
         for p in res["plans"]],
        title=f"Swap plans ({res['totals']['plans']})"))


@models_swap.command("show")
@click.argument("plan")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_swap_show(plan, as_json):
    """One plan, with its checklist, its blockers and every diff."""
    from okuro.ai_models import swap

    _emit(swap.show(plan), as_json)


@models_swap.command("tick")
@click.argument("plan")
@click.argument("item", type=int)
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_swap_tick(plan, item, as_json):
    """Tick checklist ITEM (1-based). The first tick opens `testing`."""
    from okuro.ai_models import swap

    _emit(swap.tick(plan, item), as_json, show_diff=False)


@models_swap.command("apply")
@click.argument("plan")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_swap_apply(plan, as_json):
    """Mark a plan applied and PRINT the patch. It edits no consumer file.

    Refused while any checklist item is unticked or any blocker is unresolved.
    A headroom warning is not a blocker (ruling 8) and never refuses.
    """
    import json as _json

    from okuro.ai_models import swap

    res = swap.apply(plan)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if not res.get("ok"):
        fail(res.get("reason") or "refused")
        if res.get("plan"):
            console.print("")
            _render_plan(res["plan"], show_diff=False)
        return
    ok(f"plan {res['plan']['plan_group']} marked applied — "
       f"okuro has NOT edited any file. Apply this by hand:")
    console.print(res["apply_by_hand"], highlight=False)


@models_swap.command("reject")
@click.argument("plan")
@click.option("--why", required=True, help="Why this swap is not happening.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_swap_reject(plan, why, as_json):
    """Close a plan without applying it. The reason is the point."""
    from okuro.ai_models import swap

    _emit(swap.reject(plan, why), as_json, show_diff=False)


# --- Cold reads: model bytes a loader reads from the RAID ---------------------


@models.command("cold-reads")
@click.option("--refresh", is_flag=True, help="Sweep now (reads every model directory) "
              "instead of showing the daily sweep's result.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_cold_reads(refresh, as_json):
    """Model paths whose bytes are on the RAID — judged by the disk each file's
    bytes are on, links followed, not by the store a path sits in. A parked
    model still linked runs from the RAID instead of failing; anything else
    there was moved with no record."""
    import json as _json
    import time as _time

    from okuro.ai_models import cold_reads

    rep = cold_reads.refresh() if refresh else cold_reads.last()
    if as_json:
        click.echo(_json.dumps(rep or {"findings": None}, indent=2))
        return
    if rep is None:
        click.echo("Never swept — run `okuro models cold-reads --refresh`.")
        return
    found = rep.get("findings") or []
    when = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(rep.get("at") or 0))
    if not found:
        click.echo(f"Nothing loads from the RAID (swept {when}).")
        return
    click.echo(f"{len(found)} path(s) load from the RAID (swept {when}):")
    for f in found:
        what = cold_reads.label(f)
        size = f"{f['bytes'] / 1e9:.1f} GB" if f.get("bytes") else "folder"
        click.echo(f"  {what:<40} {size:>9}  {f['path']}")
        click.echo(f"  {'':<40} {'':>9}  → {f['target']}")


# --- Parked models: list, mark a need, bring one back ------------------------


@models.group("parked", invoke_without_command=True)
@click.option("--all", "show_all", is_flag=True, help="Include units already brought back.")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
@click.pass_context
def models_parked(ctx, show_all, as_json):
    """Models parked on the cold store — never run from there.

    A host tool moves cold units off the hot store and lists them in a
    ledger. okuro lists them, records which job needed one (`need`) and
    copies one back, every byte checked (`bring-back`). okuro never parks.
    """
    if ctx.invoked_subcommand is not None:
        return
    import json as _json

    from okuro.ai_models import parked

    res = parked.overview(include_restored=show_all)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
        return
    if not res["configured"]:
        warn(res["reason"])
        return
    rows = res["rows"]
    console.print(data_table(
        ["SIZE", "STATE", "PARKED", "NEEDED BY", "UNIT"],
        [[parked.gib(r["bytes"]), r["state"], r["parked_at"][:10],
          (f"{(r['need'] or {}).get('by') or 'a job'} · {(r['need'] or {}).get('last_at', '')[:16]}"
           if r["need"] else "—"),
          r["rel"]] for r in rows],
        title=f"Parked models ({res['counts']['parked']} parked, "
              f"{parked.gib(res['counts']['parked_bytes'])})"))
    for s in res["stores"]:
        console.print(f"  {s['name']}: {parked.gib(s['free_bytes'])} free "
                      f"(safety margin {res['headroom_warn_gb']} GiB)")


@models_parked.command("need")
@click.argument("target")
@click.option("--by", "by", default="", help="Who needed it (a job, a tool).")
@click.option("--line", "line", default="", help="The line that showed it (an error line).")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_parked_need(target, by, line, as_json):
    """Record that a job needed a parked model — it then waits in the inbox
    with a "Bring back" button. TARGET is a name, a stem or a unique part of
    its path; several matches are refused."""
    import json as _json

    from okuro.ai_models import parked

    res = parked.mark_needed(target, by=by, line=line)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
    elif res["ok"]:
        ok(f"{res['name']} marked as needed ({res['need']['count']}x) — it waits in the inbox")
    else:
        fail(res["reason"])
    if not res["ok"]:
        raise SystemExit(1)


@models_parked.command("bring-back")
@click.argument("target")
@click.option("--json", "as_json", is_flag=True, help="Output as JSON.")
def models_parked_bring_back(target, as_json):
    """Copy one parked model back to its hot store, here and now. Every file
    is read back from the disk and checked; the archive copy stays."""
    import json as _json

    from okuro.ai_models import parked

    row, reason, _ = parked.resolve(target, parked.parked_rows())
    if row is None:
        if as_json:
            click.echo(_json.dumps({"ok": False, "reason": reason}, indent=2))
        else:
            fail(reason)
        raise SystemExit(1)
    if not as_json:
        console.print(f"  bringing back {parked.display_name(row)} — "
                      f"{parked.gib(row['bytes'])} to {row['store']}")
    last = [0.0]

    def progress(done: int, total: int) -> None:
        import time

        if as_json or (time.monotonic() - last[0] < 5 and done < total):
            return
        last[0] = time.monotonic()
        pct = 100 * done // total if total else 100
        console.print(f"  {pct:3d} %  {parked.gib(done)} of {parked.gib(total)} "
                      f"(copy, then read back)")

    res = parked.bring_back(row["rel"], on_progress=progress)
    if as_json:
        click.echo(_json.dumps(res, indent=2, default=str))
    elif res["ok"]:
        v = res["verified"]
        ok(f"{res['name']} is back at {res['path']} — {v['files']} file(s) checked "
           f"({v['by_hashes']} against the recorded hashes, {v['by_archive']} against the "
           f"archive copy{'' if v['read_direct'] else '; read through the page cache'}), "
           f"{res['seconds']} s. The archive copy stays.")
        if res.get("warning"):
            warn(res["warning"])
    else:
        fail(res["reason"])
    if not res["ok"]:
        raise SystemExit(1)


@models.command("serve-as")
@click.argument("bundle_id")
@click.option("--context-cap", type=int, default=None,
              help="Serve at most this context (a helper: writer, judge). 0 clears it.")
@click.option("--gpu", type=int, default=None,
              help="Run on this GPU first when it fits there. -1 clears it.")
def models_serve_as(bundle_id, context_cap, gpu):
    """How okuro serves BUNDLE_ID: a context cap and a preferred GPU (a helper
    model that never needs its full context, kept off the pictures' card).
    Changing the cap forgets the engine's learned VRAM peaks — they were
    measured at the old context and would over-book the new one."""
    from okuro.ai_models.bundle import bundles_root, load_bundle, write_bundle

    b = load_bundle(bundles_root() / bundle_id)
    if b is None:
        fail(f"no model {bundle_id!r} — `okuro models describe` lists them")
    if context_cap is None and gpu is None:
        ok(f"{bundle_id}: context cap {b.context_cap or 'none'}, "
           f"preferred GPU {b.prefer_gpu if b.prefer_gpu is not None else 'none'}")
        return
    forgot = 0
    again = False
    if context_cap is not None:
        new_cap = int(context_cap) or None
        if new_cap != b.context_cap:
            from okuro.inference.broker import Broker
            from okuro.inference.gpu_peaks import PeakBook

            forgot = PeakBook(Broker().db_path).forget(bundle_id)
        b.context_cap = new_cap
        # the activated context is a ceiling the cap only lowers: a cap
        # above it is served only after the engine is activated again
        from okuro.inference.activation import is_activated, queue_activation

        served = int((b.qualification or {}).get("serving_ctx") or 0)
        if is_activated(b) and served and (new_cap is None or new_cap > served):
            again = queue_activation(b, reason=f"context cap raised to {new_cap or 'full'}",
                                     again=True)
    if gpu is not None:
        b.prefer_gpu = None if int(gpu) < 0 else int(gpu)
    write_bundle(b)
    ok(f"{bundle_id}: context cap {b.context_cap or 'none'}, preferred GPU "
       f"{b.prefer_gpu if b.prefer_gpu is not None else 'none'}"
       + (f" · {forgot} learned VRAM peak(s) forgotten" if forgot else "")
       + (" · activation queued: it was activated at a smaller context, the daemon "
          "activates it again at the new cap" if again else ""))
