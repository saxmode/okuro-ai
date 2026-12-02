# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: One okuro-managed, reversible block in the owner's shell profile for relay env vars.
# index: imports | BEGIN/END | MATCH_BEGIN | PROFILES | def profile_path | def render | def ensure | def remove
# AGENT_HEADER_END -->
"""The Context Relay's one line in the owner's interactive shell profile.

Antigravity's compaction point can only be set through an environment
variable read when ``agy`` starts (``AGY_CLI_AUTO_COMPACT_OVERRIDE``, measured
2026-11-08). okuro sets it for every agy it launches itself; for an ``agy``
the owner starts by hand, the shell has to carry it. Owner decision D2
(2026-11-08): okuro writes ONE managed, reversible block for that.

Rules the block keeps:

* fenced by BEGIN/END marker lines, rewritten in place, never duplicated;
* uses ``${VAR:-value}`` so a value the owner exports earlier still wins;
* skipped entirely when the profile already sets the variable outside the
  block — the owner's own line is the owner's choice;
* deleting the block by hand is an opt-out okuro remembers (a marker under
  ~/.okuro/relay/) — the 5-minute refresh never puts it back;
* :func:`remove` deletes exactly the block and nothing else.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

BEGIN = "# >>> okuro context relay >>> (managed by okuro; delete this block to opt out for good)"
END = "# <<< okuro context relay <<<"
#: What finds the block: the BEGIN line up to its note, so a reworded note still matches an older block.
MATCH_BEGIN = BEGIN.split(" (")[0]
_BLOCK_RE = re.compile(re.escape(MATCH_BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)

#: (profile, login shell it serves), HOME-relative; any other shell gets the last one. The provider footprint
#: lists all three, so an uninstall finds the block whichever shell wrote it.
PROFILES = ((".zshrc", "zsh"), (".bashrc", "bash"), (".profile", "another shell"))


def profile_path(shell: str | None = None, home: Path | None = None) -> Path:
    """The interactive profile of the owner's login shell."""
    home = home or Path.home()
    name = os.path.basename(shell or os.environ.get("SHELL") or "bash")
    for rc, served in PROFILES[:-1]:
        if name == served:
            return home / rc
    return home / PROFILES[-1][0]


def render(env: dict[str, str]) -> str:
    lines = [BEGIN]
    for key, value in sorted(env.items()):
        lines.append(f'export {key}="${{{key}:-{value}}}"')
    lines.append(END)
    return "\n".join(lines) + "\n"


def _atomic_write(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.okuro-")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _installed_marker() -> Path:
    from okuro.relay.engine import relay_home
    return relay_home() / "shellenv-installed"


def ensure(env: dict[str, str], path: Path | None = None) -> str:
    """Write or refresh the block. Returns 'written', 'unchanged' or 'skipped'."""
    path = path or profile_path()
    try:
        text = path.read_text() if path.exists() else ""
    except OSError:
        return "skipped"
    marker = _installed_marker()
    if marker.exists() and not _BLOCK_RE.search(text):
        return "skipped"  # the owner deleted the block: that is an opt-out
    outside = _BLOCK_RE.sub("", text)
    keys = {k for k in env if re.search(rf"^\s*(export\s+)?{re.escape(k)}=", outside, re.M)}
    wanted = {k: v for k, v in env.items() if k not in keys}
    if not wanted:
        if _BLOCK_RE.search(text):  # the owner now sets it: our block is redundant
            _atomic_write(path, outside)
            return "written"
        return "skipped"
    block = render(wanted)
    if _BLOCK_RE.search(text):
        new = _BLOCK_RE.sub(lambda _m: block, text, count=1)
    else:
        new = text + ("" if not text or text.endswith("\n") else "\n") + "\n" + block
    if new == text:
        return "unchanged"
    _atomic_write(path, new)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(path) + "\n")
    except OSError:
        pass
    return "written"


def remove(path: Path | None = None) -> bool:
    path = path or profile_path()
    try:
        text = path.read_text()
    except OSError:
        return False
    if not _BLOCK_RE.search(text):
        return False
    _atomic_write(path, _BLOCK_RE.sub("", text))
    return True
