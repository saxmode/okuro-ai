# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro release — stage, gate and commit a release-by-export. Never pushes.
# index:
#   imports
#   def _print_results
#   def _receipt
#   def _version
#   def release
#   def release_export
#   def release_gates
#   def release_commit_cmd
#   def release_verify_push
#   def release_bump
#   def release_owner_baseline
# AGENT_HEADER_END -->
"""okuro release — the public repo is GENERATED, never pushed from here.

    okuro release export  --out DIR [--ref HEAD] [--no-smoke]
    okuro release gates   DIR [--no-smoke]
    okuro release commit  --export DIR --release-repo DIR --source-sha SHA
    okuro release verify-push [--repo CLONE] [--ref HEAD] [--frozen-sha SHA]
    okuro release bump    X.Y.Z [--repo DIR]
    okuro release owner-baseline EXPORT_DIR

``bump`` is the ONE writer of the version: pyproject.toml is the source of
truth and every other site (``__init__``, README badge, frontend package)
is rewritten from the same argument — see okuro.release.version.
``owner-baseline`` re-pins the owner-residue ratchet from a measured export;
the gate only ever lets that number fall.

``commit`` re-runs EVERY gate (install-smoke and spend included, not
skippable) before it
writes the synthetic append-only commit. The push that follows is a human
act: push-audit protocol + explicit approval — and ``verify-push``, which
the release clone's pre-push hook runs on the pushed commit.

EVERY GATE RUN NAMES ITS BYTES. ``export``, ``gates`` and ``commit`` record
the digest of the tree they judged (receipt.tree_digest); ``export`` and
``commit`` also keep it per source sha. ``commit`` refuses an export dir
whose bytes are not the recorded export of ``--source-sha`` — before this the
sha was typed and never compared with anything (audit S4).
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import click

from .output import console, ok, fail, heading


def _print_results(results) -> int:
    total = 0
    for gate, findings in results.items():
        if findings:
            fail(f"{gate}: {len(findings)} finding(s)")
            for f in findings[:25]:
                console.print(f"    {f.path} — {f.detail}")
            if len(findings) > 25:
                console.print(f"    … and {len(findings) - 25} more")
            total += len(findings)
        else:
            ok(f"{gate}: clean")
    return total


def _receipt(results, *, smoke_ran: bool, command: str, export_dir: Path,
             source_sha: str | None = None, release_commit: str | None = None,
             tree: dict | None = None, record: bool = False) -> None:
    """Leave the run's receipt ($OKURO_HOME/gates/release.json) and, with
    ``record``, the per-sha record beside it. The receipt never decides the
    release — the exit code does — so a failed write is a warning. The
    per-sha record DOES feed later checks (commit, verify-push), but a
    missing one makes them refuse, never pass."""
    from okuro.release.receipt import build_receipt, is_full_sha, write_export_record, write_receipt

    try:
        version = _version(Path(export_dir))
    except Exception:  # noqa: BLE001 — an export without a readable pyproject
        version = None
    receipt = build_receipt(
        results, smoke_ran=smoke_ran, command=command, export_dir=Path(export_dir).resolve(),
        source_sha=source_sha, version=version, release_commit=release_commit, tree=tree,
    )
    try:
        path = write_receipt(receipt)
        console.print(f"  receipt → {path}")
    except Exception as exc:  # noqa: BLE001
        console.print(f"  (receipt not written: {type(exc).__name__}: {exc})")
    if record and is_full_sha(source_sha):
        try:
            console.print(f"  record  → {write_export_record(receipt)}")
        except Exception as exc:  # noqa: BLE001
            console.print(f"  (record not written: {type(exc).__name__}: {exc})")


def _tree(export_dir: Path) -> dict:
    from okuro.release.receipt import tree_digest

    tree = tree_digest(export_dir)
    console.print(f"  tree {tree['sha256'][:16]} · {tree['files']} files")
    return tree


def _version(export_dir: Path) -> str:
    """The SSOT value — the same site okuro.release.version.SSOT names."""
    pyproject = export_dir / "pyproject.toml"
    with open(pyproject, "rb") as fh:
        return tomllib.load(fh)["project"]["version"]


@click.group()
def release():
    """Generate and verify the public release repo (release-by-export)."""


@release.command("export")
@click.option("--out", required=True, type=click.Path(path_type=Path),
              help="Destination directory for the staged export (must be empty).")
@click.option("--ref", default="HEAD", show_default=True,
              help="Committed ref to export — the object DB is read, never the worktree.")
@click.option("--repo", default=".", type=click.Path(path_type=Path),
              help="Dev repo root.")
@click.option("--no-smoke", is_flag=True,
              help="Skip the two slow gates, install-smoke and spend (iteration "
                   "aid; `release commit` will refuse such a verdict).")
def release_export(out: Path, ref: str, repo: Path, no_smoke: bool):
    """Stage the manifest surface of REF into OUT, then run every gate."""
    from okuro.release.export import ExportError, stage_export
    from okuro.release.gates import run_gates, verdict

    heading("release export")
    try:
        result = stage_export(repo, out, ref)
    except ExportError as exc:
        fail(str(exc))
        raise SystemExit(1)
    ok(f"staged {len(result.files)} files from {result.source_sha[:12]} → {out}")

    tree = _tree(out)
    results = run_gates(out, smoke=not no_smoke)
    findings = _print_results(results)
    _receipt(results, smoke_ran=not no_smoke, command="export", export_dir=out,
             source_sha=result.source_sha, tree=tree, record=True)
    if verdict(results, smoke_ran=not no_smoke):
        ok(f"ALL GATES PASS — exportable. Source sha {result.source_sha[:12]}")
        return
    if no_smoke and findings == 0:
        fail("gates clean but install-smoke was SKIPPED — not a committable verdict")
    else:
        if no_smoke:
            console.print("  (install-smoke was skipped — this verdict cannot be committed)")
        fail(f"{findings} finding(s) — this export must not leave the machine")
    raise SystemExit(1)


@release.command("gates")
@click.argument("export_dir", type=click.Path(exists=True, path_type=Path))
@click.option("--no-smoke", is_flag=True,
              help="Skip the two slow gates, install-smoke and spend.")
def release_gates(export_dir: Path, no_smoke: bool):
    """Re-run the exit gates over an already-staged export."""
    from okuro.release.gates import run_gates, verdict

    heading("release gates")
    tree = _tree(export_dir)
    results = run_gates(export_dir, smoke=not no_smoke)
    findings = _print_results(results)
    # No source sha: a staged directory does not record which commit it came
    # from, and the receipt says "unknown" rather than guess. No per-sha
    # record either, for the same reason.
    _receipt(results, smoke_ran=not no_smoke, command="gates", export_dir=export_dir, tree=tree)
    if verdict(results, smoke_ran=not no_smoke):
        ok("ALL GATES PASS")
        return
    fail(f"{findings} finding(s)" + (" (smoke skipped)" if no_smoke else ""))
    raise SystemExit(1)


@release.command("commit")
@click.option("--export", "export_dir", required=True,
              type=click.Path(exists=True, path_type=Path),
              help="A staged export directory (from `okuro release export`).")
@click.option("--release-repo", required=True,
              type=click.Path(exists=True, path_type=Path),
              help="Local clone of the release repo.")
@click.option("--source-sha", required=True,
              help="The full dev-repo sha this export was staged from (recorded in the "
                   "commit; checked against the export's record).")
def release_commit_cmd(export_dir: Path, release_repo: Path, source_sha: str):
    """Gate (fully — smoke not skippable), then write the append-only release commit.

    Refuses an export dir whose bytes are not the recorded export of
    --source-sha, and a clone whose HEAD is not origin/main. Does NOT push.
    Push-audit protocol + explicit approval come first; the pre-push hook
    then runs verify-push.
    """
    from okuro.release.gates import run_gates, verdict
    from okuro.release.publish import PublishError, release_commit
    from okuro.release.receipt import is_full_sha, read_export_record

    heading("release commit")
    source_sha = source_sha.strip().lower()
    if not is_full_sha(source_sha):
        fail(f"--source-sha {source_sha!r} is not a full 40-character sha")
        raise SystemExit(1)
    tree = _tree(export_dir)
    record = read_export_record(source_sha)
    if record is None or record.get("tree_sha256") != tree["sha256"]:
        why = ("no export of it is recorded" if record is None
               else f"its recorded export is tree {str(record.get('tree_sha256'))[:16]} "
                    f"({record.get('export_dir')})")
        fail(f"{export_dir} is not the export of {source_sha[:12]} — {why}. "
             f"Stage it: okuro release export --ref {source_sha} --out <empty dir>")
        raise SystemExit(1)
    ok(f"export dir = the recorded export of {source_sha[:12]}")
    # The clone checks run again inside release_commit (the seam every caller
    # crosses); here they only refuse BEFORE an hour of gates, not after.
    from okuro.release.publish import assert_hooks_current, assert_on_public_tip

    try:
        assert_on_public_tip(Path(release_repo))
        assert_hooks_current(Path(release_repo))
    except PublishError as exc:
        fail(str(exc))
        raise SystemExit(1)

    results = run_gates(export_dir, smoke=True)
    if not verdict(results, smoke_ran=True):
        _print_results(results)
        _receipt(results, smoke_ran=True, command="commit", export_dir=export_dir,
                 source_sha=source_sha, tree=tree, record=True)
        fail("gates failed — refusing to commit")
        raise SystemExit(1)
    ok("all gates pass")

    try:
        sha = release_commit(
            export_dir, release_repo,
            source_sha=source_sha, version=_version(Path(export_dir)),
        )
    except PublishError as exc:
        # The gates passed; the commit did not happen — the receipt says both.
        _receipt(results, smoke_ran=True, command="commit", export_dir=export_dir,
                 source_sha=source_sha, tree=tree, record=True)
        fail(str(exc))
        raise SystemExit(1)
    _receipt(results, smoke_ran=True, command="commit", export_dir=export_dir,
             source_sha=source_sha, release_commit=sha, tree=tree, record=True)
    ok(f"release commit {sha[:12]} written to {release_repo}")
    console.print("  NOT pushed. Next: push-audit protocol, then explicit approval;")
    console.print(f"  the pre-push hook runs: okuro release verify-push --repo {release_repo}")


@release.command("verify-push")
@click.option("--repo", "clone", default=".", show_default=True,
              type=click.Path(exists=True, file_okay=False, path_type=Path),
              help="The release clone.")
@click.option("--ref", default="HEAD", show_default=True,
              help="The commit about to be pushed.")
@click.option("--remote", default="origin", show_default=True,
              help="Remote name or URL the push goes to — its main is fetched first.")
@click.option("--frozen-sha", default=None,
              help="The full dev sha the release was frozen at. Default: the gates' receipt.")
def release_verify_push(clone: Path, ref: str, remote: str, frozen_sha: str | None):
    """Refuse unless the commit about to be pushed is exactly the gated release.

    \b
    one-commit  exactly 1 commit on top of the remote main (fetched now)
    source-sha  its Source-sha line = the frozen sha
    hooks       the clone's hooks = the current setup-git-guards render
    identical   git archive of it = the gated export of the frozen sha
    gates       that archive passes EVERY gate, smoke and spend on

    The release clone's pre-push hook runs this on the pushed commit.
    """
    from okuro.release.push_check import verify_push

    heading("release verify-push")
    report = verify_push(clone, ref=ref, remote=remote, frozen_sha=frozen_sha)
    console.print(f"  commit {report.commit or '?'}")
    console.print(f"  frozen {report.frozen_sha or '?'} ({report.frozen_from or 'unknown'})")
    for check in report.checks:
        line = f"{check.key}: {check.detail}"
        if check.ok is True:
            ok(line)
        elif check.ok is None:
            console.print(f"  – {line}")
        else:
            fail(line)
    if report.gate_results is not None and not report.passed:
        _print_results(report.gate_results)
    if report.passed:
        ok(f"PUSH VERIFIED — {report.commit[:12]} is the gated release of {report.frozen_sha[:12]}")
        return
    fail("push NOT verified — this commit must not leave the machine")
    raise SystemExit(1)


@release.command("bump")
@click.argument("new_version")
@click.option("--repo", default=".", type=click.Path(exists=True, path_type=Path),
              help="Dev repo root.")
def release_bump(new_version: str, repo: Path):
    """Set the version at EVERY site from one argument (pyproject is the SSOT).

    Rewrites only the version string inside each site; nothing else moves.
    Commit the result yourself — the bump is a write, not a release.
    """
    from okuro.release.version import SITES, bump, read_versions

    heading("release bump")
    try:
        changed = bump(repo, new_version)
    except (ValueError, FileNotFoundError) as exc:
        fail(str(exc))
        raise SystemExit(1)
    for site in SITES:
        mark = "rewritten" if site.path in changed else "already"
        console.print(f"    {site.path} — {mark} {new_version}")
    after = set(read_versions(repo).values())
    if after != {new_version}:
        fail(f"sites still disagree after bump: {sorted(map(str, after))}")
        raise SystemExit(1)
    ok(f"{len(changed)} site(s) rewritten; every site now states {new_version}")


@release.command("owner-baseline")
@click.argument("export_dir", type=click.Path(exists=True, path_type=Path))
def release_owner_baseline(export_dir: Path):
    """Re-pin the owner-residue ratchet from a staged export.

    Writes src/okuro/release/owner_baseline.json (dev-only; the manifest
    excludes it). Refuses to RAISE the pinned count — the ratchet only
    turns one way; a rise is a leak to fix, not a number to accept.
    """
    from okuro.release.gates import owner_findings, read_owner_baseline, write_owner_baseline

    heading("release owner-baseline")
    findings = owner_findings(export_dir)
    current = read_owner_baseline()
    if current is not None and len(findings) > current["total"]:
        fail(f"{len(findings)} owner finding(s) > pinned {current['total']} — "
             "the ratchet does not turn that way; sweep the new residue instead")
        for f in findings:
            console.print(f"    {f.path} — {f.detail}")
        raise SystemExit(1)
    path = write_owner_baseline(findings)
    ok(f"pinned {len(findings)} owner finding(s) in {path}")
