# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The tests DIRECTLY affected by a change — what runs after a merge
#   (owner rule 2026-10-27: the full suite runs only before a push). One answer
#   for the watch after merge and for a session that merges.
# index: WIDE | FRONTEND | CONTRACT_SCAN | changed_files | merge_base | changed_since | module_of |
#   contract_scans | select | Selection
# AGENT_HEADER_END -->
"""The tests directly affected by a set of changed files.

OWNER RULE (2026-10-27): "if merges are done, i need you to run tests that are
directly affected by the changes. the full suite must only run, before push."

DIRECTLY means one hop, read from the test files themselves, never an import
closure (a closure over a core module such as ``orchestrator.state`` is most
of the suite again). A test file is selected when:

* it changed itself;
* it names a changed module — ``okuro.a.b`` in an import, a monkeypatch target
  or an ``import_module`` string, or ``from okuro.a import b``;
* it sits in the changed module's mirrored test folder (``src/okuro/a/b.py``
  -> ``tests/a/``) and its file name carries the module's name
  (``test_*b*.py``) — the test that owns a module often reaches it through a
  neighbour (``test_b5_plan_queue.py`` drives ``plan_queue`` via ``engine``);
* a changed ``conftest.py`` or package ``__init__.py`` below ``tests/`` serves
  it (same folder or below);
* it IMPORTS a changed helper module under ``tests/`` (dotted, relative, or a
  bare import from the helper's own folder) or names it by file name or path —
  never because the helper's name occurs as a word in its text;
* it names a changed non-Python fixture file under ``tests/`` by file name;
* it names a changed non-Python file under ``src/okuro`` or ``scripts`` by its
  file name (a workflow YAML, a migration, a prompt);
* it is selected by the module that LOADS a changed non-Python file under
  ``src/okuro`` — one hop, by the module rules above (ba32f775: a test that
  reads ``ui_manual.json`` through ``okuro.web.ui_manual`` never names the
  file). A module loads a file when it anchors on its own location
  (``__file__``, ``__package__``, ``importlib.resources``) and its string
  literals name the file: its file name (``"ui_manual.json"``,
  ``"prompts/brief.md"``), or the first folder below the module's own folder
  (``Path(__file__).parent / "data" / "builtin"``, the rest built at run time
  or from a request path — a static mount serves everything below it). Prose
  that mentions the name is not a literal that names it.

CONTRACT SCANS ARE IN EVERY SET. A test that reads EVERY file of a kind — a
lint over src/okuro, a census, a ratchet — is named by no changed file, so the
rules above never select it, yet any change of that kind is one it judges.
Measured 2026-11-20/21: three such reds reached main through merges whose
affected set left them out (todo 4da7f565). Such a file opts in with a line of
its own that reads ``# okuro:contract-scan`` (a reason may follow), the Python
twin of the vitest marker in scripts/frontend_contract_gate.py, and every
non-empty change selects it. The set is data: a new scan gates from the commit
that adds its marker. A marked file must stay fast and read-only.

A change whose reach is the whole suite (``WIDE``: the root conftest, the
project and dependency files) is listed as wide and selects only the contract
scans — the pre-push full suite covers the rest. Frontend files are vitest's:
they land in ``unmatched``, never in a pytest run of their own.
"""

from __future__ import annotations

import ast
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

#: Files whose reach is the whole suite: never a reason to run it after a merge.
WIDE = frozenset({"tests/conftest.py", "pyproject.toml", "requirements-lock.txt",
                  "setup.cfg", "setup.py"})

#: File names too generic to select a test by (``config.yaml`` would select
#: every test that writes one).
_GENERIC_NAMES = frozenset({"__init__.py", "config.yaml", "config.json", "README.md",
                            "index.ts", "index.tsx", "package.json"})


#: The opt-in line of a repo-wide contract scan. Anchored, so a test that QUOTES
#: the marker in a string or a sentence does not opt in by accident.
CONTRACT_SCAN = re.compile(r"^# okuro:contract-scan(?: .*)?$", re.M)

#: The reason a contract scan carries in ``Selection.why``.
SCAN_REASON = "contract scan — reads every file of its kind"


@dataclass
class Selection:
    tests: list[str] = field(default_factory=list)          # repo-relative, sorted
    why: dict[str, list[str]] = field(default_factory=dict)  # test -> reasons
    wide: list[str] = field(default_factory=list)           # changed, reach = all
    unmatched: list[str] = field(default_factory=list)      # changed, no test names it
    scans: list[str] = field(default_factory=list)          # the contract scans in ``tests``


def changed_files(repo: Path, base: str, head: str = "HEAD") -> list[str]:
    """Paths changed between ``base`` and ``head`` (added, modified, renamed to)."""
    out = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=ACMR", base, head],
        capture_output=True, text=True, check=True).stdout
    return sorted({line.strip() for line in out.splitlines() if line.strip()})


def merge_base(repo: Path, ref: str = "main") -> str:
    """Where this checkout's branch left ``ref`` (``HEAD`` itself on main)."""
    return subprocess.run(["git", "-C", str(repo), "merge-base", "HEAD", ref],
                          capture_output=True, text=True, check=True).stdout.strip()


def changed_since(repo: Path, base: str) -> list[str]:
    """Everything a session has changed since ``base``: commits, the working
    tree (staged or not) and untracked files — what an agent has to test
    before it commits, not only what it already committed."""
    tracked = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=ACMR", base],
        capture_output=True, text=True, check=True).stdout
    untracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
        capture_output=True, text=True, check=True).stdout
    return sorted({ln.strip() for ln in (tracked + untracked).splitlines() if ln.strip()})


def module_of(path: str) -> str:
    """``src/okuro/a/b.py`` -> ``okuro.a.b``; ``src/okuro/a/__init__.py`` ->
    ``okuro.a``; anything else -> ""."""
    p = PurePosixPath(path)
    if p.suffix != ".py" or p.parts[:2] != ("src", "okuro"):
        return ""
    parts = list(p.with_suffix("").parts[1:])
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


#: The frontend's own tree: vitest's, never a loader's data (a module serving
#: ``frontend/dist`` would otherwise select its tests for every .tsx change).
FRONTEND = "src/okuro/web/frontend/"

#: A module that opens a file by its own location.
_ANCHOR = re.compile(r"\b(?:__file__|__package__|importlib\.resources|importlib_resources)\b")


def _literals(text: str) -> tuple[set[str], set[str]]:
    """(every string literal, every ``/``-separated segment of one) in ``text``;
    docstrings count like any literal, comments do not."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set(), set()
    lits = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    return lits, {seg for s in lits for seg in s.strip("/").split("/") if seg}


def _loads(module: PurePosixPath, lits: set[str], segs: set[str], data: PurePosixPath) -> bool:
    """Whether the module at ``module`` names the data file ``data`` (both
    repo-relative): by its file name, or — when the file sits below the
    module's folder — by the FIRST folder below it.

    THE FIRST FOLDER, NOT EVERY ONE (905e0765). A module that anchors on a
    folder of its own serves everything below it: tour_page.py names
    "onboarding" and builds the rest of the path from the request. Requiring
    every folder in between as a literal left 85 onboarding audio files and 6
    canon registry files with no loader. Measured on main 6d9deb150 over the
    460 tracked data files: the first-folder rule matches 91 of the 113
    unmatched, through exactly two modules (web/tour_page.py, canon/registry.py)
    and no other; every file the old rule matched still matches."""
    if data.name not in _GENERIC_NAMES and any(
            s == data.name or s.endswith("/" + data.name) for s in lits):
        return True
    here = module.parent
    if data.parent == here or here not in data.parents:
        return False
    return data.relative_to(here).parts[0] in segs


def _test_files(repo: Path) -> list[str]:
    return sorted(str(p.relative_to(repo)) for p in (repo / "tests").rglob("test_*.py"))


def contract_scans(repo: Path) -> list[str]:
    """Every test file under ``tests/`` that carries the contract-scan line."""
    out = []
    for t in _test_files(repo):
        try:
            body = (repo / t).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if CONTRACT_SCAN.search(body):
            out.append(t)
    return out


def _from_imports(text: str) -> set[tuple[str, str]]:
    """{(module, name)} of every absolute ``from module import name``."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    return {(n.module, a.name) for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom) and n.module and not n.level
            for a in n.names}


def _names_module(text: str, imports: set[tuple[str, str]], mod: str, is_pkg: bool) -> bool:
    # A package's dotted name followed by ".x" is a submodule — that one's own
    # change, not the package's.
    tail = r"(?!\.\w)" if is_pkg else ""
    if re.search(rf"(?<![\w.]){re.escape(mod)}\b{tail}", text):
        return True
    parent, _, leaf = mod.rpartition(".")
    return bool(parent) and (parent, leaf) in imports


def _imports_helper(test: str, body: str, helper: PurePosixPath) -> bool:
    """Whether test file ``test`` imports the helper module at ``helper``
    (``tests/a/b/h.py``): by its dotted name (an import, a monkeypatch target,
    ``from tests.a.b import h``), by a relative import that resolves to it, by
    a bare ``import h`` / ``from h import x`` from the helper's own folder
    (pytest puts that folder on ``sys.path``), or by its repo path (or, from
    its own folder, its file name) — a helper a test RUNS rather than imports."""
    dotted = ".".join(helper.with_suffix("").parts)
    if _names_module(body, _from_imports(body), dotted, False) or str(helper) in body:
        return True
    here = PurePosixPath(test).parent
    same_folder = here == helper.parent
    # A bare file name only from the helper's own folder: `harness.py` in a
    # docstring elsewhere is some other folder's harness.
    if same_folder and re.search(rf"(?<![\w./-]){re.escape(helper.name)}\b", body):
        return True
    try:
        tree = ast.parse(body)
    except SyntaxError:
        return False
    target = helper.with_suffix("").parts
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if same_folder and any(a.name == helper.stem for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = here.parts[: len(here.parts) - (node.level - 1)] if node.level > 1 else here.parts
                mod = tuple((node.module or "").split(".")) if node.module else ()
                if base + mod == target:
                    return True
                if base + mod == target[:-1] and any(a.name == helper.stem for a in node.names):
                    return True
            elif same_folder and node.module == helper.stem:
                return True
    return False


def select(repo: Path, changed: list[str]) -> Selection:
    """The test files directly affected by ``changed`` (repo-relative paths)."""
    sel = Selection()
    tests = _test_files(repo)
    texts: dict[str, str] = {}

    def text(t: str) -> str:
        if t not in texts:
            try:
                texts[t] = (repo / t).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                texts[t] = ""
        return texts[t]

    imports: dict[str, set[tuple[str, str]]] = {}

    def add(t: str, why: str) -> None:
        sel.why.setdefault(t, []).append(why)

    owned: dict[str, list[tuple[str, str]]] = {}

    def module_tests(path: str, mod: str) -> list[tuple[str, str]]:
        """The tests a change of module ``mod`` (at ``path``) selects, with why —
        once per module: 290 migrations share one loader (db/sqlite.py)."""
        if path not in owned:
            owned[path] = _module_tests(path, mod)
        return owned[path]

    def _module_tests(path: str, mod: str) -> list[tuple[str, str]]:
        p = PurePosixPath(path)
        is_pkg = p.name == "__init__.py"
        mirror = "tests/" + "/".join(p.parts[2:-1]) + "/" if len(p.parts) > 3 else "tests/"
        stem = p.parent.name if is_pkg else p.stem
        out = []
        for t in tests:
            body = text(t)
            if mod in body or mod.rpartition(".")[2] in body:
                imp = imports.setdefault(t, _from_imports(body))
                if _names_module(body, imp, mod, is_pkg):
                    out.append((t, f"names {mod}"))
                    continue
            if t.startswith(mirror) and stem in PurePosixPath(t).stem:
                out.append((t, f"owns {mod} by name in {mirror}"))
        return out

    sources: dict[str, tuple[set[str], set[str]]] | None = None

    def loaders(path: str) -> list[str]:
        """The modules under src/okuro that load the data file ``path``."""
        nonlocal sources
        if sources is None:
            sources = {}
            for m in sorted((repo / "src" / "okuro").rglob("*.py")):
                rel = str(m.relative_to(repo))
                if rel.startswith(FRONTEND):
                    continue
                try:
                    body = m.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if _ANCHOR.search(body):
                    sources[rel] = _literals(body)
        data = PurePosixPath(path)
        return [m for m, (lits, segs) in sources.items() if _loads(PurePosixPath(m), lits, segs, data)]

    for path in changed:
        p = PurePosixPath(path)
        if path in WIDE:
            sel.wide.append(path)
            continue
        before = len(sel.why)
        hit = False
        if p.parts[:1] == ("tests",) and p.name.startswith("test_") and p.suffix == ".py":
            if (repo / path).is_file():
                add(path, "changed")
                hit = True
        elif p.parts[:1] == ("tests",) and p.name == "conftest.py":
            folder = str(p.parent) + "/"
            for t in tests:
                if t.startswith(folder):
                    add(t, f"its conftest {path} changed")
                    hit = True
        elif p.parts[:1] == ("tests",) and p.name == "__init__.py":
            # A test package's marker: every test imported through it — its
            # folder and below, the conftest rule's reach.
            folder = str(p.parent) + "/"
            for t in tests:
                if t.startswith(folder):
                    add(t, f"its package {path} changed")
                    hit = True
        elif p.parts[:1] == ("tests",) and p.suffix == ".py":
            # A helper module: the tests that IMPORT it, never the tests whose
            # text merely holds its name as a word — `harness` matched 72 files
            # and `__init__` 347 (measured 2026-11-17: 403 selected for 22).
            for t in tests:
                body = text(t)
                if p.stem not in body:
                    continue
                if _imports_helper(t, body, p):
                    add(t, f"imports {path}")
                    hit = True
        elif p.parts[:1] == ("tests",):
            # A fixture file: the tests that name it by its file name.
            for t in tests:
                if re.search(rf"(?<![\w-]){re.escape(p.name)}(?![\w-])", text(t)):
                    add(t, f"uses {path}")
                    hit = True
        elif mod := module_of(path):
            for t, why in module_tests(path, mod):
                add(t, why)
                hit = True
        elif p.parts[:2] == ("src", "okuro") or p.parts[:1] == ("scripts",):
            if p.name not in _GENERIC_NAMES:
                for t in tests:
                    if p.name in text(t):
                        add(t, f"names {p.name}")
                        hit = True
            if p.parts[:2] == ("src", "okuro") and not path.startswith(FRONTEND):
                # one hop through the module that opens it (ba32f775)
                for loader in loaders(path):
                    lmod = module_of(loader)
                    for t, why in module_tests(loader, lmod):
                        add(t, f"loads {path} through {lmod}: {why}")
                        hit = True
        if not hit and len(sel.why) == before:
            sel.unmatched.append(path)

    if changed:
        sel.scans = contract_scans(repo)
        for t in sel.scans:
            add(t, SCAN_REASON)
    sel.tests = sorted(sel.why)
    return sel


__all__ = ["CONTRACT_SCAN", "SCAN_REASON", "WIDE", "Selection", "changed_files",
           "changed_since", "contract_scans", "merge_base", "module_of", "select"]
