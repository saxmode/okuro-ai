# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: blocking exit gates over a staged export tree.
# index:
#   imports
#   class Finding
#   def _is_binary / def _text_lines / def _unreadable
#   def gate_zero_tests
#   def onboarding_audio_refs / def gate_binaries
#   def gate_content
#   def gate_dev_slug
#   def compile_never_ship / def gate_never_ship
#   def gate_required_files
#   def gate_installer_url
#   def gate_version_consistency
#   def host_terms / MOUNT_PARENTS / UNIT_DIRS / def machine_terms / def owner_terms / def owner_findings
#   def read_owner_baseline / def write_owner_baseline
#   def gate_owner
#   SECRET_ALLOWLIST / def _line_pin / def gate_secrets
#   def gate_roles_released
#   def gate_install_smoke
#   def gate_spend
#   GATES / def gate_name / def run_gates
# AGENT_HEADER_END -->
"""Every gate is BLOCKING: one finding anywhere and the release stops.

The gates re-verify what the manifest already promised (zero test files,
no research docs) on purpose — the manifest is a selection, the gates are
the proof, and a selection bug must fail loudly at the boundary rather
than ship. Fail-closed throughout: a gate that cannot run is a refusal,
not a pass (the CONTENT guard's stale-beats-absent lenience is for daily
commits; a release gets no such grace).
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from okuro.cli.guard_content import (
    CONTENT_EXEMPT_PATHS,
    MIN_TOKEN_LEN,
    compile_phrase_exceptions,
    compile_tokens,
    find_tokens,
    load_scoped_exceptions,
    load_tokens,
    refresh_tokens,
)

from .binary_text import BinaryTextError, binary_text
from .manifest import (
    AUDIO_SUFFIXES,
    BINARY_ALLOWLIST,
    DEV_SLUG,
    ONBOARDING_AUDIO_DIR,
    ONBOARDING_AUDIO_MAX_FILE_BYTES,
    ONBOARDING_AUDIO_MAX_TOTAL_BYTES,
    ONBOARDING_DIR,
    ONBOARDING_SCRIPT,
    OWNER_BASELINE,
    RELEASE_REPO_URL,
    REQUIRED_FILES,
)
from .version import SITES, SSOT, read_versions, residue


@dataclass
class Finding:
    gate: str
    path: str
    detail: str
    #: The gate could not look (an input it needs is unreadable), as opposed
    #: to "it looked and found this". A refusal is never residue: the owner
    #: ratchet fails on it whatever the baseline, and it is never pinned.
    refusal: bool = False


#: Anything matching one of these is a test file, wherever it sits.
_TEST_PATTERNS = (
    re.compile(r"(^|/)tests?/"),
    re.compile(r"(^|/)__tests__/"),
    re.compile(r"(^|/)test_[^/]+\.py$"),
    re.compile(r"[^/]+_test\.py$"),
    re.compile(r"(^|/)conftest\.py$"),
    # every JS/TS module flavour: .mjs/.cjs/.mts/.cts too — a node:test file
    # (scripts/check-tailwind-vocabulary.test.mjs) passed the 3.3.0 gates
    re.compile(r"\.test\.[cm]?[jt]sx?$"),
    re.compile(r"\.spec\.[cm]?[jt]sx?$"),
)

#: NO SCAN EXCLUSIONS. The text scans used to skip .lock/.min.js/.map/.svg
#: files and every lockfile (the CONTENT guard's reasoning: base64 hashes and
#: minified bundles collide with short tokens) and every binary. A file that
#: ships is a file a visitor reads: measured 2026-11-25 (audit e46e16aa, S3),
#: a home path and a live CRM token in o-kuro.svg, in requirements-lock.txt
#: and in the header PNG's tEXt chunk passed every gate. Every shipped file
#: is read now — a binary through the text it carries (_text_lines). A real
#: false positive gets a phrase or a path-scoped exception in
#: tokens-ignore.txt, never a blanket skip.


def _relfiles(root: Path) -> list[str]:
    """Every file under ``root`` except git's own object store.

    The gates run over a staged export (no ``.git``) AND, as the pre-push
    tier, over the committed release clone — where ``.git/objects`` is a
    forest of NUL-carrying files. Measured 2026-09-12: 1572 "binary"
    findings, every one under ``.git/``. The store is git's, not the
    release's; a gate that walks it verifies the wrong artifact.
    """
    return sorted(
        str(p.relative_to(root))
        for p in Path(root).rglob("*")
        if p.is_file() and ".git" not in p.relative_to(root).parts
    )


def _is_binary(path: Path) -> bool:
    """NUL in the first 8 KiB — the same heuristic git itself uses."""
    with open(path, "rb") as fh:
        return b"\0" in fh.read(8192)


def _text_lines(root: Path, rel: str):
    """``(where, line)`` for every line of text ``rel`` carries.

    A text file yields its lines (``rel:N``). A binary yields the text INSIDE
    it — PNG text chunks, ID3 tags (:mod:`okuro.release.binary_text`) — as
    ``rel#<chunk>:N``. A binary no reader knows raises BinaryTextError: the
    caller refuses, because "could not read it" is not "nothing in it".
    """
    path = Path(root) / rel
    if not _is_binary(path):
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            yield f"{rel}:{lineno}", line
        return
    for label, text in binary_text(path):
        for lineno, line in enumerate(text.splitlines(), 1):
            yield f"{rel}#{label}:{lineno}", line


def _unreadable(gate: str, rel: str, exc: Exception) -> Finding:
    return Finding(gate, rel, f"its text cannot be read — refusing blind release: {exc}", refusal=True)


def gate_zero_tests(root: Path) -> list[Finding]:
    return [
        Finding("zero-tests", rel, "test file in export")
        for rel in _relfiles(root)
        if any(rx.search(rel) for rx in _TEST_PATTERNS)
    ]


def onboarding_audio_refs(root: Path) -> tuple[set[str] | None, str | None]:
    """The export paths the exported tour script names as audio.

    Every step's ``audio`` (relative to ONBOARDING_DIR) and, for a step with
    an ``air_text``, its ``-air.mp3`` variant — the two files the player can
    ask for (shell/tour/script.ts ``airAudio``) — and the script's top-level
    ``bed`` (schema v2: the brand drone looped under the tour,
    ``audio/bed/drone.mp3``). Only paths that stay inside ONBOARDING_AUDIO_DIR
    count: a script naming ``../`` vouches for nothing. ``(None, why)`` when
    the script is missing or unreadable."""
    path = Path(root) / ONBOARDING_SCRIPT
    if not path.is_file():
        return None, f"{ONBOARDING_SCRIPT} is not in the export"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{ONBOARDING_SCRIPT} is unreadable: {exc}"
    refs: set[str] = set()

    def admit(name: str) -> None:
        rel = posixpath.normpath(f"{ONBOARDING_DIR}/{name}")
        if rel.startswith(ONBOARDING_AUDIO_DIR + "/"):
            refs.add(rel)

    bed = data.get("bed") if isinstance(data, dict) else None
    if isinstance(bed, str) and bed.strip():
        admit(bed.strip())
    tours = data.get("tours") if isinstance(data, dict) else None
    for tour in tours if isinstance(tours, list) else []:
        steps = tour.get("steps") if isinstance(tour, dict) else None
        for step in steps if isinstance(steps, list) else []:
            audio = step.get("audio") if isinstance(step, dict) else None
            if not isinstance(audio, str) or not audio.strip():
                continue
            names = [audio.strip()]
            if step.get("air_text") and names[0].endswith(".mp3"):
                names.append(names[0][: -len(".mp3")] + "-air.mp3")
            for name in names:
                admit(name)
    return refs, None


def gate_binaries(root: Path) -> list[Finding]:
    """Enumerate EVERY binary; each must be individually allowlisted.

    By BINARY_ALLOWLIST — or, for the guided tour's audio only, by the
    exported script (manifest ONBOARDING_*): under ONBOARDING_AUDIO_DIR a file
    passes only as an .mp3 the script names (a step's audio, or its bed),
    within the per-file and folder caps — the bed under the same 1 MB per file.
    Audio anywhere else is a finding by its suffix alone."""
    root = Path(root)
    files = _relfiles(root)
    prefix = ONBOARDING_AUDIO_DIR + "/"
    tour_audio = [rel for rel in files if rel.startswith(prefix)]
    refs, why = onboarding_audio_refs(root) if tour_audio else (set(), None)
    findings: list[Finding] = []
    total = 0
    for rel in tour_audio:
        size = (root / rel).stat().st_size
        total += size
        if not rel.endswith(".mp3"):
            findings.append(Finding("binaries", rel, f"not an .mp3 — {prefix} holds the tour's mp3s only"))
        elif refs is None:
            findings.append(Finding("binaries", rel, f"tour audio no script vouches for: {why}"))
        elif rel not in refs:
            findings.append(Finding("binaries", rel, f"mp3 no step of {ONBOARDING_SCRIPT} names (nor its bed)"))
        elif size > ONBOARDING_AUDIO_MAX_FILE_BYTES:
            findings.append(Finding(
                "binaries", rel, f"{size} bytes — over the {ONBOARDING_AUDIO_MAX_FILE_BYTES}-byte cap per file"))
    if total > ONBOARDING_AUDIO_MAX_TOTAL_BYTES:
        findings.append(Finding(
            "binaries", ONBOARDING_AUDIO_DIR,
            f"{total} bytes in the folder — over the {ONBOARDING_AUDIO_MAX_TOTAL_BYTES}-byte cap"))
    for rel in files:
        if rel.startswith(prefix):
            continue
        if rel.lower().endswith(AUDIO_SUFFIXES):
            findings.append(Finding("binaries", rel, f"audio outside {prefix} — the tour's mp3s live there only"))
        elif _is_binary(root / rel) and rel not in BINARY_ALLOWLIST:
            findings.append(Finding("binaries", rel, "binary not in BINARY_ALLOWLIST"))
    return findings


def gate_content(root: Path, rx: re.Pattern[str] | None = None) -> list[Finding]:
    """Token scan of every text file against the LIVE generated list.

    Unlike the commit-time guard, the refresh failure is itself a finding:
    scanning a release against a stale list is exactly the surname gap that
    hid the worst string of the 2026-08 audit.
    """
    if rx is None:
        try:
            refresh_tokens(force=True)
        except Exception as exc:
            return [Finding("content", "~/.okuro/guard/tokens.txt",
                            f"token generation failed — refusing to scan stale: {exc}")]
        rx = compile_tokens(load_tokens())
    if rx is None:
        return [Finding("content", "~/.okuro/guard/tokens.txt",
                        "no token list on a machine with a CRM — refusing blind release")]
    return _scan_tree(root, "content", rx, compile_phrase_exceptions(), load_scoped_exceptions(),
                      exempt=CONTENT_EXEMPT_PATHS)


def _scan_tree(
    root: Path,
    gate: str,
    rx: re.Pattern[str],
    ignore_rx: re.Pattern[str] | None,
    scoped: dict[str, tuple[str, ...]] | None,
    exempt: tuple[str, ...] = (),
) -> list[Finding]:
    """Every shipped file, every line of text it carries (:func:`_text_lines`),
    against ``rx`` — honouring phrase exceptions and the PATH-SCOPED
    exceptions from tokens-ignore.txt, so an attribution permitted in LICENSE
    is still a finding in a prompt. ``exempt`` skips whole files for THIS
    gate only (the owner gate passes none)."""
    findings: list[Finding] = []
    for rel in _relfiles(root):
        if rel in exempt:
            continue
        try:
            for where, line in _text_lines(root, rel):
                for m in find_tokens(line, rx, ignore_rx, path=rel, scoped=scoped):
                    findings.append(Finding(gate, where, f"carries {m.group(0).lower()!r}"))
        except BinaryTextError as exc:
            findings.append(_unreadable(gate, rel, exc))
    return findings


def gate_dev_slug(root: Path) -> list[Finding]:
    rx = re.compile(re.escape(DEV_SLUG), re.IGNORECASE)
    findings: list[Finding] = []
    for rel in _relfiles(root):
        try:
            for where, line in _text_lines(root, rel):
                if rx.search(line):
                    findings.append(Finding("dev-slug", where,
                                            f"names the private dev repo {DEV_SLUG!r}"))
        except BinaryTextError as exc:
            findings.append(_unreadable("dev-slug", rel, exc))
    return findings


def compile_never_ship(terms: list[str]) -> re.Pattern[str] | None:
    """Case-insensitive, whole-word (letters and digits are the word), and a
    space inside a term matches any run of whitespace. Blank terms are no
    terms: an empty alternation would match at every position."""
    alts = sorted({r"\s+".join(re.escape(p) for p in t.split()) for t in terms or [] if t.strip()},
                  key=len, reverse=True)
    if not alts:
        return None
    return re.compile(rf"(?<![A-Za-z0-9])(?:{'|'.join(alts)})(?![A-Za-z0-9])", re.IGNORECASE)


#: What a wrapped comment line starts with — stripped when a term is looked
#: for across a line break (``... its own`` / ``# words ...``).
_LINE_LEAD = re.compile(r"^\s*(?:#+|//+|/?\*+|--|;+|<!--)?\s*")


def gate_never_ship(root: Path, terms: list[str] | None = None) -> list[Finding]:
    """No term an installed extension must never ship with — in any file,
    text or binary, in any file's path, or across a wrapped line.

    The terms are NOT in this module (it ships): okuro.extensions.never_ship
    reads them from every installed extension — its identity, what it
    registers, what it declares (``add_never_ship``) — and from the
    operator's ``$OKURO_HOME/release/never-ship.txt``. No exception file, no
    exempt path, no scan exclusion: unlike a customer token, nothing an
    extension names has a place in the release. An extension that cannot be
    read is a finding (fail closed).

    NO TERM IS A REFUSAL, never a pass. The terms come from the RUNNING
    interpreter's entry points, so the same machine resolves 35 under the
    dev venv and 0 under a fresh release venv — measured 2026-11-25 (audit
    e46e16aa, B2): a planted term was 1 finding under one and 0 under the
    other, and "no extension and no list" read as clean. A gate that checked
    nothing cannot say the tree is clean.
    ``terms`` is injectable for offline tests.
    """
    findings: list[Finding] = []
    if terms is None:
        from okuro.extensions.never_ship import never_ship_terms

        terms, problems = never_ship_terms()
        findings += [Finding("never-ship", where, why) for where, why in problems]
    rx = compile_never_ship(terms)
    if rx is None:
        findings.append(Finding(
            "never-ship", "(terms)",
            "no never-ship term resolved — this interpreter has no extension installed and "
            "$OKURO_HOME/release/never-ship.txt lists nothing, so the check would check nothing. "
            "Run the gates with the interpreter the extension is installed in, or list its "
            "words in never-ship.txt", refusal=True))
        return findings
    for rel in _relfiles(root):
        for m in rx.finditer(rel):
            findings.append(Finding("never-ship", rel, f"its path carries {m.group(0).lower()!r}"))
        lines = (Path(root) / rel).read_bytes().decode("utf-8", errors="replace").splitlines()
        for lineno, line in enumerate(lines, 1):
            for m in rx.finditer(line):
                findings.append(Finding("never-ship", f"{rel}:{lineno}",
                                        f"carries {m.group(0).lower()!r}"))
            if lineno < len(lines):
                head = line.rstrip()
                joined = f"{head} {_LINE_LEAD.sub('', lines[lineno], count=1)}"
                for m in rx.finditer(joined):
                    if m.start() < len(head) < m.end():
                        findings.append(Finding("never-ship", f"{rel}:{lineno}",
                                                f"carries {' '.join(m.group(0).split()).lower()!r} "
                                                "across a line break"))
        if _is_binary(Path(root) / rel):
            # the raw bytes above miss what a binary stores COMPRESSED (a PNG
            # zTXt/iTXt chunk): read the text it carries as well
            try:
                inside = list(_text_lines(root, rel))
            except BinaryTextError:
                inside = []  # no reader for this kind; its raw bytes were read above
            for where, line in inside:
                for m in rx.finditer(line):
                    findings.append(Finding("never-ship", where, f"carries {m.group(0).lower()!r}"))
    return findings


def gate_required_files(root: Path) -> list[Finding]:
    return [
        Finding("required-files", name, "required file missing from export")
        for name in REQUIRED_FILES
        if not (Path(root) / name).is_file()
    ]


def gate_installer_url(root: Path) -> list[Finding]:
    """bootstrap.sh/.ps1 must clone the RELEASE repo — verified, not rewritten."""
    findings: list[Finding] = []
    for name in ("bootstrap.sh", "bootstrap.ps1"):
        path = Path(root) / name
        if not path.is_file():
            findings.append(Finding("installer-url", name, "installer script missing"))
            continue
        if RELEASE_REPO_URL not in path.read_text(encoding="utf-8", errors="replace"):
            findings.append(Finding("installer-url", name,
                                    f"does not clone {RELEASE_REPO_URL}"))
    return findings


def gate_version_consistency(root: Path) -> list[Finding]:
    """Every site in the export states the SAME version, and no stale
    ``v0.x`` marketing residue survives in the prose a visitor reads first.

    The sites come from okuro.release.version — the same list the bump
    command writes — so the check cannot drift from the writer. Fails on the
    exact defect that shipped in release commit 3d602af6: a README badge
    reading v0.1.0 under a commit message saying okuro 3.0.0.
    """
    findings: list[Finding] = []
    seen = read_versions(root)
    for site in SITES:
        if site.path not in seen:
            findings.append(Finding("version-consistency", site.path, "version site missing from export"))
        elif seen[site.path] is None:
            findings.append(Finding("version-consistency", site.path, "states no recognisable version"))
    values = {v for v in seen.values() if v is not None}
    if len(values) > 1:
        truth = seen.get(SSOT)
        for path, value in sorted(seen.items()):
            if value is not None and value != truth:
                findings.append(Finding(
                    "version-consistency", path,
                    f"states {value} but {SSOT} states {truth} — run `okuro release bump {truth}`",
                ))
    for rel, lineno, text in residue(root):
        findings.append(Finding("version-consistency", f"{rel}:{lineno}", f"stale version residue {text!r}"))
    return findings


def host_terms() -> list[str]:
    """This host's network identity, read LIVE — never configured.

    * every address of this host's own interfaces —
      :func:`okuro.keys.proxy_trust.own_addresses`, the one reader okuro has
      (Docker/LXD bridges, veth pairs and link-local already dropped there) —
      minus loopback, which names every machine and so identifies none;
    * on a tailnet (``tailscale`` on PATH): the machine's MagicDNS name and
      host name, the tailnet's DNS suffix and name, and its tailnet addresses.

    Measured 2026-11-25 (audit e46e16aa, B1): this host's LAN and tailnet
    addresses sat in a shipped docstring and passed every gate, because no
    gate knew them. Raises when the interfaces cannot be read, or when
    tailscale is installed but does not answer — the owner gate then refuses
    instead of scanning blind.
    """
    from okuro.keys.proxy_trust import own_addresses

    terms = [str(ip) for ip in own_addresses() if not ip.is_loopback]
    exe = shutil.which("tailscale")
    if exe:
        proc = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            why = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no output"]
            raise RuntimeError(f"tailscale is installed but `tailscale status --json` failed "
                               f"({why[0]}) — start tailscaled so the gate can read this "
                               "machine's tailnet names")
        status = json.loads(proc.stdout)
        me = status.get("Self") or {}
        terms += [str(me.get("DNSName") or "").rstrip("."), str(me.get("HostName") or ""),
                  str(status.get("MagicDNSSuffix") or ""),
                  str((status.get("CurrentTailnet") or {}).get("Name") or "")]
        terms += [str(ip) for ip in me.get("TailscaleIPs") or []]
    return [t for t in terms if t]


#: Where an operator mounts their own filesystems (FHS: /mnt for the
#: admin's mounts, /media for removable ones): every name under them is the
#: operator's choice, so its path names THIS machine. Module-level so tests
#: can point them elsewhere.
MOUNT_PARENTS: tuple[str, ...] = ("/mnt", "/media")
#: Where an operator's own systemd units live (vendor units sit under
#: /usr/lib). The second entry is relative to the home directory.
UNIT_DIRS: tuple[str, ...] = ("/etc/systemd/system", ".config/systemd/user")
_UNIT_FILE = re.compile(
    r"^(?P<stem>.+?)@?\.(?:service|socket|timer|path|mount|automount|swap|target|slice|scope)"
    r"(?:\.[a-z]+)?$")


def _systemd_escape_path(path: str) -> str:
    """``systemd-escape --path``: ``/mnt/my disk`` → ``mnt-my\\x20disk``."""
    def esc(seg: str) -> str:
        return "".join(
            ch if ch.isascii() and (ch.isalnum() or ch in ":_" or (ch == "." and i)) else
            "".join(f"\\x{b:02x}" for b in ch.encode())
            for i, ch in enumerate(seg))
    return "-".join(esc(s) for s in path.split("/") if s)


def _path_spellings(path: str) -> list[str]:
    """A path as the tools around it spell it: itself, slash-as-dash (Cursor's
    workspace folders, Claude Code's project folders) and systemd's escaped
    unit name (``mnt-<name>.mount``)."""
    return [path, "-".join(s for s in path.split("/") if s), _systemd_escape_path(path)]


def _operator_profile() -> dict:
    """The operator's profile (okuro.yu.profile) — a seam for offline tests."""
    from okuro.yu.profile import get_profile_raw

    return get_profile_raw() or {}


def machine_terms() -> list[str]:
    """This machine's private NAMES, read LIVE — never configured.

    * the home directory as other tools spell it (:func:`_path_spellings`):
      a Cursor workspace folder or a systemd unit for a path under it names
      the operator's account even where the slash form never appears;
    * every mount point the operator named — each entry directly under
      :data:`MOUNT_PARENTS`, mounted now or long retired — in its path
      spellings. Never the bare name: a mount called ``backup`` or ``raid``
      is an ordinary word that would fire on every other line of code;
    * the profile's declared handle (``identity.handle``), bare;
    * the operator's own systemd units (:data:`UNIT_DIRS`) that carry the
      profile's process-naming prefix (``work_style.process_naming``, the
      text before ``{name}``): the unit stems, never the bare prefix. The
      convention says which units are the operator's, the directory says
      they exist on THIS host — a list, not a pattern, so no other
      hyphenated word can match.

    Measured 2026-12-01 (3.3.0 push audit): seven shipped comments carried a
    Cursor-escaped home path, a retired NAS mount (path and unit), an ISO
    mount and four host-only unit names, and passed every gate, because no
    gate knew these names. Raises when the profile cannot be read — the
    owner gate then refuses instead of scanning blind.
    """
    home = Path.home()
    terms = _path_spellings(str(home))[1:]  # the slash form is owner_terms' own
    for parent in MOUNT_PARENTS:
        base = Path(parent)
        if base.is_dir():
            for entry in sorted(base.iterdir()):
                terms += _path_spellings(str(entry))
    profile = _operator_profile()
    terms.append(str((profile.get("identity") or {}).get("handle") or ""))
    naming = str((profile.get("work_style") or {}).get("process_naming") or "")
    prefix = naming.split("{name}", 1)[0].strip() if "{name}" in naming else ""
    if len(prefix) >= 2:
        for d in UNIT_DIRS:
            unit_dir = Path(d) if d.startswith("/") else home / d
            if not unit_dir.is_dir():
                continue
            for entry in sorted(unit_dir.iterdir()):
                m = _UNIT_FILE.match(entry.name)
                if m and m.group("stem").startswith(prefix) and len(m.group("stem")) > len(prefix):
                    terms.append(m.group("stem"))
    return [t for t in terms if t]


def _authors(root: Path) -> list[tuple[str, str]]:
    """``(name, email)`` per ``[project] authors`` entry of the export's pyproject."""
    pyproject = Path(root) / "pyproject.toml"
    if not pyproject.is_file():
        return []
    with open(pyproject, "rb") as fh:
        authors = tomllib.load(fh).get("project", {}).get("authors", [])
    return [(str(a.get("name", "")), str(a.get("email", ""))) for a in authors]


def owner_terms(root: Path) -> list[str]:
    """The operator's identifying strings, DERIVED — never a literal here.

    This module ships in the export, so a literal owner name in it would be
    the gate's first, self-inflicted finding (the same reason DEV_SLUG is
    concatenated). Instead:

    * the export's own ``pyproject.toml`` ``[project] authors`` — the release
      DECLARES who wrote it, and that name and email may appear nowhere but
      the attribution files the scoped exceptions permit;
    * the machine conventions (``~/.okuro/config.yaml``): host name and LAN
      domain, GPU names and hardware strings, fixed ports;
    * the operator's home directory;
    * this host's network identity, read live (:func:`host_terms`):
      interface addresses, tailnet names and addresses;
    * this machine's private names, read live (:func:`machine_terms`): the
      handle, the home and mount paths as other tools spell them, the
      operator's own systemd units.

    Every operator gets a gate that knows THEIR machine, with no per-owner
    configuration. Terms shorter than MIN_TOKEN_LEN are dropped — they
    would false-positive on ordinary text.
    """
    from okuro.yu.conventions import get_conventions

    terms: list[str] = []
    for name, email in _authors(root):
        terms += [name, email]
    # The bare FIRST name too: the 2026-09-11 sweep took the owner's name
    # out of 143 source lines, and two new ones arrived from a parallel
    # session the same night — quoted remarks in comments carry the first
    # name alone, which the full-name term never sees. Same scoped
    # exception as the full name (inherited in owner_findings), so the
    # attribution files stay permitted.
    terms += [t.split()[0] for t in list(terms) if t and " " in t.strip()]
    conv = get_conventions() or {}
    host = conv.get("host") or {}
    terms += [host.get("name", ""), host.get("domain", "")]
    for gpu in conv.get("gpus") or []:
        terms += [gpu.get("name", ""), gpu.get("hardware", "")]
    for entry in (conv.get("ports") or {}).get("fixed") or []:
        terms.append(str(entry.get("port", "")))
    terms.append(str(Path.home()))
    terms += host_terms()
    terms += machine_terms()
    out: dict[str, None] = {}
    for t in terms:
        t = (t or "").strip().lower()
        if len(t) >= MIN_TOKEN_LEN:
            out.setdefault(t)
    return list(out)


def owner_findings(
    root: Path,
    terms: list[str] | None = None,
    scoped: dict[str, tuple[str, ...]] | None = None,
) -> list[Finding]:
    """Every owner-term hit in the export, after scoped exceptions.

    Separate from :func:`gate_owner` so the ratchet can be measured and
    re-pinned (``okuro release owner-baseline``) without the pass/fail
    wrapping. ``terms``/``scoped`` are injectable for offline tests.
    """
    if terms is None:
        try:
            terms = owner_terms(root)
        except Exception as exc:  # noqa: BLE001 — fail closed
            return [Finding("owner", "(owner terms)",
                            f"owner terms not derivable — refusing blind release: "
                            f"{type(exc).__name__}: {exc}", refusal=True)]
    if scoped is None:
        scoped = load_scoped_exceptions()
    # A first name derived from a scoped full name inherits that scope:
    # "jane doe @ LICENSE,NOTICE,pyproject.toml" permits "jane" in exactly
    # those files and nowhere else.
    scoped = dict(scoped)
    for full, paths in list(scoped.items()):
        first = full.split()[0] if " " in full.strip() else None
        if first and first in terms:
            scoped.setdefault(first, paths)
    # The author's handle (the e-mail's local part, e.g. "(jdoe)" after the
    # name in NOTICE) is attribution too: it inherits the union of the
    # author's name and e-mail scopes, and nothing wider.
    for name, email in _authors(root):
        handle = email.split("@", 1)[0].strip().lower() if "@" in email else ""
        paths = tuple(sorted(set(scoped.get(name.strip().lower(), ()))
                             | set(scoped.get(email.strip().lower(), ()))))
        if handle and handle in terms and paths:
            scoped.setdefault(handle, paths)
    rx = compile_tokens(terms)
    if rx is None:
        return [Finding("owner", "(owner terms)", "no owner terms derivable — refusing blind release",
                        refusal=True)]
    return _scan_tree(root, "owner", rx, compile_phrase_exceptions(), scoped)


#: Where the ratchet lives on the DEV side — next to this module, so it is
#: found in any install mode. Module-level so tests can point it elsewhere.
OWNER_BASELINE_PATH = Path(__file__).with_name(OWNER_BASELINE.rsplit("/", 1)[-1])


def read_owner_baseline() -> dict | None:
    """The pinned ratchet, or None when no baseline has been written."""
    if not OWNER_BASELINE_PATH.is_file():
        return None
    return json.loads(OWNER_BASELINE_PATH.read_text(encoding="utf-8"))


def write_owner_baseline(findings: list[Finding]) -> Path:
    """Pin the current residue: a total plus per-file counts. Paths only —
    the baseline names WHERE, never WHAT, so it carries no owner term.
    A refusal is not residue: pinning one would let the next blind run pass."""
    refused = [f for f in findings if f.refusal]
    if refused:
        raise ValueError(f"refusing to pin a refusal as residue: {refused[0].path} — {refused[0].detail}")
    per_file: dict[str, int] = {}
    for f in findings:
        rel = f.path.rsplit(":", 1)[0]
        per_file[rel] = per_file.get(rel, 0) + 1
    OWNER_BASELINE_PATH.write_text(
        json.dumps({"total": len(findings), "files": dict(sorted(per_file.items()))}, indent=2) + "\n",
        encoding="utf-8",
    )
    return OWNER_BASELINE_PATH


def gate_owner(
    root: Path,
    terms: list[str] | None = None,
    scoped: dict[str, tuple[str, ...]] | None = None,
    baseline: dict | None = None,
) -> list[Finding]:
    """Owner residue may only ever FALL — a ratchet, not a zero.

    The content gate protects customers with a CRM-generated list; nothing
    protected the owner once the attribution exception retracted the name
    and email globally (2026-09-09). This gate has its own derived term list
    (:func:`owner_terms`) and a committed baseline count. Hits within the
    baseline pass — they are known, functional residue being swept file by
    file — and ONE hit above it fails the release, listing every hit so the
    new one is visible. No baseline at all is a refusal: an unpinned ratchet
    is not a ratchet. The baseline file itself must not ship.
    """
    if baseline is None:
        baseline = read_owner_baseline()
    if baseline is None:
        return [Finding("owner", OWNER_BASELINE,
                        "no owner baseline pinned — run `okuro release owner-baseline <export>`")]
    findings = owner_findings(root, terms, scoped)
    out: list[Finding] = [f for f in findings if f.refusal]  # never residue, whatever the baseline
    findings = [f for f in findings if not f.refusal]
    if (Path(root) / OWNER_BASELINE).exists():
        out.append(Finding("owner", OWNER_BASELINE, "the ratchet baseline shipped — manifest exclusion rotted"))
    if len(findings) > baseline["total"]:
        out.append(Finding("owner", "(ratchet)",
                           f"owner residue rose to {len(findings)} — baseline pins {baseline['total']}; "
                           "sweep the new hit, never raise the baseline"))
        out.extend(findings)
    return out


#: Shape-detector false positives in the REAL export, each read by hand on
#: 2026-11-25 (the 835f1bf77 export: 6 hits, all from the secret-NAMED
#: heuristic, none a credential). An entry is (path, evidence, line pin) —
#: the pin is the first 16 hex of sha256 over the stripped line, so editing
#: that line ends the permission and a human looks again; a vendor key, a
#: PEM key, a JWT, a URL password or a vault value in the same file is a
#: different evidence and always fails. Never add an entry without reading
#: the line; tests/release/test_gates.py proves every entry still matches.
SECRET_ALLOWLIST: frozenset[tuple[str, str, str]] = frozenset({
    # an SQLite FTS5 tokenizer option (unicode61, remove_diacritics 2)
    ("src/okuro/db/migrations/016_trace_store.sql", "hardcoded credential: tokenize=…", "254304649eb64edb"),
    ("src/okuro/db/migrations/057_cortex_fts.sql", "hardcoded credential: tokenize=…", "254304649eb64edb"),
    ("src/okuro/db/migrations/101_agent_memory_fts.sql", "hardcoded credential: tokenize=…",
     "254304649eb64edb"),
    # the keyring entry's NAME (integration/telegram/bot_token), read at runtime
    ("src/okuro/ingress/adapters/telegram.py", "hardcoded credential: KEYRING_TOKEN_NAME=…",
     "225e86dada6619de"),
    ("src/okuro/orchestrator/api/integrations.py", "hardcoded credential: KEYRING_TOKEN_NAME=…",
     "225e86dada6619de"),
    # a comment explaining how a role id splits into words
    ("src/okuro/roles/skills.py", "hardcoded credential: tokens=…", "1729aa6ed2fda641"),
})


def _line_pin(line: str) -> str:
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()[:16]


def gate_secrets(root: Path) -> list[Finding]:
    """No credential in any shipped file: every text file (svg, lockfiles,
    source maps and minified bundles included) and the text inside every
    shipped binary (:func:`_text_lines`).

    The detector is the SECRET guard's own (okuro.cli.guard_content) — the
    same one the release clone's pre-commit hook runs: ``find_secrets`` for
    credential SHAPES (vendor-prefixed keys, PEM private keys, JWTs, URL
    passwords, a secret-named variable holding a long literal) and the
    vault matcher for this machine's actual keyring values, whatever their
    shape. Until this gate, that hook was the only secret check on shipped
    bytes — a stale copy, skipped by an env var or ``--no-verify``, leaving
    no receipt. Measured 2026-11-25 (audit e46e16aa, S2): a planted GitHub
    token and a PEM private key passed all ten cheap gates.

    NO path exemption — not even guard_content.py, which the commit-time
    hook exempts: the shipped detector carries patterns, never a credential
    shape, and the gate proves it. The only permission is
    :data:`SECRET_ALLOWLIST`, one hand-read line each. A finding names the
    kind and the variable or vault NAME, never the value. Fail closed: a
    detector that cannot run, or a binary whose text cannot be read, is a
    refusal. A locked vault holds no values to match — the shape detector
    still runs.
    """
    try:
        from okuro.cli.guard_content import find_secrets
        from okuro.keyring.redact import contains_secret

        findings: list[Finding] = []
        for rel in _relfiles(root):
            try:
                for where, line in _text_lines(root, rel):
                    for kind, evidence in find_secrets(line):
                        detail = f"{kind}: {evidence}"
                        if (rel, detail, _line_pin(line)) not in SECRET_ALLOWLIST:
                            findings.append(Finding("secrets", where, detail))
                    name = contains_secret(line)
                    if name:
                        findings.append(Finding("secrets", where, f"keyring value: {name}"))
            except BinaryTextError as exc:
                findings.append(_unreadable("secrets", rel, exc))
        return findings
    except Exception as exc:  # noqa: BLE001 — fail closed
        return [Finding("secrets", "(detector)",
                        f"secret scan could not run — refusing blind release: {type(exc).__name__}: {exc}",
                        refusal=True)]


def gate_roles_released(root: Path) -> list[Finding]:
    """Every role text the release ships was released by the owner.

    Owner rule 2026-11-03: a role is private until he releases that exact
    text to public (okuro.roles.release). No token list can see what a text
    MEANS — the 2026-11-02 leak passed every other gate — so this gate asks
    the ledger, text by text. What it refuses becomes a request in the
    owner's queue. An unreadable ledger is a finding (fail closed).
    """
    from okuro.roles.release import gate_findings

    return [Finding("roles-released", rid, why) for rid, why in gate_findings(root)]


def gate_install_smoke(root: Path) -> list[Finding]:
    """Fresh venv → pip install → ``okuro --version`` → MCP server builds →
    the full UI build.
    Catches allowlist rot before a public user does. Slow by nature; run it
    last.

    THE UI BUILD IS PART OF THE SMOKE, not optional. install.sh runs
    scripts/build-frontend.sh and dies if it fails — so an export whose UI
    does not build is an export that does not install, and the gate must say
    so. Measured 2026-09-12 on a Mac: pip and ``okuro --version`` were green
    while ``pnpm build:export-deck`` had been failing on every machine for
    seven weeks (a vite alias missing from one of three configs). The build
    is checked by the same script the installer runs, in the throwaway copy,
    and the three outputs the API serves must exist afterwards.

    Installs from a THROWAWAY COPY, never from ``root``: pip's build (and
    okuro's own build hook) writes into the source tree — ``__pycache__``,
    downloaded embed models — and a gate must never mutate the artifact it
    verifies. Proven live: the first release commit copied smoke droppings
    into the release repo and its own .gitignore refused them.
    """
    with tempfile.TemporaryDirectory(prefix="okuro-release-smoke-") as tmp:
        venv = Path(tmp) / "venv"
        workcopy = Path(tmp) / "tree"
        shutil.copytree(root, workcopy)
        if shutil.which("node") is None or shutil.which("bash") is None:
            return [Finding("install-smoke", "scripts/build-frontend.sh",
                            "cannot verify the UI build — node is not on this host's PATH")]
        fe = workcopy / "src" / "okuro" / "web" / "frontend"
        web = workcopy / "src" / "okuro" / "web"
        build_and_check = (
            f'bash "{workcopy}/scripts/build-frontend.sh" "{fe}"'
            f' && test -f "{web}/dist/index.html"'
            f' && test -f "{web}/export-dist/export.html"'
            f' && test -f "{web}/export-dist/deck/export-deck.html"'
        )
        steps: list[list[str]] = [
            [sys.executable, "-m", "venv", str(venv)],
            [str(venv / "bin" / "pip"), "install", "--quiet", "-e", str(workcopy)],
            [str(venv / "bin" / "okuro"), "--version"],
            # The MCP server is okuro's surface for every agent. It is built
            # from the FRESHLY RESOLVED dependencies — the one place an
            # unpinned library shows itself. 2026-09-12: pip resolved mcp
            # 2.2.0 on two fresh machines, Server.list_tools() was gone, the
            # orchestrator failed to start, and `okuro --version` was green.
            [str(venv / "bin" / "python"), "-c",
             "from okuro.mcp._registry import build_mcp_server; build_mcp_server()"],
            ["bash", "-c", build_and_check],
        ]
        for cmd in steps:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout).strip().splitlines()[-15:]
                return [Finding("install-smoke", " ".join(cmd[-2:]),
                                "failed:\n    " + "\n    ".join(tail))]
    return []


def gate_spend(root: Path) -> list[Finding]:
    """Run every stock background job with recording fake AI CLIs and refuse
    any AI call that new input does not explain — see
    :mod:`okuro.release.spend_check` for the rules.

    The gate that 3.1.1 lacked: every other gate reads the tree; this one RUNS
    it. 3.1.1 passed all nine and then made one model call per file of a fresh
    install in a single cortex run, and one per saved file after that.

    Fail-closed like the others: a check that cannot run is a finding.
    """
    from .spend_check import render_report, run_spend_check

    src = Path(root) / "src"
    if not (src / "okuro").is_dir():
        return [Finding("spend", "src/okuro", "no okuro package in the tree — cannot run the spend check")]
    try:
        report = run_spend_check(src, log=lambda *_: None)
    except Exception as exc:  # noqa: BLE001 — fail closed
        return [Finding("spend", "(sandbox)", f"spend check could not run: {type(exc).__name__}: {exc}")]
    if report.passed:
        return []
    out = [Finding("spend", "(report)", render_report(report))]
    out += [Finding("spend", f.split(":", 1)[0], f) for f in report.findings]
    return out


#: Cheap and deterministic first; the slow, sandboxed runs last.
GATES = (
    gate_required_files,
    gate_installer_url,
    gate_version_consistency,
    gate_zero_tests,
    gate_binaries,
    gate_dev_slug,
    gate_never_ship,
    gate_content,
    gate_owner,
    gate_secrets,
    gate_roles_released,
    gate_spend,
    gate_install_smoke,
)


def gate_name(gate) -> str:
    """The key a gate's findings are reported under — ``gate_install_smoke``
    is ``install-smoke``. One spelling, shared by the run and the receipt."""
    return gate.__name__.removeprefix("gate_").replace("_", "-")


def run_gates(root: Path, *, smoke: bool = True) -> dict[str, list[Finding]]:
    """Run every gate; the dict carries ONE key per gate that ran.

    ``smoke=False`` skips the two slow gates (install-smoke and spend) for
    fast iteration — publish refuses a verdict produced that way, so the skip
    cannot leak a release.
    """
    results: dict[str, list[Finding]] = {}
    for gate in GATES:
        if gate in (gate_install_smoke, gate_spend) and not smoke:
            continue
        results[gate_name(gate)] = gate(Path(root))
    return results


def verdict(results: dict[str, list[Finding]], *, smoke_ran: bool) -> bool:
    """True only when every gate ran and none found anything.

    The spend gate must be IN the results: a verdict assembled without it
    (a caller that builds its own gate list, an older run_gates) proves
    nothing about AI calls, and that is the gap 3.1.1 shipped through.
    """
    return smoke_ran and "spend" in results and all(not f for f in results.values())
