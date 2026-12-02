# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: the release push, checked — what `okuro release verify-push` and the release pre-push hook run.
# index:
#   imports
#   class PushCheckError / class Check / class PushReport
#   def _git
#   def fetch_remote_main
#   def check_one_commit
#   def source_sha_lines / def check_source_sha
#   def check_hooks
#   def archive_tree / def check_identical
#   def check_gates
#   def verify_push
# AGENT_HEADER_END -->
"""The release push, checked — not trusted.

Before this module nothing mechanical ran at push time (blind release audit
2026-11-25, finding B3): the public tip was a hand-written commit with no
Source-sha line, six commits titled ``release: okuro 3.0.0`` were public
because releases had stacked on unpushed ones, and the window between the
last gate run and the push held the probes and a day-long soak.

``verify_push`` runs in a RELEASE CLONE on the commit about to be pushed and
passes only when ALL of these hold:

  one-commit  after a fetch, the commit sits exactly one commit on top of
              the remote main — its only parent IS the remote tip
  source-sha  its one ``Source-sha:`` line is the frozen sha (passed in, or
              the gates' receipt)
  hooks       the clone's installed hooks are exactly what
              ``okuro setup-git-guards`` renders now
  identical   ``git archive <commit>`` is byte-identical to the gated export
              of the frozen sha (``receipt.tree_digest`` against its record)
  gates       that archive, re-gated with EVERY gate (smoke and spend on),
              passes

The cheap checks run first and all of them report; the gates (slow) run only
when every cheap check passed — an hour of gates cannot change a verdict a
one-second check already made.
"""

from __future__ import annotations

import re
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .receipt import (
    is_full_sha,
    read_export_record,
    read_receipt,
    tree_diff,
    tree_digest,
    tree_entries,
)

_SOURCE_SHA_LINE = re.compile(r"^Source-sha:[ \t]*(\S*)[ \t]*$", re.M)

#: Check keys, in the order they run and print.
ORDER = ("one-commit", "source-sha", "hooks", "identical", "gates")


class PushCheckError(RuntimeError):
    """A git step the check depends on failed — the check refuses."""


@dataclass
class Check:
    key: str
    ok: bool | None          # None = not run
    detail: str


@dataclass
class PushReport:
    commit: str | None
    frozen_sha: str | None
    frozen_from: str | None
    checks: list[Check] = field(default_factory=list)
    gate_results: dict | None = None

    @property
    def passed(self) -> bool:
        keys = [c.key for c in self.checks]
        return keys == list(ORDER) and all(c.ok is True for c in self.checks)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, errors="replace",
    )
    if proc.returncode != 0:
        raise PushCheckError(f"git {' '.join(args)}: {proc.stderr.strip() or proc.returncode}")
    return proc.stdout


# ── (a) exactly one commit on top of what is public ──────────────────────

def fetch_remote_main(clone: Path, remote: str) -> str:
    """Fetch ``remote``'s main and return its sha. ``remote`` is a remote
    name or a URL; a configured name also refreshes ``<remote>/main``."""
    _git(clone, "fetch", "--no-tags", "--quiet", remote, "refs/heads/main")
    return _git(clone, "rev-parse", "--verify", "FETCH_HEAD^{commit}").strip()


def check_one_commit(clone: Path, commit: str, remote: str) -> Check:
    try:
        tip = fetch_remote_main(clone, remote)
    except PushCheckError as exc:
        return Check("one-commit", False,
                     f"cannot fetch main from {remote} — what is public is unknown: {exc}")
    try:
        parents = _git(clone, "rev-list", "--parents", "-n", "1", commit).split()[1:]
        ahead = int(_git(clone, "rev-list", "--count", f"{tip}..{commit}").strip())
        behind = int(_git(clone, "rev-list", "--count", f"{commit}..{tip}").strip())
    except (PushCheckError, ValueError) as exc:
        return Check("one-commit", False, f"cannot place {commit[:12]} against {tip[:12]}: {exc}")
    where = f"{commit[:12]} vs {remote} main {tip[:12]}"
    if commit == tip:
        return Check("one-commit", False, f"{where}: nothing to push — the commit IS the remote tip")
    if parents == [tip]:
        return Check("one-commit", True, f"{where}: exactly 1 commit ahead, parent = the remote tip")
    if behind:
        return Check("one-commit", False,
                     f"{where}: {ahead} ahead, {behind} behind — the remote moved; this commit "
                     "is not on top of what is public")
    return Check("one-commit", False,
                 f"{where}: {ahead} commits ahead (parent {', '.join(p[:12] for p in parents) or 'none'}) "
                 "— every unpushed commit below this one would go public with it")


# ── (b) the commit names the frozen sha ──────────────────────────────────

def source_sha_lines(clone: Path, commit: str) -> list[str]:
    return _SOURCE_SHA_LINE.findall(_git(clone, "log", "-1", "--format=%B", commit))


def check_source_sha(clone: Path, commit: str, frozen: str | None, frozen_from: str | None) -> Check:
    if not frozen:
        return Check("source-sha", False,
                     "no frozen sha — pass --frozen-sha, or run `okuro release export` so the "
                     "receipt names one")
    if not is_full_sha(frozen):
        return Check("source-sha", False,
                     f"frozen sha {frozen!r} ({frozen_from}) is not a full 40-character sha")
    try:
        lines = source_sha_lines(clone, commit)
    except PushCheckError as exc:
        return Check("source-sha", False, f"cannot read the message of {commit[:12]}: {exc}")
    if len(lines) != 1:
        return Check("source-sha", False,
                     f"{len(lines)} Source-sha lines in {commit[:12]} — a commit written by "
                     "`okuro release commit` carries exactly one")
    if lines[0] != frozen:
        return Check("source-sha", False,
                     f"Source-sha {lines[0][:12] or '(empty)'} ≠ frozen {frozen[:12]} ({frozen_from})")
    return Check("source-sha", True, f"Source-sha = frozen {frozen[:12]} ({frozen_from})")


# ── (e) the hooks are the current ones ───────────────────────────────────

def check_hooks(clone: Path, drift_fn: Callable[[Path], list[tuple[str, str]]] | None = None) -> Check:
    if drift_fn is None:
        from okuro.cli.cmd_git_guards import hook_drift as drift_fn
    try:
        drift = drift_fn(clone)
    except Exception as exc:  # noqa: BLE001 — fail closed
        return Check("hooks", False, f"cannot compare the hooks: {type(exc).__name__}: {exc}")
    if drift:
        listing = "; ".join(f"{name}: {why}" for name, why in drift)
        return Check("hooks", False,
                     f"stale — {listing}. Re-install: okuro setup-git-guards --repo {clone}")
    return Check("hooks", True, "every okuro hook equals the current setup-git-guards render")


# ── (d) the pushed bytes are the gated bytes ─────────────────────────────

def archive_tree(clone: Path, commit: str, dest: Path) -> None:
    """``git archive <commit>`` extracted into ``dest`` — the commit's own
    objects, never the working tree. The same ``data`` filter the export
    uses, so a link that leaves the tree is a refusal, not a file."""
    with tempfile.NamedTemporaryFile(suffix=".tar") as tmp:
        _git(clone, "archive", "--format=tar", "-o", tmp.name, commit)
        with tarfile.open(tmp.name) as tar:
            tar.extractall(dest, filter="data")


def check_identical(archive: Path, frozen: str | None) -> Check:
    if not is_full_sha(frozen):
        return Check("identical", False, "no full frozen sha — no gated export to compare with")
    record = read_export_record(frozen)
    if record is None:
        return Check("identical", False,
                     f"no gated export recorded for {frozen[:12]} — run "
                     f"`okuro release export --ref {frozen}` (it records the tree it gated)")
    if not record.get("tree_sha256"):
        return Check("identical", False,
                     f"the record for {frozen[:12]} carries no tree digest — re-export with this okuro")
    if record.get("ok") is not True or not record.get("smoke_ran"):
        return Check("identical", False,
                     f"the last gate run over the export of {frozen[:12]} did not pass "
                     f"({record.get('command')} at {record.get('at')}: {record.get('summary')})")
    entries = tree_entries(archive)
    got = tree_digest(entries=entries)
    if got["sha256"] == record["tree_sha256"]:
        return Check("identical", True,
                     f"{got['files']} files byte-identical to the export gated "
                     f"{record.get('at')} ({record.get('command')})")
    detail = (f"pushed tree {got['sha256'][:12]} ({got['files']} files) ≠ gated export "
              f"{record['tree_sha256'][:12]} ({record.get('tree_files')} files)")
    export_dir = Path(record.get("export_dir") or "/nonexistent")
    if export_dir.is_dir():
        gated = tree_entries(export_dir)
        if tree_digest(entries=gated)["sha256"] == record["tree_sha256"]:
            diff = tree_diff(entries, gated, a_name="pushed tree", b_name="gated export")
            detail += " — " + "; ".join(diff)
        else:
            detail += f" — {export_dir} itself changed since it was gated, so it cannot name the file"
    return Check("identical", False, detail)


# ── (c) the pushed bytes pass every gate ─────────────────────────────────

def check_gates(archive: Path, run_gates_fn=None) -> tuple[Check, dict | None]:
    from okuro.release import gates as gates_mod

    run = run_gates_fn or (lambda root: gates_mod.run_gates(root, smoke=True))
    t0 = time.monotonic()
    try:
        results = run(archive)
    except Exception as exc:  # noqa: BLE001 — fail closed
        return Check("gates", False, f"the gates could not run: {type(exc).__name__}: {exc}"), None
    took = f"{time.monotonic() - t0:.0f}s"
    if gates_mod.verdict(results, smoke_ran=True):
        return Check("gates", True, f"all {len(results)} gates clean on the pushed tree ({took})"), results
    failing = [g for g, f in results.items() if f]
    missing = [gates_mod.gate_name(g) for g in gates_mod.GATES
               if gates_mod.gate_name(g) not in results]
    why = []
    if failing:
        why.append(f"{sum(len(results[g]) for g in failing)} finding(s) in {', '.join(failing)}")
    if missing:
        why.append(f"not run: {', '.join(missing)}")
    return Check("gates", False, "; ".join(why) + f" ({took})"), results


# ── the whole check ──────────────────────────────────────────────────────

def verify_push(
    clone: Path,
    *,
    ref: str = "HEAD",
    remote: str = "origin",
    frozen_sha: str | None = None,
    receipt: dict | None = None,
    drift_fn=None,
    run_gates_fn=None,
) -> PushReport:
    """Every check in :data:`ORDER`. ``receipt``/``drift_fn``/``run_gates_fn``
    are injectable for tests; by default the receipt file, the live hook
    render and ``run_gates(smoke=True)``."""
    clone = Path(clone).resolve()
    if frozen_sha:
        frozen, frozen_from = frozen_sha.strip().lower(), "--frozen-sha"
    else:
        receipt = read_receipt() if receipt is None else receipt
        frozen = (receipt or {}).get("sha")
        frozen_from = f"receipt of `release {(receipt or {}).get('command')}`" if frozen else None
    try:
        commit = _git(clone, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    except PushCheckError as exc:
        report = PushReport(None, frozen, frozen_from)
        report.checks.append(Check("one-commit", False, f"{ref} is not a commit here: {exc}"))
        return report

    report = PushReport(commit, frozen, frozen_from)
    report.checks.append(check_one_commit(clone, commit, remote))
    report.checks.append(check_source_sha(clone, commit, frozen, frozen_from))
    report.checks.append(check_hooks(clone, drift_fn))
    with tempfile.TemporaryDirectory(prefix="okuro-verify-push-") as tmp:
        archive = Path(tmp) / "tree"
        try:
            archive_tree(clone, commit, archive)
        except (PushCheckError, tarfile.TarError, OSError) as exc:
            report.checks.append(Check("identical", False,
                                       f"cannot materialise {commit[:12]}: {type(exc).__name__}: {exc}"))
        else:
            report.checks.append(check_identical(archive, frozen))
        if all(c.ok for c in report.checks):
            gate_check, report.gate_results = check_gates(archive, run_gates_fn)
            report.checks.append(gate_check)
        else:
            report.checks.append(Check("gates", None,
                                       "not run — a check above refused, and the gates cannot "
                                       "change that verdict"))
    return report
