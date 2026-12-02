# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The connection class of every inference-ledger store: ``with con:``
#   ends the transaction AND closes the connection, so a with-block never
#   leaves an open file descriptor for the garbage collector to find; and a
#   close never checkpoints the WAL (the commit-time autocheckpoint does).
# index: class ClosingConnection
# AGENT_HEADER_END -->
"""``with self._connect() as con:`` closes ``con`` — for the inference ledger.

WHY (measured 2026-11-30, okuro 3.3.0 step 2, replay R10): a plain
``sqlite3.Connection`` used as a context manager only commits or rolls back;
it is NOT closed. On CPython 3.12 every connection is also in a reference
cycle with its own statement cache (an ``lru_cache`` wrapping the connection),
so dropping the last reference does not close it either — its descriptors
(the database, ``-wal``) stay open until a cyclic garbage collection. In a
long-lived process with a large heap a full collection is rare, so the
broker's per-call connections piled up: one R10 schedule opened 392
connections and left 222 open (783 fds) with the collector off; alone the
test peaked at 350 fds, and in the full suite's xdist worker it crossed the
unit's soft limit of 1024 — ``sqlite3.OperationalError: unable to open
database file`` in ``Broker._connect``. The GPU owner and the daemon run
under the same 1024 soft limit.

NO CHECKPOINT ON CLOSE. Closing a WAL database's LAST connection makes SQLite
checkpoint the WAL into the file (an fsync) and delete ``-wal`` / ``-shm``;
the next connection rebuilds them. The leaked connections had hidden that cost
(some connection was always still open). Measured on the same ledger: a
writing with-block cost 34 ms closed that way, 0.48 ms with
``SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE``, 0.13 ms leaked; R10 went from ~150 s to
over 300 s without it. The WAL is still checkpointed by every commit past
``wal_autocheckpoint`` (1000 pages), as with long-lived connections.
``Connection.setconfig`` exists from Python 3.12; on 3.11 the close still
happens (correct, slower).

Pass ``factory=ClosingConnection`` to ``sqlite3.connect``; everything else
about the connection is unchanged (``con = self._connect()`` callers still
close it themselves, and closing twice is harmless).
"""
from __future__ import annotations

import sqlite3

_NO_CKPT_ON_CLOSE = getattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE", None)


class ClosingConnection(sqlite3.Connection):
    """A connection whose ``with`` block ends its transaction, then closes it
    — without checkpointing the WAL on close."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if _NO_CKPT_ON_CLOSE is not None and hasattr(self, "setconfig"):
            self.setconfig(_NO_CKPT_ON_CLOSE, True)

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()
