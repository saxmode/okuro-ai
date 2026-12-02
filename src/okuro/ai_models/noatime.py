# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: source
# purpose: Read a model file WITHOUT touching its access time — okuro's own
#          scans (identity hash, GGUF header) must never look like a use to the
#          Space bar's "read in the last 30 days" guard (space_other).
# index: def open_noatime
# AGENT_HEADER_END -->
"""O_NOATIME opener for okuro's own model-file reads.

Measured 2026-09-28: the first identity pass (2026-09-15 15:08) stamped the
access time of 75 unreferenced units within one minute, which would have made
every one of them look "read recently". O_NOATIME needs the file's owner (or
CAP_FOWNER); for a file someone else owns this falls back to a plain open.
"""

from __future__ import annotations

import io
import os


def open_noatime(path) -> io.BufferedReader:
    flags = os.O_RDONLY | getattr(os, "O_NOATIME", 0)
    try:
        fd = os.open(path, flags)
    except PermissionError:
        fd = os.open(path, os.O_RDONLY)
    return io.open(fd, "rb")


__all__ = ["open_noatime"]
