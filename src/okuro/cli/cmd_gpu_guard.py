# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro gpu guard — the slotline invariant guard (WP P1): one sample
#          (--once), the service loop (--loop), the ledger at a past instant
#          (--replay-at), the journal around an instant (--replay-journal),
#          breach counts (report) and its user unit (unit [--install]).
# index:
#   group guard (options --once/--loop/--replay-at/--replay-journal/--db/--guard-db/--json)
#   def _gate (edition: no GPU management → exit 78)   def _ts (ISO / epoch → epoch)
#   command report · command unit
# AGENT_HEADER_END -->
"""okuro gpu guard — ledger vs card, every 10 s."""

from __future__ import annotations

import json

import click


def _ts(value: str) -> float:
    """``2026-11-16T18:48:00`` (local time) or an epoch → epoch seconds."""
    from datetime import datetime

    try:
        return float(value)
    except ValueError:
        return datetime.fromisoformat(value).timestamp()


def _gate() -> None:
    """The guard measures GPU management; an edition without it (air) has
    nothing to measure: exit 78, which the unit does not restart."""
    from okuro.ai_models.edition import gpu_management_enabled, host_edition
    from okuro.inference.gpu_cutover import EXIT_NO_GPU_MANAGEMENT

    if not gpu_management_enabled():
        click.echo(f"okuro gpu guard: edition {host_edition()} has no GPU management — "
                   f"nothing to guard", err=True)
        raise SystemExit(EXIT_NO_GPU_MANAGEMENT)


def _cards() -> tuple[dict, dict]:
    """(usable, policy reserve) per card for a replay — refused with no
    cards: a replay with nothing to compare against would read as clean (RP1-14)."""
    from okuro.inference.gpu_guard import _reserves, read_cards

    cards = read_cards(reserves=_reserves()) or {}
    if not cards:
        raise click.ClickException("NVML cannot read the cards: a replay needs their usable size")
    return ({g: c.usable_gib for g, c in cards.items()},
            {g: c.reserve_gib for g, c in cards.items()})


@click.group("guard", invoke_without_command=True)
@click.option("--once", is_flag=True,
              help="One sample, printed (into a throw-away guard.db unless --guard-db).")
@click.option("--loop", "loop_", is_flag=True, help="Sample every 10 s until SIGTERM (the unit).")
@click.option("--replay-at", "replay_at", default=None,
              help="The ledger swept around a past instant (ISO local time or epoch).")
@click.option("--replay-journal", "replay_journal", default=None,
              help="The log checks over the journal around an instant.")
@click.option("--window", type=float, default=None, help="Replay window half-width (s).")
@click.option("--db", "db", default=None, type=click.Path(),
              help="The ledger to read (default ~/.okuro/inference.db) — a copy for injections.")
@click.option("--guard-db", "guard_db", default=None, type=click.Path(),
              help="The guard's own database (default ~/.okuro/guard.db).")
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def guard(ctx, once, loop_, replay_at, replay_journal, window, db, guard_db, as_json):
    """The invariant guard: the ledger (what is booked) against the cards and
    host RAM (what is really there). Read-only on inference.db."""
    if ctx.invoked_subcommand is not None:
        return
    from pathlib import Path

    from okuro.inference import gpu_guard as gg

    _gate()
    ledger = gg.Ledger(Path(db) if db else gg.ledger_path())
    if replay_at:
        tol = gg.load_config()[1]
        usable, reserves = _cards()
        out = gg.replay_at(_ts(replay_at), ledger=ledger, usable=usable, reserves=reserves,
                           window_s=window or 120.0, tol=tol)
        if not as_json:
            out.pop("timeline", None)
        click.echo(json.dumps(out, indent=2, default=str))
        return
    if replay_journal:
        tol = gg.load_config()[1]
        out = gg.replay_journal(_ts(replay_journal), window_s=window or 30.0, tol=tol,
                                usable=_cards()[0], runtime_units=gg._runtime_units())
        click.echo(json.dumps(out, indent=2, default=str))
        return
    if not (once or loop_):
        click.echo(ctx.get_help())
        return
    if once:
        # a one-shot never seeds the service's guard.db (its created_at is the
        # G8 legacy cutoff, its cursors are where the service resumes —
        # RP1-16): a throw-away database unless one is named
        import tempfile

        with tempfile.TemporaryDirectory(prefix="okuro-guard-once-") as tmp:
            store = gg.Store(Path(guard_db) if guard_db else Path(tmp) / "guard.db")
            out = gg.Guard(gg.Sources(ledger=ledger), store).sample()
            store.close()
        click.echo(json.dumps(out, indent=2, default=str) if as_json else _summary(out))
        return
    store = gg.Store(Path(guard_db) if guard_db else gg.guard_db_path())
    g = gg.Guard(gg.Sources(ledger=ledger), store)
    import logging
    import signal

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    stop = {"now": False}

    def _stop(*_a):
        stop["now"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logging.getLogger("okuro.inference.gpu_guard").info(
        "guard on %s → %s (guard %s, toml %s)", ledger.path, store.path, g.guard_sha,
        g.toml_sha[:12])
    g.loop(stop=lambda: stop["now"])


def _summary(out: dict) -> str:
    lines = [f"sample at {out['at']:.0f}  sources={','.join(out['sources'])}  "
             f"leases={out['leases']} procs={out['procs']} units={out['units']} "
             f"prompts={out['prompts']}  owner_age_s={out['owner_age_s']}  "
             f"mixed={out['mixed']}  {out['cost_ms']} ms  guard={out['guard_sha']} "
             f"toml={out['toml_sha']}  instrument={out['instrument_sha']}  spec={out['spec']}"]
    for c in out["cards"]:
        lines.append(f"  gpu{c['gpu']}: usable {c['usable']:.3f}  used {c['used']:.3f}  booked "
                     f"{c['booked']:.3f}  unavailable {c['unavailable']:.3f}  desktop "
                     f"{c['desktop']:.3f}  foreign {c['foreign']:.3f}  unbooked "
                     f"{c['unbooked']:+.3f}  unknown_rows {c['unknown_rows']}  g0b {c['g0b_raw']}")
    for f in out["findings"]:
        lines.append(f"  finding {f['check']} {f['key']} value={f['value']} limit={f['limit']} "
                     f"persist={f['persist_s']}s/{f['persist_samples']} {f['severity']}")
    for r in out["records"]:
        lines.append(f"  RECORD {r['severity']} {r['check']} {r['key']} value={r['value']} "
                     f"limit={r['limit']}")
    if not out["findings"]:
        lines.append("  no finding")
    return "\n".join(lines)


@guard.command("report")
@click.option("--since", default=None, help="ISO local time or epoch (default: 24 h ago).")
@click.option("--until", default=None)
@click.option("--guard-db", "guard_db", default=None, type=click.Path())
def guard_report(since, until, guard_db):
    """Breach counts per check, corrections, and soak validity hours."""
    from pathlib import Path

    from okuro.inference import gpu_guard as gg

    try:
        store = gg.Store(Path(guard_db) if guard_db else gg.guard_db_path(), readonly=True)
    except FileNotFoundError as exc:
        raise click.ClickException(str(exc)) from None
    out = gg.report(store, since=_ts(since) if since else None, until=_ts(until) if until else None)
    click.echo(json.dumps(out, indent=2, default=str))


@guard.command("unit")
@click.option("--install", is_flag=True,
              help="Write ~/.config/systemd/user/okuro-gpu-guard.service and daemon-reload. "
                   "Never enables or starts it.")
def guard_unit(install):
    """Print (or --install) the okuro-gpu-guard user unit."""
    from okuro.inference.gpu_guard import GUARD_UNIT, install_unit, unit_text

    if install:
        click.echo(json.dumps(install_unit(), indent=2))
        click.echo(f"not enabled, not started — `systemctl --user enable --now {GUARD_UNIT}`")
        return
    click.echo(unit_text(), nl=False)
