# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Settle the promotion requests a migration records for shipped roles
#          — each through the gated promote path, once.
# index: def settle
# AGENT_HEADER_END -->
"""Shipped roles that go active, through the same gate as the promote button.

A migration can ship a role's text but cannot run the structure audit
(``designer.gate_role_body``) — that is Python. So a migration that wants a
role active on a fresh install only RECORDS the request in
``role_ship_promotions`` (migration 210: the onboarding roles, owner
ruling 2026-10-14), and :func:`settle` carries it out at the seams that
already settle role vectors after ``migrate()``.

Three rules:

* **The gate decides.** Every promotion goes through
  :func:`okuro.roles.write.promote_role`, which refuses an incomplete body and
  writes nothing. A refused role stays draft and its row says why.
* **Once.** A settled request is never looked at again, so a role the user
  demotes afterwards stays demoted — promotion is otherwise the user's act.
* **Never a demotion.** A role that is already active is recorded as such and
  left alone.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

ACTOR = "ship:role_ship_promotions"


def settle(db=None) -> list[dict]:
    """Settle every pending request; return ``[{role_id, outcome, detail}]``.

    ``outcome`` is ``promoted``, ``already_active``, ``refused`` (the audit's
    missing sections in ``detail``) or ``missing`` (no such role). Cheap when
    nothing is pending: one query. A store without the ledger table (a
    migration not yet applied) settles nothing.
    """
    if db is None:
        from okuro.db import get_db

        db = get_db()
    from okuro.roles.write import RolePromotionRefused, promote_role

    try:
        pending = db.fetchall(
            "SELECT p.role_id, r.maturity FROM role_ship_promotions p "
            "LEFT JOIN roles r ON r.role_id = p.role_id "
            "WHERE p.settled_at IS NULL ORDER BY p.role_id"
        )
    except Exception as exc:  # noqa: BLE001 — ledger not created yet
        log.info("role ship promotions skipped (%s)", exc)
        return []

    settled: list[dict] = []
    for row in pending:
        role_id, detail = row["role_id"], ""
        if row["maturity"] is None:
            outcome = "missing"
        elif row["maturity"] != "draft":
            outcome = "already_active"
        else:
            try:
                promote_role(role_id, actor=ACTOR)
                outcome = "promoted"
            except RolePromotionRefused as exc:
                outcome, detail = "refused", "; ".join(exc.missing)
                log.warning("shipped role %s stays draft — the structure audit "
                            "refused it: %s", role_id, detail)
        db.execute(
            "UPDATE role_ship_promotions SET settled_at = datetime('now'), "
            "outcome = ?, detail = ? WHERE role_id = ?",
            (outcome, detail, role_id),
        )
        settled.append({"role_id": role_id, "outcome": outcome, "detail": detail})
    if settled:
        log.info("role ship promotions settled: %s",
                 ", ".join(f"{s['role_id']}={s['outcome']}" for s in settled))
    return settled
