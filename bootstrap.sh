#!/usr/bin/env bash
# okuro bootstrap — zero-to-running install AND update, with no pre-existing
# git checkout. The Linux/macOS entry point, delivered over HTTPS:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/saxmode/okuro-ai/main/bootstrap.sh)"
#
# (`bash -c "$(curl …)"` rather than `curl | bash`: the script keeps a real
# stdin, so sudo and Homebrew can prompt you.)
#
# It ensures the whole toolchain (macOS: Xcode CLT → Homebrew → python@3.12 →
# node; Linux: git/python/node via the system package manager), then clones
# okuro (first run) or updates it (subsequent runs) and hands off to
# install.sh / update.sh. Because it is fetched fresh every time, it is also
# the one place migration logic can reach a checkout that predates it.
#
# Idempotent + resumable: every step is skipped if already satisfied, so a
# re-run after a network drop or a half-finished Homebrew install continues
# where it left off.
#
# Usage:
#   ./bootstrap.sh            # install or update
#   ./bootstrap.sh --check    # report toolchain state, change NOTHING
#   ./bootstrap.sh --accept-terms  # accept okuro's terms of use unasked
#   ./bootstrap.sh --help
#
# Env overrides:
#   OKURO_REPO_URL      git URL (default: public okuro-ai)
#   OKURO_INSTALL_DIR   clone target (default: ~/okuro-ai)

set -uo pipefail   # NOT -e: errors are handled explicitly so re-runs resume

REPO_URL="${OKURO_REPO_URL:-https://github.com/saxmode/okuro-ai.git}"
INSTALL_DIR="${OKURO_INSTALL_DIR:-$HOME/okuro-ai}"
PY_FORMULA="python@3.12"
LOG="$HOME/.okuro-bootstrap.log"
CHECK=0

for a in "${@:-}"; do
    case "$a" in
        --check) CHECK=1 ;;
        # Reaches install.sh / update.sh through the environment: both are
        # exec'd with fixed arguments below.
        --accept-terms) export OKURO_ACCEPT_TERMS=1 ;;
        -h|--help) if [ -f "$0" ]; then sed -n '2,29p' "$0"; else echo "okuro bootstrap — install or update okuro; --check reports the toolchain and changes nothing"; fi; exit 0 ;;
        "") ;;
        *) echo "unknown arg: $a" >&2; exit 1 ;;
    esac
done

log()  { printf '%s\n' "$*" | tee -a "$LOG"; }
step() { log ""; log "── $* ──"; }
die()  { log "ERROR: $*"; log "See $LOG — re-run this installer to resume."; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

ensure_brew_env() {
    [ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)" 2>/dev/null || true
    [ -x /usr/local/bin/brew ]   && eval "$(/usr/local/bin/brew shellenv)"   2>/dev/null || true
}

# First line of `brew --version` WITHOUT `| head -1`: see the pipefail note
# further down — head exits after one line and SIGPIPEs brew.
brew_version_line() {
    local out
    out="$(brew --version 2>/dev/null)" || return 1
    printf '%s' "${out%%$'\n'*}"
}

# ── check mode — report only, no mutations ──────────────────────────────────
if [ "$CHECK" = "1" ]; then
    ensure_brew_env
    echo "okuro bootstrap — toolchain check ($(uname))"
    printf '  %-22s %s\n' "git"       "$(have git && git --version 2>/dev/null || echo MISSING)"
    printf '  %-22s %s\n' "python3"   "$(have python3 && python3 --version 2>/dev/null || echo MISSING)"
    printf '  %-22s %s\n' "node"      "$(have node && node --version 2>/dev/null || echo MISSING)"
    if [ "$(uname)" = "Darwin" ]; then
        printf '  %-22s %s\n' "xcode CLT" "$(xcode-select -p 2>/dev/null || echo MISSING)"
        printf '  %-22s %s\n' "homebrew"  "$(have brew && brew_version_line || echo MISSING)"
    fi
    printf '  %-22s %s\n' "okuro checkout" "$([ -d "$INSTALL_DIR/.git" ] && echo "$INSTALL_DIR (update)" || echo "absent (fresh install)")"
    exit 0
fi

: > "$LOG" 2>/dev/null || true
step "okuro bootstrap starting ($(uname)) — log: $LOG"

# ── toolchain ───────────────────────────────────────────────────────────────
#
# CLASS: this script PROVISIONED the toolchain by presence (`have node`) while
# install.sh GATES it by version (node >= 18, python >= 3.11). Any box whose
# package manager ships an older runtime therefore got a toolchain the very
# next step refused. Measured 2026-09-20 in a fresh Ubuntu 22.04 container
# running the real one-liner: apt installed nodejs 12.22.9 and python3 3.10.6,
# install.sh stopped at "[1/11] Python 3.11+ not found", and the remedy it
# printed — `sudo apt install python3.12 python3.12-venv` — names a package
# that does not exist on 22.04 at all. Dead end with no route out.
#
# The floors below are the same numbers install.sh enforces, and the probes
# are the same probes. Nothing here may check mere presence again.
NODE_MIN_MAJOR=20
PY_MIN_MINOR=11

node_ok() {
    local v
    v="$(node --version 2>/dev/null)" || return 1
    v="${v#v}"; v="${v%%.*}"
    [ -n "$v" ] && [ "$v" -ge "$NODE_MIN_MAJOR" ] 2>/dev/null
}

# Mirrors install.sh's pick_python: a VERSIONED interpreter counts even when
# the unversioned python3 is too old — which is the normal shape on exactly
# the distros this function exists for.
python_ok() {
    local c
    for c in python3.12 python3.11 python3.13 python3.14 python3; do
        command -v "$c" >/dev/null 2>&1 || continue
        "$c" -c "import sys; sys.exit(0 if sys.version_info >= (3, $PY_MIN_MINOR) else 1)" 2>/dev/null && return 0
    done
    return 1
}

ensure_macos_toolchain() {
    if ! xcode-select -p >/dev/null 2>&1; then
        step "Installing Apple Command Line Tools — click Install in the Apple dialog"
        xcode-select --install 2>/dev/null || true
        log "Waiting for Command Line Tools to finish installing…"
        # Bounded: an unbounded `until` hangs forever after one printed line
        # if the dialog is dismissed or the download fails. Nudge every
        # minute, give up after 30 — the install itself is ~5-15 min.
        waited=0
        until xcode-select -p >/dev/null 2>&1; do
            sleep 5
            waited=$((waited + 5))
            if [ $((waited % 60)) -eq 0 ]; then
                log "  still waiting ($((waited / 60)) min) — if you closed the dialog, run: xcode-select --install"
            fi
            if [ "$waited" -ge 1800 ]; then
                die "Command Line Tools did not appear within 30 min — run 'xcode-select --install', finish the dialog, then re-run this installer"
            fi
        done
    fi
    ensure_brew_env
    if ! have brew; then
        step "Installing Homebrew (you may be prompted for your Mac password)"
        NONINTERACTIVE=1 /bin/bash -c \
            "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" \
            || die "Homebrew install failed"
        ensure_brew_env
    fi
    have brew || die "brew not on PATH after install — open a new terminal and re-run"
    if ! brew list "$PY_FORMULA" >/dev/null 2>&1; then
        step "Installing $PY_FORMULA"
        brew install "$PY_FORMULA" || die "python install failed"
    fi
    if ! node_ok; then
        if have node; then
            step "node $(node --version 2>/dev/null) is below okuro's floor (>= $NODE_MIN_MAJOR) — installing a current one"
        else
            step "Installing node"
        fi
        brew install node 2>/dev/null || brew upgrade node || die "node install failed"
        ensure_brew_env
        node_ok || die "node is still below $NODE_MIN_MAJOR after brew install — an older node earlier on your PATH (nvm, volta, /usr/local/bin) is shadowing Homebrew's. Remove it from PATH, open a new terminal, re-run this installer."
    fi
}

# True only when THIS release actually offers the package. The old code named
# a fixed package list, which is how a 22.04 user was sent after a python3.12
# that the release does not carry.
# PIPEFAIL + AN EARLY-EXIT CONSUMER SILENTLY INVERTS A MATCH.
# Every script here runs with `set -o pipefail`. `grep -q` exits the instant it
# matches, the producer still writing gets SIGPIPE, and pipefail reports the
# pipeline as 141 — a FAILURE — even though the match succeeded. Measured
# 2026-09-20 on Ubuntu 22.04: `apt-cache policy python3.11 | grep -q 'Candidate:
# [0-9]'` returns 141 with pipefail and 0 without it, five runs out of five.
# That is how a 22.04 box was handed python3.10 when python3.11 was right there
# in the archive. So: capture and test, or let grep read to EOF (`grep … >/dev/
# null`). Never `grep -q` or `head -n` on the tail of a pipe in these scripts.
apt_has() {
    local out
    out="$(apt-cache policy "$1" 2>/dev/null)" || return 1
    case "$out" in *"Candidate: "[0-9]*) return 0 ;; *) return 1 ;; esac
}
dnf_has()  { dnf -q list --available "$1" >/dev/null 2>&1 || dnf -q list --installed "$1" >/dev/null 2>&1; }

NVM_VERSION="v0.40.7"

# Install Node LTS into ~/.nvm and put it on PATH for the rest of this run.
# install.sh is exec'd from here, so it inherits the PATH; nvm's own installer
# appends the shell hook to the user's rc file, so later terminals get it too.
ensure_node_via_nvm() {
    local nvm_dir="${NVM_DIR:-$HOME/.nvm}" rc=0
    have curl || { log "  cannot reach nvm without curl"; return 1; }
    if [ ! -s "$nvm_dir/nvm.sh" ]; then
        step "Installing Node LTS via nvm into $nvm_dir (no root, nothing outside your home)"
        curl -fsSL "https://raw.githubusercontent.com/nvm-sh/nvm/${NVM_VERSION}/install.sh" | bash >>"$LOG" 2>&1 \
            || { log "  nvm install failed — see $LOG"; return 1; }
    fi
    [ -s "$nvm_dir/nvm.sh" ] || return 1
    # nvm.sh is not written for `set -u`; unsetting it across the source and the
    # two nvm calls is required, not cosmetic.
    set +u
    # shellcheck disable=SC1091
    . "$nvm_dir/nvm.sh" >/dev/null 2>&1 || rc=1
    [ "$rc" = "0" ] && { nvm install --lts >>"$LOG" 2>&1 || rc=1; }
    [ "$rc" = "0" ] && { nvm use --lts    >>"$LOG" 2>&1 || rc=1; }
    set -u
    [ "$rc" = "0" ] || { log "  nvm could not provide Node LTS — see $LOG"; return 1; }
    node_ok || return 1
    log "  node $(node --version) via nvm"
    return 0
}

ensure_linux_toolchain() {
    local want="" pkgs="" p
    have git  || want="$want git"
    python_ok || want="$want python"
    node_ok   || want="$want node"
    [ -n "$want" ] || return 0
    step "Installing:$want — via the system package manager"

    if have apt-get; then
        sudo apt-get update || die "apt-get update failed — check your network"
        case "$want" in *git*) pkgs="$pkgs git" ;; esac
        case "$want" in *python*)
            # Newest versioned interpreter this release carries that meets the
            # floor. Falls back to unversioned python3 only when none exists.
            for p in python3.13 python3.12 python3.11; do
                if apt_has "$p" && apt_has "${p}-venv"; then pkgs="$pkgs $p ${p}-venv"; break; fi
            done
            case "$pkgs" in *python3.*) ;; *) pkgs="$pkgs python3 python3-venv" ;; esac
            ;;
        esac
        case "$want" in *node*) pkgs="$pkgs nodejs npm" ;; esac
        # shellcheck disable=SC2086
        sudo apt-get install -y $pkgs || die "apt install failed ($pkgs)"
    elif have dnf; then
        case "$want" in *git*) pkgs="$pkgs git" ;; esac
        case "$want" in *python*)
            for p in python3.13 python3.12 python3.11; do
                if dnf_has "$p"; then pkgs="$pkgs $p"; break; fi
            done
            case "$pkgs" in *python3.*) ;; *) pkgs="$pkgs python3" ;; esac
            ;;
        esac
        case "$want" in *node*) pkgs="$pkgs nodejs npm" ;; esac
        # shellcheck disable=SC2086
        sudo dnf install -y $pkgs || die "dnf install failed ($pkgs)"
    elif have pacman; then
        case "$want" in *git*)    pkgs="$pkgs git" ;; esac
        case "$want" in *python*) pkgs="$pkgs python" ;; esac
        case "$want" in *node*)   pkgs="$pkgs nodejs npm" ;; esac
        # shellcheck disable=SC2086
        sudo pacman -S --noconfirm $pkgs || die "pacman install failed ($pkgs)"
    else
        die "no supported package manager — install git, python3 >= 3.$PY_MIN_MINOR and node >= $NODE_MIN_MAJOR manually, then re-run"
    fi

    # Installing is not the same as satisfying the floor. Re-probe, and if
    # something is still short, say so HERE — with a route that exists on this
    # box — instead of letting install.sh stop at [1/11] or [2/11] with a
    # package name borrowed from another release.
    have git || die "git is still missing after the package manager ran"

    # NODE, LAST RUNG — root-free, and the only rung that reaches an LTS whose
    # archive predates okuro's floor. Ubuntu 24.04 ships node 18.19.1 and
    # Debian 12 ships 18.20.4; both are below 20, and neither release has a
    # newer nodejs to offer. Measured 2026-09-20: node 18 cannot build the SPA
    # at all (vite dies loading PostCSS's native binding after 3 modules),
    # node 20 builds all four targets. So without this rung the two most common
    # Linux targets are a dead end, not a slow path.
    #
    # nvm rather than NodeSource deliberately: it writes only inside $HOME, adds
    # no APT source, needs no sudo, and is already the route install.sh's own
    # hint text names. Pinned to a tag — never a moving ref.
    node_ok || ensure_node_via_nvm || true
    local short=""
    python_ok || short="${short}
  - python >= 3.${PY_MIN_MINOR} (this box has: $(python3 --version 2>&1 || echo none))
    Ubuntu 20.04/22.04 and Debian 11 do not ship one. Root-free route:
      curl -LsSf https://astral.sh/uv/install.sh | sh && uv python install 3.12
    or add the deadsnakes PPA (Ubuntu):
      sudo add-apt-repository -y ppa:deadsnakes/ppa && sudo apt-get install -y python3.12 python3.12-venv"
    node_ok || short="${short}
  - node >= ${NODE_MIN_MAJOR} (this box has: $(node --version 2>&1 || echo none))
    Your package manager has nothing newer and the automatic nvm route did
    not complete. Run it by hand, open a NEW terminal, then re-run:
      curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/${NVM_VERSION}/install.sh | bash
      . \"\$HOME/.nvm/nvm.sh\" && nvm install --lts"
    [ -z "$short" ] && return 0
    die "your distribution's packages are older than okuro needs:${short}

  Install the missing piece, open a NEW terminal, then re-run this installer."
}

case "$(uname)" in
    Darwin) ensure_macos_toolchain ;;
    Linux)  ensure_linux_toolchain ;;
    *) die "unsupported OS: $(uname)" ;;
esac

have git || die "git still missing after toolchain setup"


# ── full snapshot of the okuro home before anything moves ───────────────────
# The re-clone never touches ~/.okuro, but the migration that follows does —
# and on a checkout old enough to need a re-clone, the installed okuro's own
# `backup create` is the OLD one, covering whatever it covered back then
# (measured 2026-09-09: database and keyring, not config, tokens, corpora or
# deliveries). This script is the only fresh code on such a machine, so it
# takes the complete copy itself: every entry of the okuro home except
# regenerable caches and the backups, as a sibling directory. A failed or
# unaffordable snapshot ABORTS with nothing changed.
snapshot_okuro_home() {   # <dest>
    local src="${OKURO_HOME:-$HOME/.okuro}" dest="$1"
    [ -d "$src" ] || { log "  no $src yet — nothing to snapshot"; return 0; }
    local ex="backups .deploy-backups hf models comfyui cortex prism-cache cache webview voice-previews repos proof logs"
    local need kb e
    need="$(du -sk "$src" 2>/dev/null | cut -f1)"
    for e in $ex; do
        [ -e "$src/$e" ] && { kb="$(du -sk "$src/$e" 2>/dev/null | cut -f1)"; need=$((need - ${kb:-0})); }
    done
    local free; free="$(df -Pk "$(dirname "$dest")" | awk 'NR==2{print $4}')"
    [ "${free:-0}" -gt $((need + need / 10)) ] \
        || die "not enough disk for a full snapshot of $src (need ~$((need / 1024)) MB, $((${free:-0} / 1024)) MB free) — nothing was changed"
    mkdir -p "$dest" || die "cannot create $dest"
    local args=(); for e in $ex; do args+=("--exclude=./$e"); done
    if ! ( cd "$src" && tar -cf - "${args[@]}" . ) | ( cd "$dest" && tar -xpf - ); then
        die "snapshot to $dest failed — nothing was changed"
    fi
    log "  full copy of $src kept at $dest (everything but caches; delete it once the new install checks out)"
}

# Where the pre-reclone home copy goes: okuro's configured backup directory
# (`okuro backup dir`) when one is set, else beside the okuro home as
# always — no okuro installed yet, one too old to know the command, or the
# default dir (which sits INSIDE the home being copied).
reclone_snapshot_dest() {   # <okuro-bin or ""> <ts>
    local home="${OKURO_HOME:-$HOME/.okuro}" root=""
    if [ -n "$1" ] && [ -x "$1" ]; then root="$("$1" backup dir 2>/dev/null)" || root=""; fi
    if [ -n "$root" ] && [ -d "$root" ] && [ "$root" != "$home/backups" ]; then
        echo "$root/okuro-home-pre-reclone-$2"
    else
        echo "$home.pre-reclone-$2"
    fi
}

# ── clone or update, then hand off ──────────────────────────────────────────
# CLASS (identical to scripts/update.sh and bootstrap.ps1): a ff-only
# distribution channel whose upstream lineage can be legitimately REPLACED.
# okuro ships by clone + ff-only pull, so when the public repo's history is
# regenerated — a release lineage with its own root commit — no clone made
# under the old history can ever fast-forward again. The signal is the ABSENCE
# OF A MERGE BASE between HEAD and the fetched upstream (exit 1 from
# merge-base; 0 = shared history, 128 = bad ref, not ours to interpret). A
# plain divergence keeps failing exactly as before.
#
# This script is the one copy of that logic a stale checkout can receive: the
# checkout's own update.sh predates the swap by definition. Migration is safe
# because ~/.okuro holds ALL user state; the checkout is code plus build
# output install.sh regenerates.
if [ -d "$INSTALL_DIR/.git" ]; then
    step "Updating okuro at $INSTALL_DIR"
    cd "$INSTALL_DIR" || die "cannot enter $INSTALL_DIR"
    # pull is split into fetch + merge so the lineage check can sit between.
    git fetch origin || die "git fetch failed — check your network"
    branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo main)"
    [ -n "$branch" ] && [ "$branch" != "HEAD" ] || branch=main
    upstream="origin/$branch"
    swapped=0
    if git rev-parse --verify --quiet "${upstream}^{commit}" >/dev/null 2>&1; then
        rc=0
        git merge-base HEAD "$upstream" >/dev/null 2>&1 || rc=$?
        [ "$rc" = "1" ] && swapped=1
    fi

    if [ "$swapped" = "0" ]; then
        git merge --ff-only "$upstream" || die "git merge --ff-only failed — local changes? run: cd $INSTALL_DIR && git status"
        exec bash scripts/update.sh
    fi

    step "Upstream lineage replaced — migrating $INSTALL_DIR by re-clone"
    log "  $upstream shares no history with your checkout, so a fast-forward is"
    log "  impossible and always will be. Your data lives in ~/.okuro, not here —"
    log "  this directory is code plus build output install.sh rebuilds."

    ts="$(date +%Y%m%d-%H%M%S)"
    snap_bin=""
    for cand in "$INSTALL_DIR/.venv/bin/okuro" "$INSTALL_DIR/venv/bin/okuro"; do
        [ -x "$cand" ] && { snap_bin="$cand"; break; }
    done
    snapshot_okuro_home "$(reclone_snapshot_dest "$snap_bin" "$ts")"

    # Then the installed okuro's own backup too — its database copy is
    # WAL-consistent, which a file copy of a live database is not. A failed
    # backup ABORTS with the checkout untouched. No okuro binary means
    # nothing installed to back up.
    okuro_bin=""
    for cand in "$INSTALL_DIR/.venv/bin/okuro" "$INSTALL_DIR/venv/bin/okuro"; do
        [ -x "$cand" ] && { okuro_bin="$cand"; break; }
    done
    if [ -n "$okuro_bin" ]; then
        log "  backing up current state (DB + keyring) before re-clone…"
        "$okuro_bin" backup create --label pre-reclone \
            || die "backup FAILED — aborting re-clone. Your checkout and data are untouched."
        # Stop the running services BEFORE the checkout moves. Their unit
        # files name binaries inside it; renaming it under a running
        # service makes systemd restart it into 203/EXEC until the
        # start-rate limit trips, and every later `start` is refused.
        # Measured 2026-09-12 on Linux. The installer's converge step
        # starts them again on the new code.
        log "  stopping okuro services before the swap"
        for svc in okuro-orchestrator okuro-daemon okuro-embed; do
            "$okuro_bin" service stop "$svc" >/dev/null 2>&1 || true
        done
    else
        log "  no okuro binary under $INSTALL_DIR — nothing installed to back up, continuing"
    fi

    staging="${INSTALL_DIR}.reclone-${ts}"
    retired="${INSTALL_DIR}.old-${ts}"
    [ -e "$staging" ] && die "staging path already exists: $staging — remove it and re-run"

    log "  cloning the new lineage from $REPO_URL ($branch)…"
    git clone --branch "$branch" "$REPO_URL" "$staging" \
        || die "git clone failed — nothing was changed; your checkout is intact"

    # Two renames inside one parent directory: the worst an interrupted swap
    # can leave behind is a recoverable sibling. Leave the tree first — our
    # cwd is about to be renamed away.
    cd "$(dirname "$INSTALL_DIR")" || die "cannot enter $(dirname "$INSTALL_DIR")"
    mv "$INSTALL_DIR" "$retired" || die "could not move the old checkout aside — nothing changed"
    if ! mv "$staging" "$INSTALL_DIR"; then
        mv "$retired" "$INSTALL_DIR" || log "RESTORE FAILED — your old checkout is at $retired"
        die "could not move the new clone into place — old checkout restored"
    fi
    cd "$INSTALL_DIR" || die "cannot enter $INSTALL_DIR"

    log "  old checkout kept at: $retired"
    log "  .venv and the built UI are regenerated by the installer; anything else"
    log "  you kept in that directory is still there. Delete it yourself once the"
    log "  new install checks out."
    # --reinstall: the fresh clone has no .venv, and with data present in
    # ~/.okuro install.sh converges (migrate → services → doctor) instead of
    # relaunching the wizard.
    exec bash ./install.sh --reinstall
else
    step "Installing okuro into $INSTALL_DIR"
    git clone "$REPO_URL" "$INSTALL_DIR" || die "git clone failed — check your network"
    cd "$INSTALL_DIR" || die "cannot enter $INSTALL_DIR"
    exec bash ./install.sh
fi
