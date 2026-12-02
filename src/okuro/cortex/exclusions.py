# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Single source of truth for cortex file/dir exclusion — gitignore-correct semantics
# index:
#   imports
#   DEFAULT_DIR_DENY
#   DEFAULT_FILE_DENY_PATTERNS
#   DEFAULT_KEEP_OVERRIDES
#   class ExclusionMatcher
#   def build_matcher
#   def compile_matcher
#   def rg_exclusion_args
# AGENT_HEADER_END -->
"""Single source of truth for cortex file/directory exclusion.

Previous behaviour used ``fnmatch`` with patterns like ``**/node_modules/**``.
``fnmatch`` does NOT honour ``**`` the way gitignore / globstar do, so any
top-level ``node_modules`` / ``.git`` / ``dist`` was leaking through and
getting enqueued for LLM enrichment.

This module replaces every ad-hoc exclusion site (scanner.should_scan,
vectorstore.index_directory) with one matcher that:

1. Prunes by directory part-name (fast, dir-walk friendly).
2. Applies gitignore-correct globs via ``pathspec`` for everything else.
3. Honours the repo's own ``.gitignore`` files when present.
4. Lets callers re-include high-signal files (README, docs, configs) via
   an explicit allowlist that wins over the deny list.

Keeping this in one place means future drift can't silently degrade
coverage: change the rule here, every scanner picks it up.

WHAT cortex indexes is decided by root registration alone (projects table,
``okuro cortex add|discover|deactivate``). Inside a root this module excludes
only technical noise and file types — tool state and worktree copies
(.git, node_modules, .claude, .worktrees), build output, generated files,
.gitignore, the data-exhaust heuristic, a per-root ``.okuro/cortex-exclude``.
Never a project, vendor or repo name, and never for volume or cost: the
owner works on those files; description cost is controlled at the description
step (purpose.derive_purpose first, model calls budgeted), not by hiding code.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

import pathspec


# Directory part-names that should never be descended into. Cheap to check
# against ``path.parts``. Root-level matches are honoured (the original
# fnmatch bug).
DEFAULT_DIR_DENY: frozenset[str] = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".next",
    ".cache",
    "dist",
    "build",
    "coverage",
    "vendor",
    "site-packages",
    ".pnpm",
    ".pnpm-store",
    ".github",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".idea",
    ".vscode",
    ".claude",
    ".codex",
    ".gemini",
    ".cursor",
    ".worktrees",
    "release",
    "out",
    ".turbo",
    ".parcel-cache",
    ".svelte-kit",
})

# File-level deny patterns (gitignore semantics). These run via pathspec.
DEFAULT_FILE_DENY_PATTERNS: tuple[str, ...] = (
    "**/*.min.js",
    "**/*.min.css",
    "**/*.map",
    # Dependency lock files: generated, often megabytes, and no search answer
    # lives in them. ``*.lock`` covers yarn/Cargo/poetry/uv/composer/Gemfile/
    # Pipfile/flake/bun/deno/pubspec/mix/Podfile; the rest end otherwise. A
    # package-lock.json was among the files a GPU-less host's CPU embedder could not
    # finish in time (2026-11).
    "**/*.lock",
    "**/package-lock.json",
    "**/npm-shrinkwrap.json",
    "**/pnpm-lock.yaml",
    "**/go.sum",
    "**/packages.lock.json",
    "**/gradle.lockfile",
    "**/Package.resolved",
    "**/.DS_Store",
    "**/._*",
    "**/*.egg-info/**",
    # cortex's own metadata is never an indexable target.
    "**/.okuro-index.yaml",
    "**/.agent_scan_marker",
    # Agent worktree pollution (1.2 / audit F2). ``.claude`` is already a
    # part-name deny above, which transitively prunes ``.claude/worktrees``
    # — but the audit (2026-06-01) found 28,739 docs already indexed there
    # because they were ingested *before* ``.claude`` was denied (worktree
    # docs indexed 2026-05-11..2026-05-19 16:07; ``.claude`` denied
    # 2026-05-19 20:36). The deny only prevents *future* indexing; existing
    # rows are purged retroactively by `okuro cortex reclaim`
    # (reconcile-on-exclude). These patterns add the non-``.claude`` worktree
    # layouts. Kept as gitignore patterns (not part-name denies) so they
    # stay overridable by the keep-list and per-root ``.okuro/cortex-exclude``.
    "**/.worktrees/**",
    ".worktrees/**",
    "**/.claude/worktrees/**",
)

# High-signal files we explicitly KEEP even if a broader rule would deny
# them. Pathspec semantics — these are evaluated last, override = True.
DEFAULT_KEEP_OVERRIDES: tuple[str, ...] = (
    "README.md",
    "**/README.md",
    "pyproject.toml",
    "**/pyproject.toml",
    "package.json",
    "**/package.json",
    "Dockerfile",
    "**/Dockerfile",
    "compose.yaml",
    "**/compose.yaml",
    "docker-compose.yml",
    "**/docker-compose.yml",
    "vite.config.ts",
    "vite.config.js",
    "**/vite.config.*",
    "tsconfig.json",
    "**/tsconfig.json",
)

# Optional per-root override file. Lives at <root>/.okuro/cortex-exclude
# (gitignore syntax, one pattern per line). Empty / missing is fine.
PER_ROOT_OVERRIDE_RELPATH = Path(".okuro") / "cortex-exclude"


# ---------------------------------------------------------------------------
# Data-exhaust heuristic (F3)
# ---------------------------------------------------------------------------
# Data-format files (``.json`` etc.) are real source on many installs
# (``package.json``, ``tsconfig.json``, ``*.config.json``, schemas) but are
# *also* the shape generated-data exhaust takes (a directory of 15k machine-
# written JSON blobs). A path glob can't tell them apart install-generically,
# so we use HEURISTIC signals over the file + its directory instead. All
# thresholds are module constants so a per-root override (the ``.okuro/
# cortex-exclude`` file already handles path-based escapes) or a future config
# surface can tune them without code edits.

# Extensions treated as *data* formats — candidates for the exhaust heuristic.
# Code/markup extensions (.py/.ts/.md/...) are never data-exhaust by this rule.
DATA_EXHAUST_EXTENSIONS: frozenset[str] = frozenset({
    ".json",
    ".ndjson",
    ".jsonl",
    ".geojson",
})

# Hand-written config/manifest JSON we must NEVER skip, regardless of size or
# directory density. Matched on the lowercased filename (basename).
DATA_EXHAUST_KEEP_FILENAMES: frozenset[str] = frozenset({
    "package.json",
    "tsconfig.json",
    "tsconfig.base.json",
    "composer.json",
    "manifest.json",
    "components.json",
    "deno.json",
    "deno.jsonc",
    "biome.json",
    "renovate.json",
    "lerna.json",
    "nx.json",
    "turbo.json",
    "vercel.json",
    "now.json",
    "angular.json",
    "app.json",
    "babel.config.json",
    "jsconfig.json",
})

# Per-file byte ceiling. Above this a data-format file looks like a dump, not a
# hand-authored manifest. 256 KB comfortably clears real configs (lock files,
# which pass it, are denied by name in DEFAULT_FILE_DENY_PATTERNS).
DATA_EXHAUST_MAX_BYTES: int = 256 * 1024

# Per-directory density: a directory holding more than this many files of the
# SAME data extension looks machine-generated (a data lake), not a config dir.
DATA_EXHAUST_DIR_COUNT: int = 50

# Minified / single-giant-line detector: if the first line alone exceeds this
# many bytes the file is almost certainly a minified blob or a one-line giant
# array, not something a human edits.
DATA_EXHAUST_MAX_FIRST_LINE_BYTES: int = 100 * 1024


def _is_kept_data_filename(name: str) -> bool:
    """True for hand-written config JSON we always keep.

    Covers the explicit allowlist plus the ``*.config.json`` convention
    (``vite.config.json``, ``jest.config.json``, …) which is human-authored.
    """
    low = name.lower()
    if low in DATA_EXHAUST_KEEP_FILENAMES:
        return True
    if low.endswith(".config.json"):
        return True
    return False


def is_data_exhaust(
    file_path: Path,
    *,
    sibling_same_ext_count: Optional[int] = None,
    max_bytes: int = DATA_EXHAUST_MAX_BYTES,
    dir_count_threshold: int = DATA_EXHAUST_DIR_COUNT,
    max_first_line_bytes: int = DATA_EXHAUST_MAX_FIRST_LINE_BYTES,
) -> bool:
    """Heuristic: is ``file_path`` generated data-exhaust (skip) vs source (keep)?

    Returns ``True`` only for *data-format* files (see
    :data:`DATA_EXHAUST_EXTENSIONS`) that trip at least one generated-data
    signal AND are not on the hand-written keep-list. Non-data extensions and
    keep-listed configs always return ``False``.

    Signals (any one is sufficient):
      * file size  > ``max_bytes``                          (a dump, not a config)
      * directory has > ``dir_count_threshold`` same-ext    (a data lake)
        files — caller supplies the count via ``sibling_same_ext_count``
        so we don't re-stat the directory per file
      * first line > ``max_first_line_bytes``               (minified / giant array)

    The function is filesystem-tolerant: any ``OSError`` while statting/reading
    falls through to "keep" so a transient error never silently drops a file.
    Path-based escapes (always-keep / always-skip a directory) stay the job of
    the per-root ``.okuro/cortex-exclude`` override.
    """
    ext = file_path.suffix.lower()
    if ext not in DATA_EXHAUST_EXTENSIONS:
        return False
    if _is_kept_data_filename(file_path.name):
        return False

    # Signal 2 — directory density (cheapest when caller pre-counted).
    if (
        sibling_same_ext_count is not None
        and sibling_same_ext_count > dir_count_threshold
    ):
        return True

    # Signal 1 — file size.
    try:
        if file_path.stat().st_size > max_bytes:
            return True
    except OSError:
        return False

    # Signal 3 — minified / single giant line.
    try:
        with open(file_path, "rb") as fh:
            first = fh.readline(max_first_line_bytes + 1)
        if len(first) > max_first_line_bytes:
            return True
    except OSError:
        return False

    return False


@dataclass
class ExclusionMatcher:
    """Decides whether a file or directory should be skipped by cortex.

    Built once per root via :func:`build_matcher`. Holds compiled pathspecs
    so the hot path is a few cheap part-checks + one match call.
    """

    root: Path
    dir_deny: frozenset[str] = field(default_factory=lambda: DEFAULT_DIR_DENY)
    deny_spec: pathspec.PathSpec = field(default_factory=lambda: pathspec.PathSpec.from_lines("gitignore",[]))
    # keep_spec = default high-signal keeps; overrides the deny-spec but NOT the
    # directory denylist. override_spec = caller's explicit extra_keep; the
    # strongest allow — wins over the directory denylist too.
    keep_spec: pathspec.PathSpec = field(default_factory=lambda: pathspec.PathSpec.from_lines("gitignore",[]))
    override_spec: pathspec.PathSpec = field(default_factory=lambda: pathspec.PathSpec.from_lines("gitignore",[]))
    # Linked git worktrees of the root's repo that sit inside the root, as
    # root-relative posix paths. A worktree is a second checkout of code the
    # root already indexes — technical copies, like ``.worktrees`` — whatever
    # the directory is called. Same tier as the directory denylist.
    worktree_dirs: frozenset[str] = field(default_factory=frozenset)
    # deny_spec split by the directory a pattern can only match under (see
    # _pattern_scope), and the per-directory specs built from it. Filled on
    # first use; deny_spec must not be swapped after construction.
    _deny_scoped: Optional[tuple[list, dict]] = field(
        default=None, init=False, repr=False, compare=False)
    _deny_by_dir: dict = field(
        default_factory=dict, init=False, repr=False, compare=False)

    def _deny_spec_for(self, parent: str) -> pathspec.PathSpec:
        """The deny-spec patterns that can match a file directly in ``parent``.

        A nested .gitignore's patterns are re-anchored under its directory, so
        they can only match paths below it — yet the single deny_spec ran every
        one of them on every file. Measured 2026-10-22 on a large workspace
        root: 3,424 patterns, 56 of them unscoped, 58,870 is_excluded calls per walk at
        ~0.3 ms = 17.4 s of a 26 s index walk, repeated by every refresh tick.
        This keeps the unscoped patterns plus those scoped to ``parent`` or an
        ancestor of it, in their original order, so the last match — the
        verdict — is the same one the full spec finds.
        """
        spec = self._deny_by_dir.get(parent)
        if spec is not None:
            return spec
        if self._deny_scoped is None:
            unscoped: list = []
            scoped: dict[str, list] = {}
            for i, pat in enumerate(self.deny_spec.patterns):
                scope = _pattern_scope(pat.pattern) if pat.pattern is not None else ""
                (scoped.setdefault(scope, []) if scope else unscoped).append((i, pat))
            self._deny_scoped = (unscoped, scoped)
        unscoped, scoped = self._deny_scoped
        picked = list(unscoped)
        if parent and scoped:
            parts = parent.split("/")
            for depth in range(1, len(parts) + 1):
                picked.extend(scoped.get("/".join(parts[:depth]), ()))
        picked.sort(key=lambda item: item[0])
        spec = pathspec.PathSpec([pat for _i, pat in picked])
        self._deny_by_dir[parent] = spec
        return spec

    def _in_worktree(self, rel_posix: str) -> bool:
        if not self.worktree_dirs:
            return False
        return any(
            rel_posix == w or rel_posix.startswith(w + "/") for w in self.worktree_dirs
        )
    def prune_dirs(self, dirpath: str | Path, dirnames: list[str]) -> list[str]:
        """The subdirectories of ``dirpath`` an os.walk may descend into.

        Every cortex walker uses this one call — ``dirnames[:] =
        matcher.prune_dirs(dirpath, dirnames)`` — so a walk-prune rule cannot
        be applied by one walk and forgotten by another.
        """
        kept = [d for d in dirnames if not self.is_pruned_dir(d)]
        if not self.worktree_dirs:
            return kept
        try:
            base = Path(dirpath).relative_to(self.root)
        except ValueError:
            return kept
        return [d for d in kept if not self._in_worktree((base / d).as_posix())]

    def reaches(self, rel_dir: str | Path) -> bool:
        """Whether a cortex walk from root descends into ``rel_dir``: no part
        of it is pruned. (A .gitignore'd directory IS walked — the keep-list
        can re-include files below it — so only :meth:`is_excluded` decides.)"""
        rel = Path(rel_dir)
        if self._in_worktree(rel.as_posix()):
            return False
        return not any(self.is_pruned_dir(part) for part in rel.parts)

    def admits(self, rel_path: str | Path) -> bool:
        """The walk's verdict on one file: its directory is :meth:`reaches`-able
        AND it is not :meth:`is_excluded`. For callers that get paths from
        somewhere other than a cortex walk (ripgrep, git) and must answer as
        the walk would."""
        rel = Path(rel_path)
        return self.reaches(rel.parent) and not self.is_excluded(rel)

    def is_pruned_dir(self, dir_name: str) -> bool:
        """True if a directory name should be pruned during os.walk.

        A walker calls :meth:`prune_dirs`.
        """
        return _segment_is_pruned(dir_name, self.dir_deny)

    def is_excluded(self, rel_path: str | Path) -> bool:
        """True if ``rel_path`` (relative to root) should be skipped.

        Order:
          1. The explicit override-allowlist matches → keep (wins over ALL).
          2. Any path part matches the directory denylist, or the path lies
             in a linked git worktree of the root's repo → exclude.
          3. The default keep-allowlist matches → keep (overrides deny-spec).
          4. The deny-spec matches → exclude.
          5. Otherwise → keep.

        Two keep tiers: the caller's ``extra_keep`` (override_spec) is the
        strongest allow and re-includes a path even under a denied directory
        (e.g. a per-root ``.worktrees/keep/**``); the default high-signal keep
        list (keep_spec) only overrides the deny-spec, NOT the directory
        denylist — so a ``tsconfig.json`` inside ``.claude/worktrees`` stays
        excluded.

        Accepts strings or Paths. Always normalised to forward-slash posix.
        """
        if isinstance(rel_path, Path):
            rel = rel_path.as_posix()
            parts = rel_path.parts
        else:
            rel = rel_path.replace("\\", "/")
            parts = tuple(PurePosixPath(rel).parts)

        if self.override_spec.match_file(rel):
            return False

        for part in parts[:-1]:
            if _dir_name_denied(part, self.dir_deny):
                return True
        if parts and parts[-1] in self.dir_deny:
            return True
        if self._in_worktree(rel):
            return True
        if self.keep_spec.match_file(rel):
            return False

        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        if self._deny_spec_for(parent).match_file(rel):
            return True

        return False


def _dir_name_denied(name: str, dir_deny: frozenset[str] = DEFAULT_DIR_DENY) -> bool:
    return name in dir_deny


def _segment_is_pruned(segment: str, dir_deny: frozenset[str] = DEFAULT_DIR_DENY) -> bool:
    """One rule for "the walk does not descend here" — ExclusionMatcher.is_pruned_dir
    and the gitignore ingest both call it, so they cannot disagree."""
    return _dir_name_denied(segment, dir_deny) or (
        segment.startswith(".") and segment != ".github"
    )


def _gitignore_lines(root: Path) -> list[str]:
    """Read every ``.gitignore`` found under root — except those living inside
    directories the walk prunes anyway.

    Nested ``.gitignore`` files inside pruned trees (``node_modules``, ``.git``,
    build dirs, …) contribute patterns that can never match a walked path, yet
    each one bloats the single deny-spec and every ``is_excluded`` call pays
    O(patterns). On a large monorepo root this was 785 files → ~20k patterns →
    ~4ms/call. Skipping pruned-tree gitignores cut it ~5x with zero change to
    the eligible-file set (the walk never descends there).

    Patterns are anchored at the file's directory by gitignore convention.
    pathspec handles re-anchoring when we feed prefixed lines.

    The search prunes those directories instead of descending into them and
    dropping the result: ``root.rglob`` walked every node_modules and venv
    first (4 s on a large workspace root, paid by every build_matcher). Candidates come
    in rglob's own order — root, then each walked directory's subdirectories
    — because pattern order decides which match wins.
    """
    candidates = [root / ".gitignore"]
    for dirpath, dirnames, _files in root.walk():
        dirnames[:] = [d for d in dirnames if not _segment_is_pruned(d)]
        candidates.extend(dirpath / d / ".gitignore" for d in dirnames)
    return gitignore_lines_from(root, candidates)


def gitignore_lines_from(root: Path, candidates: Iterable[Path]) -> list[str]:
    """The deny lines of the ``.gitignore`` files ``candidates`` (absolute,
    ancestors before descendants), re-anchored at their directory.

    Split from :func:`_gitignore_lines` so a caller that already knows where
    the ``.gitignore`` files are (okuro.cortex.changes keeps the list between
    passes) compiles the same matcher without walking the tree to find them.
    """
    lines: list[str] = []
    for gi in candidates:
        # os.path.exists, not Path.exists: an unreadable directory (a
        # container's root-owned data dir) raises PermissionError from
        # Path.exists, while rglob skipped it silently.
        if not os.path.exists(gi):
            continue
        rel_dir = gi.parent.relative_to(root)
        prefix = rel_dir.as_posix()
        try:
            for raw in gi.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                # Re-anchor non-rooted patterns under their gitignore's dir.
                if prefix and prefix != ".":
                    if line.startswith("/"):
                        line = f"{prefix}{line}"
                    else:
                        line = f"{prefix}/{line}"
                lines.append(line)
        except OSError:
            continue
    return lines


_GLOB_CHARS = re.compile(r"[*?\[\\]")


def _pattern_scope(pattern: str) -> str:
    """The directory a gitignore pattern can only match below, or "" for any.

    A pattern with a slash before its last segment is anchored at the root,
    so it can only match paths that start with its literal leading
    directories (``a/b/*.log`` → ``a/b``). The scope stops at the first
    segment holding a glob character, ``.``/``..`` or an empty segment, and
    a pattern without such a slash (``*.log``, ``build/``) matches anywhere.
    Erring towards "" only costs speed, never a verdict.
    """
    body = pattern[1:] if pattern.startswith("!") else pattern
    body = body[1:] if body.startswith("/") else body
    body = body.rstrip("/")
    if "/" not in body:
        return ""
    kept: list[str] = []
    for segment in body.rsplit("/", 1)[0].split("/"):
        if segment in ("", ".", "..") or _GLOB_CHARS.search(segment):
            break
        kept.append(segment)
    return "/".join(kept)


def _per_root_override_lines(root: Path) -> list[str]:
    override = root / PER_ROOT_OVERRIDE_RELPATH
    if not override.is_file():
        return []
    try:
        return [
            ln.strip()
            for ln in override.read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
    except OSError:
        return []


def _linked_worktree_dirs(root: Path) -> frozenset[str]:
    """Root-relative paths of the linked git worktrees inside ``root``.

    Asks git (``worktree list``), not the directory name: ``okuro wt add``
    puts branch checkouts in ``<repo>/worktrees/<topic>``, gitignored, so the
    keep-list re-included their README/pyproject/package.json as duplicates
    of the base files. A submodule or a vendored repo is NOT a linked
    worktree and stays indexed. The main worktree (first entry) is the root
    itself. Empty when ``root`` is not in a git repo or git is unavailable.
    """
    import subprocess

    try:
        out = subprocess.run(
            ["git", "-C", str(root), "worktree", "list", "--porcelain"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    if out.returncode != 0:
        return frozenset()
    paths = [
        ln[len("worktree "):] for ln in out.stdout.splitlines()
        if ln.startswith("worktree ")
    ]
    try:
        root_resolved = root.resolve()
    except OSError:
        return frozenset()
    rels: set[str] = set()
    for p in paths[1:]:
        try:
            rel = Path(p).resolve().relative_to(root_resolved)
        except (OSError, ValueError):
            continue
        if rel.parts:
            rels.add(rel.as_posix())
    return frozenset(rels)


def build_matcher(
    root: Path,
    *,
    extra_deny: Iterable[str] = (),
    extra_keep: Iterable[str] = (),
    use_gitignore: bool = True,
) -> ExclusionMatcher:
    """Build an :class:`ExclusionMatcher` for a project root.

    ``use_gitignore`` defaults to True — every ``.gitignore`` under the root
    contributes to the deny set, which keeps cortex's exclusions aligned with
    what git itself ignores. Pass False for tests / synthetic trees. The same
    switch reads the repo's linked worktrees (:func:`_linked_worktree_dirs`).
    """
    return compile_matcher(
        root,
        gitignore_lines=_gitignore_lines(root) if use_gitignore else (),
        worktree_dirs=_linked_worktree_dirs(root) if use_gitignore else frozenset(),
        extra_deny=extra_deny,
        extra_keep=extra_keep,
    )


def compile_matcher(
    root: Path,
    *,
    gitignore_lines: Iterable[str],
    worktree_dirs: frozenset[str],
    extra_deny: Iterable[str] = (),
    extra_keep: Iterable[str] = (),
) -> ExclusionMatcher:
    """Compile a matcher from inputs already gathered — the half of
    :func:`build_matcher` that does no tree walk and no git call. The per-root
    override file is read here (one ``stat`` + read), as build_matcher does."""
    deny_lines: list[str] = list(DEFAULT_FILE_DENY_PATTERNS)
    deny_lines.extend(gitignore_lines)
    deny_lines.extend(_per_root_override_lines(root))
    deny_lines.extend(extra_deny)

    keep_lines: list[str] = list(DEFAULT_KEEP_OVERRIDES)
    override_lines: list[str] = list(extra_keep)

    return ExclusionMatcher(
        root=root,
        deny_spec=pathspec.PathSpec.from_lines("gitignore",deny_lines),
        keep_spec=pathspec.PathSpec.from_lines("gitignore",keep_lines),
        override_spec=pathspec.PathSpec.from_lines("gitignore",override_lines),
        worktree_dirs=worktree_dirs,
    )


def rg_exclusion_args() -> list[str]:
    """ripgrep flags that make rg walk the files a cortex walk reaches.

    Only rules the keep-list cannot override are passed (directory names, and
    the dot-directory prune of ``_segment_is_pruned``), so rg never skips a
    file the matcher would keep for those reasons. rg's own ignore sources are
    aligned with build_matcher's: every ``.gitignore`` whether or not the tree
    is a git checkout (``--no-require-git``), none of the global/``info/exclude``
    files the matcher never reads, and dotfiles (``.gitignore`` is indexable).
    Everything else is decided per hit by the same :class:`ExclusionMatcher`.
    """
    args = ["--no-require-git", "--no-ignore-global", "--no-ignore-exclude",
            "--hidden", "--glob", "!.*/"]
    for name in sorted(DEFAULT_DIR_DENY):
        args += ["--glob", f"!{name}/"]
    return args


def rg_keep_args() -> list[str]:
    """ripgrep flags for the files the keep-list re-includes past .gitignore.

    rg drops gitignored files itself, so a keep-listed README under an ignored
    directory — indexed by cortex — is never searched by the main pass. This
    second pass ignores VCS ignore files and looks only at keep-list names; the
    matcher still decides every hit. Measured 2026-10-06: 606 of 21,981
    indexed files were unreachable by literal search without it.
    """
    names = sorted({PurePosixPath(p).name for p in DEFAULT_KEEP_OVERRIDES})
    args = ["--no-ignore-vcs"]
    for n in names:
        args += ["--glob", n]
    return args
