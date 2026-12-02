# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro uninstall — remove everything okuro put on the system.
# index: imports | def uninstall | def _remove_services | def _unregister_mcp | def _remove_provider_files | def _remove_app_bundle | def _maybe_delete_data_dir
# AGENT_HEADER_END -->
"""okuro uninstall — roll back everything onboarding did.

Designed so you can run: onboard → test → uninstall → reinstall → test again
without accumulated state between runs. Leaves the pip-installed package
itself alone — that's the user's last step (``pip uninstall okuro``) and we
don't self-delete our own process.

Flags:
  --keep-data       preserve ~/.okuro/ (keyring, DB, design profiles)
  --dry-run         print what would happen, change nothing
  --yes             skip the "delete ~/.okuro/?" confirmation (CI)
  --print-footprint print the provider footprint as JSON and exit (the wipe
                    scripts read it; hidden)

What okuro wrote into a provider's home (~/.claude, ~/.codex, ~/.cursor,
~/.gemini, the shell profile) is the provider footprint — one list per
adapter, ``okuro.sense.providers._footprint`` — and only that is removed.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import click

from .output import console, fail, heading, info, ok, warn
from okuro.db.engine import okuro_home


@click.command()
@click.option("--keep-data", is_flag=True, help="Preserve ~/.okuro/ (secrets, memory, config).")
@click.option("--dry-run", is_flag=True, help="Print the plan; don't change anything.")
@click.option("--yes", "assume_yes", is_flag=True, help="Skip confirmation on data-dir deletion.")
@click.option("--print-footprint", is_flag=True, hidden=True,
              help="Print what okuro writes into provider homes (JSON) and exit. Read by scripts/*-wipe.sh.")
def uninstall(keep_data: bool, dry_run: bool, assume_yes: bool, print_footprint: bool) -> None:
    """Remove okuro services, MCP registrations, and (optionally) your data dir.

    Handy after a test run. Reinstall with ``./install.sh`` or ``okuro init``.
    """
    if print_footprint:
        import json

        from okuro.sense.providers._footprint import export

        click.echo(json.dumps(export(), indent=1, sort_keys=True, ensure_ascii=False))
        return

    from okuro import __version__

    console.print(f"\n  [bold]Okuro v{__version__}[/bold] — uninstall\n")

    heading("Services")
    _remove_services(dry_run)

    heading("MCP registrations")
    _unregister_mcp(dry_run)

    heading("Provider files")
    _remove_provider_files(dry_run)

    heading("Linger (Linux only)")
    _disable_linger(dry_run)

    heading("CLI symlink + PATH block")
    _remove_cli_symlink_and_path(dry_run)

    heading("App bundle (macOS)")
    _remove_app_bundle(dry_run)

    heading("Data directory")
    _maybe_delete_data_dir(dry_run, keep_data, assume_yes)

    console.print()
    if dry_run:
        info("Dry run complete — nothing changed.")
    else:
        ok("Okuro has been removed from this system.")
        info("Final step: run [bold]pip uninstall okuro[/bold] to remove the package itself.")
    console.print()


# ── services ───────────────────────────────────────────────────────────


def _remove_services(dry_run: bool) -> None:
    try:
        from okuro.system.service_manager import get_service_manager
        from .cmd_service import get_okuro_service_registry
    except Exception as exc:  # noqa: BLE001
        warn(f"Service manager unavailable: {exc}")
        return

    try:
        mgr = get_service_manager()
    except (NotImplementedError, RuntimeError) as exc:
        info(f"Service manager not applicable on this platform ({exc})")
        return

    registry = get_okuro_service_registry()
    for name in registry:
        try:
            status = mgr.status(name)
        except Exception as exc:  # noqa: BLE001
            # status() fails on oddball systemd configurations (e.g. user-
            # session not running, WSL without systemd, podman rootless).
            # Treat as "unknown state, try to uninstall anyway".
            info(f"{name}: status probe failed ({exc}) — attempting removal anyway")
            status = {"state": "unknown"}

        present = status.get("state") not in ("not-found", None)
        if not present and not status.get("active"):
            info(f"{name}: not installed")
            continue

        if dry_run:
            info(f"{name}: would stop + disable + uninstall")
            continue

        # Each step is best-effort and logged separately — a half-installed
        # service (e.g. plist file written but never loaded) must still
        # uninstall cleanly rather than abort the loop on the first error.
        step_notes: list[str] = []
        try:
            mgr.stop(name)
        except Exception as exc:  # noqa: BLE001
            step_notes.append(f"stop skipped ({exc})")
        try:
            mgr.disable(name)
        except Exception as exc:  # noqa: BLE001
            step_notes.append(f"disable skipped ({exc})")
        try:
            mgr.uninstall(name)
            if step_notes:
                ok(f"{name}: removed — " + "; ".join(step_notes))
            else:
                ok(f"{name}: removed")
        except Exception as exc:  # noqa: BLE001
            warn(f"{name}: uninstall failed — {exc}")
            for note in step_notes:
                info(f"  ↳ {note}")


# ── mcp configs ────────────────────────────────────────────────────────


def _unregister_mcp(dry_run: bool) -> None:
    try:
        from .mcp_config import unregister_all_configs, SERVERS
    except Exception as exc:  # noqa: BLE001
        warn(f"MCP config module unavailable: {exc}")
        return

    if dry_run:
        info(f"Would remove okuro entries ({', '.join(SERVERS.keys())}) from every provider config.")
        return

    results = unregister_all_configs()
    for provider, count in results.items():
        if provider.startswith("_") and provider.endswith("_error"):
            warn(f"{provider[1:-6]}: {count}")
            continue
        if count == -1:
            warn(f"{provider}: error (see above)")
        elif count == 0:
            info(f"{provider}: already clean")
        else:
            ok(f"{provider}: removed {count} okuro entr{'y' if count == 1 else 'ies'}")


# ── provider files ─────────────────────────────────────────────────────


def _remove_provider_files(dry_run: bool) -> None:
    """Remove the provider footprint: everything each adapter wrote into a provider's home, or okuro's part of a
    shared file (a GEMINI.md block, hooks.json keys, settings.json hook entries), and nothing that is not okuro's.

    Whole instruction files (CLAUDE.md, AGENTS.md, okuro.mdc) are LISTED, not deleted: they are the files a user
    may have edited, so the user decides. The wipe scripts purge them unless --keep-instructions.
    """
    from okuro.sense.providers._footprint import entries
    from okuro.sense.providers._footprint_apply import apply

    home = Path.home()
    try:
        done = apply(home, entries(), dry_run=dry_run, instructions="list")
    except Exception as exc:  # noqa: BLE001 — one unreadable file must not abort the rest of the uninstall
        warn(f"provider files: {exc}")
        return

    review: list[Path] = []
    for verb, path, provider in done:
        if verb == "review":
            review.append(path)
        elif verb == "kept":
            info(f"{provider}: kept {path} (no okuro marker, not okuro's)")
        elif verb.startswith("failed"):
            warn(f"{provider}: {verb} {path}")
        elif verb.startswith("would"):
            info(f"{provider}: {verb} {path}")
        else:
            ok(f"{provider}: {verb} {path}")

    # ~/.okuro/TOOL-PROTOCOL.md was auto-deleted here, being pure okuro. The
    # file is no longer generated (its doctrine renders into the packet and
    # into every provider file instead), so an install made before 2026-09-13
    # can leave one behind. It is listed with the others rather than removed
    # silently — the same rule that governs every other file in this list.
    stale_protocol = home / ".okuro" / "TOOL-PROTOCOL.md"
    if stale_protocol.exists():
        review.append(stale_protocol)

    if review:
        console.print("  [dim]These files were written by okuro but may contain your own edits — review and delete manually if you want a clean slate:[/dim]")
        for p in review:
            console.print(f"    [bold]{p}[/bold]")
    elif not done:
        info("No okuro provider files found.")


# ── linger ─────────────────────────────────────────────────────────────


def _remove_app_bundle(dry_run: bool) -> None:
    """Remove okuro's .app — only a bundle whose Info.plist says it is okuro's
    (interpreter.bundle_owner, report 9da9754e finding I). A Safari web app
    the user named "Okuro" sits at the same path and is left alone."""
    import platform

    if platform.system() != "Darwin":
        info("not macOS — nothing to do")
        return
    from okuro.system.interpreter import BUNDLE_NAMES, bundle_owner

    for app in (Path.home() / "Applications" / name for name in BUNDLE_NAMES):
        owner = bundle_owner(app)
        if owner == "absent":
            continue
        if owner == "foreign":
            info(f"{app}: another app, not okuro's — left untouched")
            continue
        if dry_run:
            info(f"would remove {app}")
            continue
        try:
            shutil.rmtree(app)
            ok(f"removed {app}")
        except OSError as exc:
            warn(f"could not remove {app}: {exc}")


def _remove_cli_symlink_and_path(dry_run: bool) -> None:
    """Remove the ~/.local/bin/okuro symlink + the PATH block install.sh
    appends to the user's shell rc file.

    Symlink: only delete if it's a SYMLINK pointing into an okuro venv —
    refuses to remove a real file with the same name (foreign binary).

    PATH block: install.sh writes a fenced block:
        # >>> okuro PATH >>>
        ...
        # <<< okuro PATH <<<
    in ~/.zshrc / ~/.bash_profile / ~/.bashrc / ~/.profile (whichever the
    user's shell uses). Strip it from each by deleting the lines between
    those markers. Idempotent — no markers, no change.
    """
    home = Path.home()

    # 1. Symlink
    for link_dir in (home / ".local" / "bin", home / "bin"):
        link = link_dir / "okuro"
        if link.is_symlink():
            target = ""
            try:
                target = str(link.readlink())
            except OSError:
                pass
            if "okuro" in target:
                if dry_run:
                    info(f"Would remove symlink {link} -> {target}")
                else:
                    try:
                        link.unlink()
                        ok(f"removed symlink {link}")
                    except Exception as exc:  # noqa: BLE001
                        warn(f"could not remove {link}: {exc}")
            else:
                info(f"preserving {link} (target {target!r} doesn't look like okuro)")
        elif link.exists():
            info(f"{link} exists but is not a symlink — leaving alone")

    # 2. PATH block in shell rc files
    BEGIN = "# >>> okuro PATH >>>"
    END = "# <<< okuro PATH <<<"
    rc_files = [
        home / ".zshrc",
        home / ".bash_profile",
        home / ".bashrc",
        home / ".profile",
    ]
    for rc in rc_files:
        if not rc.is_file():
            continue
        try:
            text = rc.read_text()
        except Exception as exc:  # noqa: BLE001
            warn(f"could not read {rc}: {exc}")
            continue
        if BEGIN not in text:
            continue
        if dry_run:
            info(f"Would strip okuro PATH block from {rc}")
            continue
        # Drop everything between the markers (inclusive). Other content stays.
        out_lines = []
        skipping = False
        for line in text.splitlines():
            if line.strip() == BEGIN:
                skipping = True
                continue
            if line.strip() == END:
                skipping = False
                continue
            if skipping:
                continue
            out_lines.append(line)
        try:
            rc.write_text("\n".join(out_lines).rstrip() + "\n")
            ok(f"stripped okuro PATH block from {rc}")
        except Exception as exc:  # noqa: BLE001
            warn(f"could not write {rc}: {exc}")


def _disable_linger(dry_run: bool) -> None:
    if not shutil.which("loginctl"):
        info("Not a systemd environment (no loginctl) — skip.")
        return
    import getpass
    user = getpass.getuser()
    probe = subprocess.run(
        ["loginctl", "show-user", user, "--property=Linger"],
        capture_output=True,
        text=True,
    )
    if "Linger=yes" not in probe.stdout:
        info("Linger already disabled.")
        return
    if dry_run:
        info("Would run: loginctl disable-linger " + user)
        return
    for argv in (["loginctl", "disable-linger", user], ["sudo", "-n", "loginctl", "disable-linger", user]):
        if argv[0] == "sudo" and not shutil.which("sudo"):
            continue
        r = subprocess.run(argv, capture_output=True, text=True)
        if r.returncode == 0:
            ok("Linger disabled.")
            return
    warn(f"Could not auto-disable linger. Run manually: sudo loginctl disable-linger {user}")


# ── data dir ───────────────────────────────────────────────────────────


def _maybe_delete_data_dir(dry_run: bool, keep_data: bool, assume_yes: bool) -> None:
    data_dir = okuro_home()
    if not data_dir.exists():
        info(f"{data_dir} does not exist.")
        return

    if keep_data:
        info(f"{data_dir} preserved (--keep-data).")
        return

    # Calculate size so the user knows what they're deleting.
    try:
        size_mb = sum(f.stat().st_size for f in data_dir.rglob("*") if f.is_file()) / 1024 / 1024
        size_str = f"{size_mb:.1f} MB"
    except Exception:
        size_str = "unknown size"

    if dry_run:
        info(f"Would delete {data_dir} ({size_str})")
        return

    if not assume_yes:
        console.print(
            f"\n  [yellow]About to delete {data_dir} ({size_str}).[/yellow]\n"
            "  This removes your keyring, memory, progress logs, and cached models.\n"
            "  Use --keep-data to preserve it, or --yes to skip this prompt.\n"
        )
        if not click.confirm("  Delete it?", default=False):
            info("Data directory preserved.")
            return

    try:
        shutil.rmtree(data_dir)
        ok(f"deleted {data_dir}")
    except Exception as exc:  # noqa: BLE001
        fail(f"could not delete {data_dir}: {exc}")
