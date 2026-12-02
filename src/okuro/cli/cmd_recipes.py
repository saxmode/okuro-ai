# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro recipes — read and share the versioned Recipe store
#          (okuro-produce R1): list, show one version, export to JSON, import a
#          JSON export (always as NEW drafts — an import never goes live),
#          and the owner's verdicts on a Recipe's results (R5).
# index: def recipes (group) | recipes_list | recipes_show | recipes_export | recipes_import
#        | recipes_verdicts (R5: rating + comment + executed settings per result)
#        | recipes_golden (P3a: a version's golden set from its last passing test
#          batch per quality; dry run by default, --write stores, --replace WHY)
#        | recipes_regression (P3a: the live Recipes a base change on an arch re-runs)
#        | recipes_test_items (O9: test set -> test_batch args, pictures -> Made assets)
#        | recipes_harvest (levers W1: ParamSpec rows of a version; --dry-run writes nothing)
#        | recipes_vocab / recipes_vocab_confirm (a Module's lever vocabulary; the
#          owner's one-time confirmation — the CLI is an owner surface)
#        | recipes_levers (W2 2.2: candidates + vocabulary; --file stores levers)
#        | recipes_vocab_draft (W2: draft terms for a Module without any)
#        | discover / recipes_discover (W2 2.6: harvest -> lever-discovery flow)
#        | recipes_delete_draft (owner only: a draft version nothing uses; --dry-run, --yes,
#          --with-history: failed / cancelled jobs pinning it go with it)
#        | recipes_translate (WP A6b: a dry run of a version's translator — the words its
#          model would get + aspect / params / notice; seeds the memo, never replaces it)
# AGENT_HEADER_END -->
"""okuro recipes — the Recipe store on the command line."""

import json
import sys

import click

from .output import console, data_table, fail, kv_table, ok


@click.group()
def recipes():
    """Recipes: how one model is used inside a Module (versioned)."""


@recipes.command("list")
@click.option("--module", help="Only this Module (film, draw …).")
@click.option("--model", "model_ref", help="Only this model (bundle id).")
@click.option("--status", type=click.Choice(["draft", "tested", "live", "retired"]))
@click.option("--json", "as_json", is_flag=True)
def recipes_list(module, model_ref, status, as_json):
    """Every Recipe version (newest last)."""
    from okuro.ai_models import recipes as R

    rows = R.list_recipes(module=module, model_ref=model_ref, status=status)
    if as_json:
        click.echo(json.dumps([{k: r[k] for k in ("id", "version", "module", "model_ref",
                                                   "modes", "status", "runner")}
                               for r in rows], indent=2))
        return
    if not rows:
        console.print("No recipes.")
        return
    console.print(data_table(
        ["id", "v", "status", "runner", "modes"],
        [[r["id"], str(r["version"]), r["status"], r["runner"], ", ".join(r["modes"]) or "all"]
         for r in rows], title="Recipes"))


@recipes.command("show")
@click.argument("recipe_id")
@click.option("--version", type=int, help="A version (default: live, else newest).")
@click.option("--json", "as_json", is_flag=True)
def recipes_show(recipe_id, version, as_json):
    """One Recipe version with its settings, graphs per mode, which declared
    modes a test run proved (and the refusal for the rest), test runs and
    decisions."""
    from okuro.ai_models import recipes as R

    row = R.get(recipe_id, version)
    if row is None:
        fail(f"no recipe {recipe_id}" + (f" v{version}" if version is not None else ""))
        sys.exit(1)
    runs = R.test_runs(recipe_id, row["version"])
    cov = R.coverage(recipe_id, row["version"])
    if as_json:
        click.echo(json.dumps({**row, "test_runs": runs, "coverage": cov,
                               "events": R.events(recipe_id)}, indent=2, default=str))
        return
    console.print(kv_table([
        ("id", row["id"]), ("version", str(row["version"])), ("status", row["status"]),
        ("module", row["module"]), ("model", row["model_ref"]), ("runner", row["runner"]),
        ("modes", ", ".join(row["modes"]) or "all"),
        ("quick", json.dumps(row["settings"].get("quick") or {})),
        ("best", json.dumps(row["settings"].get("best") or {})),
        ("graph nodes", str(len(row["graph"] or {}))),
        ("graph per mode", ", ".join(f"{m}: {len(e.get('graph') or {})} nodes"
                                     for m, e in (row.get("graphs") or {}).items()) or "—"),
        ("proven modes", ", ".join(f"{m} ({p['proof']})" for m, p in cov["proven"].items())
         or "none"),
        ("not proven", cov["refusal"] or "—"),
        ("test runs", str(len(runs))),
        ("lineage", json.dumps(row["lineage"])),
    ], title="Recipe"))


@recipes.command("delete-draft")
@click.argument("recipe_id")
@click.option("--version", type=int, required=True, help="The draft version to delete.")
@click.option("--why", required=True, help="Why it goes (kept in the draft_deleted event).")
@click.option("--dry-run", is_flag=True, help="Check everything; delete nothing.")
@click.option("--yes", is_flag=True, help="Do not ask before deleting.")
@click.option("--with-history", is_flag=True,
              help="Also delete the FAILED / CANCELLED jobs that pin it (listed in the event).")
def recipes_delete_draft(recipe_id, version, why, dry_run, yes, with_history):
    """Delete a DRAFT Recipe version nothing uses (owner / maintainer only).

    Refused for a tested / live / retired version, from a task process, and
    while a test run, Made item, Make job, test batch or open gate uses it —
    each one is named. --with-history deletes failed / cancelled jobs that pin
    it together with the draft. One recipe_events row (draft_deleted) records it."""
    import getpass

    from okuro.ai_models import recipes as R

    kw = dict(why=why, actor=f"cli:{getpass.getuser()}", surface="cli",
              with_history=with_history)
    try:
        plan = R.delete_draft(recipe_id, version, dry_run=True, **kw)
        row = plan["row"]
        console.print(kv_table([
            ("recipe", f"{recipe_id} v{version} ({row['status']})"), ("runner", row["runner"]),
            ("modes", ", ".join(row["modes"]) or "all"),
            ("graph per mode", ", ".join(row["graphs"]) or "—"),
            ("created", f"{row['created_at']} by {row['created_by'] or '—'}"),
            ("later versions naming it", ", ".join(f"v{v}" for v in plan["superseded_by"])
             or "—"),
            ("references", "none" if not plan["history"] else
             f"{len(plan['history'])} failed / cancelled job(s) — deleted with it"),
        ], title="Delete draft"))
        if dry_run:
            ok("dry run — nothing deleted")
            return
        if not yes and not click.confirm(f"Delete {recipe_id} v{version}?", default=False):
            fail("nothing deleted")
            sys.exit(1)
        out = R.delete_draft(recipe_id, version, **kw)
    except (R.RecipeError, R.DecisionRefused) as exc:
        fail(str(exc))
        sys.exit(1)
    ok(f"{recipe_id} v{version} deleted (event {out['event_id']})")


@recipes.command("export")
@click.argument("recipe_id")
@click.option("--version", type=int)
@click.option("-o", "--out", type=click.Path(dir_okay=False), help="Write to a file.")
def recipes_export(recipe_id, version, out):
    """Export versions + test runs as JSON (okuro-recipe/1)."""
    from okuro.ai_models import recipes as R

    try:
        doc = R.export_recipe(recipe_id, version)
    except R.RecipeError as exc:
        fail(str(exc))
        sys.exit(1)
    text = json.dumps(doc, indent=2, default=str)
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text)
        ok(f"wrote {out}")
    else:
        click.echo(text)


@recipes.command("import")
@click.argument("path", type=click.Path(exists=True, dir_okay=False))
def recipes_import(path):
    """Import an export as NEW draft versions (never live)."""
    from okuro.ai_models import recipes as R

    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    try:
        rows = R.import_recipe(doc, created_by="cli")
    except R.RecipeError as exc:
        fail(str(exc))
        sys.exit(1)
    for r in rows:
        ok(f"{r['id']} v{r['version']} ({r['status']})")


def _settings_text(ex: dict) -> str:
    keys = ("steps", "cfg", "sampler", "scheduler", "shift", "width", "height", "frames", "fps")
    return " ".join(f"{k}={ex[k]}" for k in keys if ex.get(k) is not None)


@recipes.command("verdicts")
@click.argument("recipe_id")
@click.option("--version", type=int, help="Only this version.")
@click.option("--batch", help="Only one compare batch (its group id).")
@click.option("--json", "as_json", is_flag=True)
def recipes_verdicts(recipe_id, version, batch, as_json):
    """Per result: version, words, rating, comment and the settings that ran."""
    from okuro.ai_models import recipes as R

    rows = R.verdicts(recipe_id, version, batch=batch)
    if as_json:
        click.echo(json.dumps(rows, indent=2, default=str))
        return
    if not rows:
        console.print("No results for this Recipe yet.")
        return
    rating = {1: "liked", -1: "not liked"}
    console.print(data_table(
        ["v", "words", "seed", "rating", "comment", "settings", "asset"],
        [[str(r["version"]), (r["words"] or "")[:60], str(r["seed"] or ""),
          rating.get(r["rating"], "—"), r["comment"] or "—", _settings_text(r["executed"]),
          r["asset_id"]] for r in rows],
        title=f"Verdicts · {recipe_id}" + (f" v{version}" if version is not None else "")))


def _no_translation(rec: dict, quality, words: str) -> dict:
    """A dry run never calls the translator (it would remember its answer)."""
    return {"words": words, "sent": "", "translated": False}


@recipes.command("golden")
@click.argument("recipe_id")
@click.option("--version", type=int, required=True, help="The version (explicit).")
@click.option("--write", is_flag=True, help="Store it. Default: build and print, write nothing.")
@click.option("--replace", default="",
              help="With --write: the reason to replace the version's existing golden set.")
@click.option("--json", "as_json", is_flag=True)
def recipes_golden(recipe_id, version, write, replace, as_json):
    """A version's GOLDEN SET for the acceptance job (okuro-produce P3a).

    Per quality, the inputs + seeds of its last passing test batch, with the
    words each run's model got AS THAT RUN RECORDED THEM (acceptance replays
    them; the translator never runs again). Built from the store's own
    records. --write stores it — never over an existing set without
    --replace. A dry run never calls the translator: an input whose words
    were not recorded shows as "not recorded" and is translated once on
    --write."""
    from okuro.ai_models import recipes as R
    from okuro.jobs import acceptance as A

    try:
        golden = (A.store_golden(recipe_id, version, replace=replace) if write
                  else A.build_golden(recipe_id, version, translate=_no_translation))
    except R.RecipeError as exc:
        fail(str(exc))
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(golden, indent=2, default=str))
        return
    src = golden.get("built_from") or {}
    console.print(kv_table([
        ("recipe", f"{recipe_id} v{version}"), ("built", str(golden.get("built_at"))),
        ("from", ", ".join(f"{q}: {b}" for q, b in (src.get("by_quality") or {}).items())),
        ("inputs", str(len(golden.get("inputs") or []))),
        ("write", "stored" if write else "dry run — nothing written (--write stores it)"),
    ], title="Golden set"))
    console.print(data_table(
        ["n", "quality", "seed", "words", "picture", "model's words", "by", "reference"],
        [[str(g["n"]), g["quality"], str(g["seed"]), (g.get("words") or "")[:50],
          "yes" if g.get("image") else "—",
          f"{len(g['sent'])} chars" if g.get("recorded") else "not recorded",
          str(g.get("by") or "—"),
          str((g.get("reference") or {}).get("judged") or "—")]
         for g in golden.get("inputs") or []], title="Inputs"))


@recipes.command("regression")
@click.option("--arch", required=True, help="The GPU arch whose base image changed (ada | bw).")
@click.option("--family", default="comfyui", show_default=True,
              type=click.Choice(["comfyui", "pyapp", "llama"]))
@click.option("--json", "as_json", is_flag=True)
def recipes_regression(arch, family, as_json):
    """What a base change on ARCH does with every live Recipe (acceptance,
    P3a): re-run, cannot be re-run (what to do), or not reached (why).
    Read-only."""
    from okuro.jobs import acceptance as A

    sel = A.regression_set(arch, family=family)
    if as_json:
        click.echo(json.dumps(sel, indent=2, default=str))
        return
    rows = [[t["recipe_id"], str(t["version"]), t["arch"] or "unpinned", "re-run"]
            for t in sel["targets"]]
    rows += [[s["recipe_id"], str(s["version"]), s.get("arch") or "unpinned", s["why"]]
             for s in sel["skipped"] + sel["others"]]
    console.print(data_table(["Recipe", "v", "arch", "what happens"], rows,
                             title=f"Regression set · {family} base on {arch}"))


@recipes.command("test-items")
@click.argument("recipe_id")
@click.option("--versions", required=True, help="Comma list of versions to test, e.g. 4,5,6.")
@click.option("--quality", type=click.Choice(["quick", "best"]), default="quick")
@click.option("--test-set", "test_set", type=click.Path(dir_okay=False),
              help="A test-set.json (okuro-recipe-testset/1). Default: the Module's fixed one.")
@click.option("--mode", help="Only a fixed test set for this mode (e.g. i2v).")
@click.option("--limit", type=int, help="At most this many runs.")
@click.option("--batch", help="Batch id (default: the job's own).")
@click.option("--out", required=True, type=click.Path(dir_okay=False),
              help="Where the test_batch job's args file goes.")
@click.option("--sweep", is_flag=True,
              help="Lever proof sweep of ONE version: per selected lever low · default · "
                   "high x 2 inputs x 1 seed, Quick only, at most 4 levers.")
@click.option("--levers", "lever_ids", help="With --sweep: only these lever ids (comma list).")
def recipes_test_items(recipe_id, versions, quality, test_set, mode, limit, batch, out,
                       sweep, lever_ids):
    """Build a test_batch job's runs from a Module's test set (O9).

    Start pictures become Made assets FIRST (uploaded once per file); a picture
    that cannot be read fails here, before any GPU time is spent. An entry may
    carry "format": {"seconds": 9}: the run asks for it; a value a tested
    version cannot make (its settings.format_bounds) fails here, naming it.
    --sweep builds the lever sweep instead (Recipe levers W2, decision D4)."""
    from pathlib import Path

    from okuro.ai_models import recipe_testset as T
    from okuro.ai_models import recipes as R

    rec = R.get(recipe_id)
    if rec is None:
        fail(f"no recipe {recipe_id}")
        sys.exit(1)
    if sweep:
        _sweep_items(recipe_id, versions, quality, test_set, mode, batch, out, lever_ids)
        return
    try:
        vs = [int(v) for v in versions.split(",") if v.strip()]
        for v in vs:
            if R.get(recipe_id, v) is None:
                raise ValueError(f"{recipe_id} has no version {v}")
        path = Path(test_set) if test_set else T.find_test_set(rec["module"], mode)
        if path is None:
            raise ValueError(f"no fixed test set for Module {rec['module']} — write one "
                             f"({T.FORMAT}) and pass --test-set")
        ts = T.load_test_set(path)
        cache = T.load_cache(Path(out))
        items = T.build_items(ts, recipe_id, vs, quality=quality, limit=limit, cache=cache)
        T.save_cache(Path(out), cache)
        T.write_args(Path(out), items, batch=batch)
    except ValueError as exc:
        fail(str(exc))
        sys.exit(1)
    click.echo(json.dumps({"out": str(out), "test_set": str(path), "runs": len(items),
                           "versions": vs, "quality": quality,
                           "pictures": sorted({i["image"] for i in items if i.get("image")})},
                          indent=2))


def _sweep_items(recipe_id, versions, quality, test_set, mode, batch, out, lever_ids):
    """``test-items --sweep``: the lever sweep of one Recipe version."""
    from pathlib import Path

    from okuro.ai_models import recipe_testset as T
    from okuro.ai_models import recipes as R
    from okuro.ai_models.levers import sweep as SW

    try:
        vs = [int(v) for v in versions.split(",") if v.strip()]
        if len(vs) != 1:
            raise ValueError("--sweep proves the levers of ONE version: --versions N")
        if quality != SW.QUALITY:
            raise ValueError("a lever sweep runs Quick only (owner decision D4) — never Best")
        rec = R.get(recipe_id, vs[0])
        if rec is None:
            raise ValueError(f"{recipe_id} has no version {vs[0]}")
        path = Path(test_set) if test_set else T.find_test_set(rec["module"], mode)
        if path is None:
            raise ValueError(f"no fixed test set for Module {rec['module']} — write one "
                             f"({T.FORMAT}) and pass --test-set")
        ts = T.load_test_set(path)
        cache = T.load_cache(Path(out))
        inputs = []
        for pic in (ts.get("pictures") or [])[:SW.MAX_INPUTS]:
            inp = {"words": pic["prompt"], "image": T.made_asset(pic, cache=cache)}
            if pic.get("reference"):
                inp["reference"] = pic["reference"]
            inputs.append(inp)
        for pr in ts.get("prompts") or []:
            inputs.append({k: pr[k] for k in ("reference",) if pr.get(k)} | {"words": pr["prompt"]})
        # only inputs of a mode this version declares (a sweep proves levers,
        # not modes: a missing mode is not refused here)
        keep = T.inputs_of_declared_modes(recipe_id, vs[0], inputs, every_mode=False)
        inputs = [inp for i, inp in enumerate(inputs) if i in keep]
        plan = SW.plan_sweep(rec, inputs, int(ts["seeds"][0]),
                             wanted=[x.strip() for x in (lever_ids or "").split(",") if x.strip()])
        T.save_cache(Path(out), cache)
        T.write_args(Path(out), plan["items"], batch=batch)
    except (ValueError, SW.SweepError) as exc:
        fail(str(exc))
        sys.exit(1)
    click.echo(json.dumps({"out": str(out), "test_set": str(path), "runs": len(plan["items"]),
                           "version": vs[0], "quality": SW.QUALITY, "sweep": True,
                           "levers": [{"id": p["id"], "default": p["default"],
                                       "values": [v["value"] for v in p["values"]]}
                                      for p in plan["levers"]],
                           "not_swept": plan["not_swept"],
                           "inputs_used": plan["inputs_used"]}, indent=2, default=str))


@recipes.command("research-check")
@click.argument("report", type=click.Path(dir_okay=False))
def recipes_research_check(report):
    """okuro's check of an onboarding run's research (the research contract):
    five points — what the model is, how it reads words, what its makers say,
    what it cannot do, how it runs here — each with its source and the date
    it was read, or NOT FOUND with where it was looked for. Exit 0 = PASS."""
    from pathlib import Path

    from okuro.ai_models import research_check as RC

    try:
        text = Path(report).read_text(encoding="utf-8")
    except OSError as exc:
        fail(f"cannot read {report}: {exc}")
        sys.exit(1)
    result = RC.check(text)
    click.echo(RC.render(result))
    sys.exit(0 if result["passed"] else 1)


@recipes.command("harvest")
@click.argument("recipe_id")
@click.option("--version", type=int, help="A version (default: live, else newest).")
@click.option("--dry-run", is_flag=True, help="Harvest and print; write nothing.")
@click.option("--json", "as_json", is_flag=True, help="Every row as JSON.")
@click.option("--refresh-from", "refresh_from",
              help="First cache /object_info from this ALREADY RUNNING ComfyUI "
                   "(e.g. http://127.0.0.1:13103). Never starts one.")
def recipes_harvest(recipe_id, version, dry_run, as_json, refresh_from):
    """The ParamSpec rows of one Recipe version (Recipe levers W1).

    A draft gets its harvest in place; a tested / live version is immutable,
    so the harvest lands in a NEW draft version. --dry-run writes nothing."""
    from collections import Counter

    from okuro.ai_models.levers import object_info as OI
    from okuro.ai_models.levers.harvest import HarvestError, harvest_and_store

    try:
        if refresh_from:
            r = OI.refresh_cache(refresh_from)
            ok(f"object_info cached: {r['key']} ({r['nodes']} nodes)")
        out = harvest_and_store(recipe_id, version, dry_run=dry_run, created_by="cli")
    except (HarvestError, OI.CatalogError) as exc:
        fail(str(exc))
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(out, indent=2, default=str))
        return
    rep, rows = out["report"], out["rows"]
    kinds = Counter(r["path"].split(":", 1)[0] for r in rows)
    console.print(kv_table([
        ("recipe", f"{rep['recipe_id']} v{rep['version']}"), ("runner", rep["runner"]),
        ("adapter", rep["adapter"]), ("catalogue", str(rep.get("catalogue") or "—")),
        ("rows", f"{len(rows)} (" + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items()))
         + ")"),
        ("unknown classes", ", ".join(rep.get("unknown_classes") or []) or "—"),
        ("write", "dry run — nothing written" if dry_run else
         f"{out['written']['mode']} -> v{out['written']['version']}"),
    ], title="Harvest"))
    console.print(data_table(
        ["path", "type", "range / options", "default", "control"],
        [[r["path"], r["type"],
          (f"{r['min']}..{r['max']}" if r["type"] in ("int", "float") else
           (", ".join(map(str, r["options"][:6])) + (" …" if len(r["options"]) > 6 else "")
            if r.get("options") else "—")),
          str(r["default"]), r["control"]] for r in rows], title="ParamSpec rows"))


@recipes.command("vocab")
@click.argument("module", required=False)
@click.option("--json", "as_json", is_flag=True)
def recipes_vocab(module, as_json):
    """A Module's lever vocabulary (all Modules without an argument)."""
    from okuro.ai_models import recipes as R

    mods = [module] if module else [m["id"] for m in R.list_modules()]
    try:
        docs = [R.lever_vocab(m) for m in mods]
    except R.RecipeError as exc:
        fail(str(exc))
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(docs if not module else docs[0], indent=2, default=str))
        return
    console.print(data_table(
        ["module", "terms", "confirmed"],
        [[d["module"], ", ".join(t["term"] for t in d["terms"]) or "—",
          d["confirmed_at"] or "no"] for d in docs], title="Lever vocabulary"))


@recipes.command("vocab-confirm")
@click.argument("module")
def recipes_vocab_confirm(module):
    """The owner confirms a Module's lever vocabulary (once per Module)."""
    from okuro.ai_models import recipes as R

    try:
        doc = R.confirm_lever_vocab(module, R.owner_token("cli"), surface="cli", actor="owner")
    except (R.RecipeError, R.DecisionRefused) as exc:
        fail(str(exc))
        sys.exit(1)
    ok(f"{module}: {len(doc['terms'])} terms confirmed at {doc['confirmed_at']}")


@recipes.command("levers")
@click.argument("recipe_id")
@click.option("--version", type=int, help="A version (default: live, else newest).")
@click.option("--file", "path", type=click.Path(exists=True, dir_okay=False),
              help="Write these levers (a JSON list) into the DRAFT version.")
@click.option("--json", "as_json", is_flag=True)
def recipes_levers(recipe_id, version, path, as_json):
    """Research a version's levers (Recipe levers W2, package 2.2).

    Without --file: the harvested parameter rows, the Module's vocabulary
    terms and the version's levers — what research picks from. With --file:
    store the levers (4-7, each mapped to a term, values inside the harvested
    range); the store validates them and refuses what does not fit."""
    from okuro.ai_models import recipes as R

    rec = R.get(recipe_id, version)
    if rec is None:
        fail(f"no recipe {recipe_id}" + (f" v{version}" if version else ""))
        sys.exit(1)
    if path:
        try:
            levers = json.loads(open(path, encoding="utf-8").read())
            row = R.write_levers(recipe_id, rec["version"], levers, created_by="cli")
        except (ValueError, R.RecipeError) as exc:
            fail(str(exc))
            sys.exit(1)
        ok(f"{recipe_id} v{row['version']}: {len(row['levers'])} levers stored — "
           + ", ".join(lv["id"] for lv in row["levers"]))
        return
    vocab = R.lever_vocab(rec["module"])
    if as_json:
        click.echo(json.dumps({"recipe_id": recipe_id, "version": rec["version"],
                               "status": rec["status"], "harvest": rec.get("harvest") or [],
                               "vocab": vocab, "levers": rec.get("levers") or [],
                               "lever_defaults": rec.get("lever_defaults") or {}},
                              indent=2, default=str))
        return
    console.print(kv_table([
        ("recipe", f"{recipe_id} v{rec['version']} ({rec['status']})"),
        ("harvest", f"{len(rec.get('harvest') or [])} rows"
                    + ("" if rec.get("harvest") else
                       f" — run `okuro recipes harvest {recipe_id} --version {rec['version']}`")),
        ("vocabulary", ", ".join(t["term"] for t in vocab["terms"]) or "none"),
        ("confirmed", vocab["confirmed_at"] or "no (draft)"),
    ], title="Levers"))
    console.print(data_table(
        ["path", "type", "range / options", "default", "description"],
        [[r["path"], r["type"],
          (f"{r['min']}..{r['max']}" if r["type"] in ("int", "float") else
           ", ".join(map(str, (r.get("options") or [])[:6])) or "—"),
          str(r["default"]), str(r.get("description") or "")[:60]]
         for r in rec.get("harvest") or []], title="Harvested parameters"))
    if rec.get("levers"):
        console.print(data_table(
            ["id", "term", "label", "targets", "values", "status"],
            [[lv["id"], lv["term"], lv["label"], ", ".join(lv["targets"]),
              json.dumps(lv.get("values")), (lv.get("effect") or {}).get("status", "")]
             for lv in rec["levers"]], title="Levers"))


@recipes.command("vocab-draft")
@click.argument("module")
@click.option("--force", is_flag=True, help="Replace terms the Module already has.")
def recipes_vocab_draft(module, force):
    """Draft a lever vocabulary for a Module that has none (W2): the terms of
    the seed Module making the same output kind. Unconfirmed until
    `okuro recipes vocab-confirm`."""
    from okuro.ai_models import recipes as R

    try:
        doc = R.draft_lever_vocab(module, force=force, actor="cli")
    except R.RecipeError as exc:
        fail(str(exc))
        sys.exit(1)
    if doc.get("drafted_from") is None:
        ok(f"{module} already has {len(doc['terms'])} terms — nothing drafted (--force replaces)")
        return
    ok(f"{module}: {len(doc['terms'])} draft terms from {doc['drafted_from']} — "
       + ", ".join(t["term"] for t in doc["terms"]) + " (unconfirmed)")


#: The bundled flow `okuro recipes discover` starts (workflow_defs/lever-discovery.yaml).
DISCOVERY_FLOW = "lever-discovery"


def discover(recipe_id: str, version=None, *, dry_run: bool = False, start=None,
             harvest=None) -> dict:
    """Lever discovery for an EXISTING Recipe (W2 2.6, the W3 backfill path):
    harvest (a tested / live version -> a NEW draft copying it, a draft in
    place), then start the bundled `lever-discovery` flow on that draft —
    research (4-7 levers) -> lever sweep (Quick) -> the owner curates at the
    keep question -> make live (his answer only). ``dry_run`` writes and
    starts nothing. Returns ``{recipe_id, version, harvest, started}``."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.levers.harvest import harvest_and_store

    rec = R.get(recipe_id, version)
    if rec is None:
        raise R.RecipeError(f"no recipe {recipe_id}" + (f" v{version}" if version else ""))
    got = (harvest or harvest_and_store)(recipe_id, rec["version"], dry_run=dry_run,
                                         created_by="discover")
    target = (got.get("written") or {}).get("version") or rec["version"]
    params = {"recipe_id": recipe_id, "version": str(target)}
    out = {"recipe_id": recipe_id, "from_version": rec["version"], "version": target,
           "harvest": {"rows": len(got.get("rows") or []),
                       "mode": (got.get("written") or {}).get("mode")
                       or got.get("would_write")},
           "params": params, "started": None}
    if dry_run:
        return out
    from okuro.orchestrator.workflow_start import start_workflow
    from okuro.orchestrator.workflow_store import install_bundled_workflows

    install_bundled_workflows()          # installs a missing shipped flow, never overwrites
    out["started"] = (start or start_workflow)(
        DISCOVERY_FLOW, params, title=f"Lever discovery: {recipe_id} v{target}")
    return out


@recipes.command("discover")
@click.argument("recipe_id")
@click.option("--version", type=int, help="Start from this version (default: live, else newest).")
@click.option("--dry-run", is_flag=True, help="Harvest and plan; write and start nothing.")
@click.option("--json", "as_json", is_flag=True)
def recipes_discover(recipe_id, version, dry_run, as_json):
    """Find, prove and curate the levers of an existing Recipe (W2 2.6):
    harvest -> research -> lever sweep -> your curation -> make live."""
    from okuro.ai_models import recipes as R
    from okuro.ai_models.levers.harvest import HarvestError

    try:
        out = discover(recipe_id, version, dry_run=dry_run)
    except (HarvestError, R.RecipeError, ValueError, RuntimeError) as exc:
        fail(str(exc))
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(out, indent=2, default=str))
        return
    st = out["started"] or {}
    console.print(kv_table([
        ("recipe", f"{recipe_id} v{out['from_version']} -> v{out['version']}"),
        ("harvest", f"{out['harvest']['rows']} rows ({out['harvest']['mode']})"),
        ("run", "dry run — nothing written or started" if dry_run else
         f"{st.get('task_id')} {st.get('url') or ''}"),
    ], title="Lever discovery"))


@recipes.command("translate")
@click.argument("recipe_id")
@click.argument("words")
@click.option("--version", type=int, help="A version (default: live, else newest).")
@click.option("--quality", type=click.Choice(["quick", "best"]), default="quick",
              help="Which fixed rewrite follows the translation (default quick).")
@click.option("--mode", help="The mode the test run will be (default: the words-alone mode).")
@click.option("--json", "as_json", is_flag=True)
def recipes_translate(recipe_id, words, version, quality, mode, as_json):
    """DRY RUN of a Recipe version's translator (WP A6b): the words its model
    would get — no lease, no GPU, the model never runs — and the translator's
    own lines (aspect, params, a "words too weak" notice). It never replaces
    remembered words: words that have them get them back and no one is asked;
    other words are translated once and remembered, so the next test batch of
    this version with the same words and mode gets exactly these words."""
    from okuro.ai_models import recipes as R
    from okuro.inference.recipe_translator import TranslatorFailed, dry_run
    from okuro.media.module_runner import RunRefused

    try:
        out = dry_run(recipe_id, words, version=version, quality=quality, mode=mode)
    except (R.RecipeError, RunRefused, TranslatorFailed, ValueError) as exc:
        fail(str(exc))
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(out, indent=2, default=str, ensure_ascii=False))
        return
    tr = out.get("translator") or {}
    route = f"{tr.get('provider')} / {tr.get('model') or '—'}" if tr else "—"
    by = ("its driver makes the words (the translator does not run)" if out.get("by")
          else "the translator" if out["translated"] else "no translator (fixed rewrite only)")
    console.print(kv_table([
        ("recipe", f"{out['recipe']} v{out['version']} ({out['status']})"),
        ("mode", str(out.get("mode") or "—")), ("quality", out["quality"]),
        ("words", out["words"]), ("by", by),
        ("model gets", out["sent"] if out.get("sent") is not None else out.get("why") or "—"),
        *([("translator's words", out["translation"])] if out.get("translation") else []),
        ("route", route + ("" if not tr else
                           " (deterministic)" if tr.get("deterministic") else
                           " (samples freely: the memo keeps these words)")),
        ("aspect", str(out.get("aspect") or "—")),
        ("params", json.dumps(out["params"]) if out.get("params") else "—"),
        ("words too weak", out.get("notice") or "—"),
        ("memo", {"remembered": "remembered already — given back, nothing asked or written",
                  "seeded": "seeded — the next test batch with these words gets them"}.get(
                      out["memo"], "nothing remembered")),
    ], title="Translator dry run"))
