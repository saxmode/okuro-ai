#!/usr/bin/env bash
# Build the okuro web SPA into src/okuro/web/dist.
#
# SINGLE SOURCE OF TRUTH for the frontend build — called by BOTH install.sh
# (fresh install) and scripts/update.sh (incremental update). Before this
# existed the build lived only in update.sh, so a fresh `git clone &&
# ./install.sh` produced no dist and the window rendered blank (installability
# audit 2026-06-04, P0). Keep it that way: any path that needs a built SPA
# calls THIS script.
#
# Usage: build-frontend.sh [frontend_dir]
#   frontend_dir defaults to <repo>/src/okuro/web/frontend
#   OKURO_DIST_OUT=<dir>  build the SPA there instead of the live web/dist.
#     The auto-deploy hook stages this way and swaps the result live only when
#     the matching backend starts (scripts/swap-dist.py). Unset, nothing changes.
set -euo pipefail

# This script is a non-interactive build step — nothing below may ever ask a
# question. Two independent guards, because a single prompt here is unusually
# expensive to diagnose (see below).
#
# 1. corepack's pnpm shim defaults COREPACK_ENABLE_DOWNLOAD_PROMPT to 1. On a
#    cold cache — i.e. ANY fresh machine — resolving package.json's pinned
#    `packageManager: pnpm@x` needs a download, so corepack writes
#    `? Do you want to continue? [Y/n]` to stderr and blocks on stdin.
# 2. `exec < /dev/null` closes stdin outright, so corepack's `stdin.isTTY`
#    check is false and any FUTURE tool that tries to prompt gets EOF and
#    fails fast instead of hanging.
#
# Why this hung silently rather than showing the prompt: install.sh pipes us
# through `sed 's/^/    /'`, and sed's own stdout is a pipe to the transcript
# tee — not a tty — so sed block-buffers at 4KB. The prompt is ~120 bytes with
# no trailing newline, so it never left sed's buffer. The installer just went
# mute and waited forever at [5/11]. Reproduced on two fresh Macs, 2026-07-15.
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
exec < /dev/null

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
FE="${1:-$REPO_ROOT/src/okuro/web/frontend}"

if [ ! -f "$FE/package.json" ]; then
    echo "build-frontend: no package.json at $FE" >&2
    exit 1
fi

# pnpm acquisition cascade, layered to cover every common Node setup — and
# NEVER needing root. Measured 2026-09-12 on a Linux host with the distro's
# Node (/usr/bin/node) as a plain user: `corepack enable` cannot write to
# /usr/bin and fails silently, `npm install -g pnpm` dies with EACCES on
# /usr/lib/node_modules, and the installer stopped at "Build the UI". That is
# exactly a server. So:
#   1. Volta toolchain           2. pnpm already on PATH
#   3. corepack enable (works when node's bin dir is writable)
#   4. corepack RUN — `corepack pnpm …` downloads the pinned pnpm into the
#      user's cache and needs no write access anywhere else
#   5. npm install -g pnpm        6. npm install -g --prefix ~/.local pnpm
# Sets PNPM_RUN to the command prefix that runs pnpm here, and is called
# WITHOUT command substitution.
#
# CLASS: a resolver that must MUTATE THE ENVIRONMENT cannot be invoked in a
# subshell. This function used to echo a mode label into `MODE="$(ensure_pnpm)"`
# — but rung 6 has to put ~/.local/bin on PATH, and a PATH export inside $( )
# dies with the subshell that made it. Measured 2026-09-20 on a fresh Ubuntu
# 24.04 (whose nodejs package ships NO corepack, so rungs 3-4 are unavailable
# there): rung 6 installed pnpm successfully, echoed "direct", and the caller
# then ran a bare `pnpm` that was never on ITS PATH — "pnpm: command not found"
# at the case arm, one line after a successful install.
#
# Returning a command prefix instead of a label also collapses the four-way
# case that followed: every rung differs only in how pnpm is spelled.
# All installer chatter goes to stderr.
PNPM_RUN=""
ensure_pnpm() {
    if command -v volta >/dev/null 2>&1; then
        if ! volta list pnpm 2>/dev/null | grep '^[[:space:]]*pnpm@' >/dev/null; then
            echo "[build-frontend] volta detected — installing pnpm into toolchain" >&2
            volta install pnpm >&2 || return 1
        fi
        PNPM_RUN="volta run pnpm"; return 0
    fi
    if command -v pnpm >/dev/null 2>&1; then PNPM_RUN="pnpm"; return 0; fi
    if command -v corepack >/dev/null 2>&1; then
        echo "[build-frontend] enabling pnpm via corepack" >&2
        corepack enable pnpm >/dev/null 2>&1 || true
        if command -v pnpm >/dev/null 2>&1; then PNPM_RUN="pnpm"; return 0; fi
        echo "[build-frontend] corepack cannot write a shim here — running pnpm through corepack instead" >&2
        if ( cd "$FE" && corepack pnpm --version >/dev/null 2>&1 ); then PNPM_RUN="corepack pnpm"; return 0; fi
    fi
    if command -v npm >/dev/null 2>&1; then
        echo "[build-frontend] installing pnpm via npm" >&2
        if npm install -g pnpm >&2 2>/dev/null; then PNPM_RUN="pnpm"; return 0; fi
        echo "[build-frontend] global npm prefix is not writable — installing pnpm under ~/.local" >&2
        if npm install -g --prefix "$HOME/.local" pnpm >&2; then
            export PATH="$HOME/.local/bin:$PATH"
            if command -v pnpm >/dev/null 2>&1; then PNPM_RUN="pnpm"; return 0; fi
        fi
        return 1
    fi
    echo "[build-frontend] no Node tooling on PATH — install Node first." >&2
    return 1
}

# `build` = the SPA (→ web/dist); `build:export` = the Prism single-file HTML
# export template (→ web/export-dist), read by /api/prism/{id}/export;
# `build:export-deck` = the deck2 single-file template (→ web/export-dist/deck),
# read by /api/prism/deck2/{id}/export. All three must exist post-install or the
# matching export endpoint 503s. ORDER MATTERS: build:export empties export-dist
# (emptyOutDir), so build:export-deck MUST run AFTER it — otherwise the deck/
# subdir is wiped and deck2 export 503s.
# Absolute, because vite resolves a relative outDir against the frontend dir and
# the pin below resolves it against ours.
if [ -n "${OKURO_DIST_OUT:-}" ]; then
    mkdir -p "$OKURO_DIST_OUT"
    OKURO_DIST_OUT="$(cd "$OKURO_DIST_OUT" && pwd)"
    export OKURO_DIST_OUT
fi
ensure_pnpm || { echo "build-frontend: no usable pnpm — see the rungs above" >&2; exit 1; }
echo "[build-frontend] pnpm via: $PNPM_RUN" >&2
# $PNPM_RUN is deliberately unquoted: it may be two words ("corepack pnpm").
# shellcheck disable=SC2086
( cd "$FE" && $PNPM_RUN install --frozen-lockfile && $PNPM_RUN build && $PNPM_RUN build:export && $PNPM_RUN build:export-deck )

# ── pin the dist to the commit that built it ──────────────────────────
# scripts/update.sh reads this file to decide whether dist is stale
# (update.sh: "dist commit-pin mismatch"). It USED to be written by
# update.sh's own wrapper, which meant install.sh — the OTHER caller of this
# script — built a dist with no pin, and the next update rebuilt it for
# nothing. CLASS: a post-condition of the build implemented at one call site
# instead of in the build. This file already declares itself the single source
# of truth for producing a dist; the fact describing that dist belongs here
# too, so every caller gets it.
#
# AFTER the build, never before: vite runs with emptyOutDir (vite.config.ts:36)
# and would wipe a pin written first.
#
# `../dist` mirrors vite.config.ts:35 exactly — derived from $FE rather than
# from REPO_ROOT so a caller passing a non-default frontend dir still pins the
# dist that build actually produced.
DIST="${OKURO_DIST_OUT:-$(cd "$FE/.." && pwd)/dist}"
HEAD_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
if [ -n "$HEAD_SHA" ] && [ -d "$DIST" ]; then
    printf '%s\n' "$HEAD_SHA" > "$DIST/.commit-sha"
else
    # No git (tarball install) or no dist dir — a missing pin is handled:
    # update.sh treats it as "rebuild needed", which is correct and safe.
    echo "[build-frontend] no commit pin written (git=${HEAD_SHA:-none} dist=$DIST)" >&2
fi
