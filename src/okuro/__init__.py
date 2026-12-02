# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Okuro — personal AI agent infrastructure.
# index: none
# AGENT_HEADER_END -->
"""Okuro — personal AI agent infrastructure."""

import os as _os
from pathlib import Path as _Path

_HF_DIR = _Path.home() / ".okuro" / "hf"
_os.environ.setdefault("HF_HOME", str(_HF_DIR))
_os.environ.setdefault("SENTENCE_TRANSFORMERS_HOME", str(_HF_DIR / "sentence-transformers"))

# NO SECRET REACHES A LOG, in any okuro process. Installed here — the one import
# every daemon, API, CLI and MCP server shares — because okuro configures
# logging in nine places and uvicorn in its own; a LogRecord factory covers all
# of them. Measured cause: the Telegram token rode in a URL that httpx logs at
# INFO, into journald every 30s. See okuro/system/log_redact.py.
from okuro.system import log_redact as _log_redact  # noqa: E402

_log_redact.install()

# Rewritten by `okuro release bump X.Y.Z` from pyproject.toml, the single
# source of truth; pinned equal by gate_version_consistency. Never hand-edit.
__version__ = "3.3.0"
