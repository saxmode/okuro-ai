#!/usr/bin/env bash
# One definition of okuro's Python environment, used by install.sh AND
# scripts/update.sh: which optional extras it carries, how they are installed,
# and the check that the installed set is whole.
#
# WHY ONE DEFINITION (3.3.0 install probe L4, 2026-11-30). install.sh installed
# the base, the embed extra chosen for this hardware, voice and — when asked —
# desktop, each in its own pip run. update.sh re-synced `-e .[voice]` only. pip
# resolves exactly what it is asked for, so a pin in a new release could move a
# package that an UNASKED extra depends on and leave that extra broken. It did:
# 3.3.0 caps huggingface_hub <1.18, the update downgraded it to 1.17.0 and kept
# transformers 5.24.1 (the embed extra's, needs hub >=1.31). pip printed the
# conflict and exited 0, the update went on, and okuro-embed died on
# `ImportError: cannot import name 'ResolvedRevision'` in a crash-loop. Asked
# with the embed extra in the set, pip picks transformers 5.17.0 and
# `pip check` is clean — measured on the same environment.
#
# So: the install records the extras it put in, here, inside the environment
# (the record lives and dies with it — `rm -rf .venv` resets both). An update
# installs that whole set in ONE pip run and then runs `pip check`; a broken set
# is reported, never passed over. An install older than the record gets the set
# derived from what its environment carries.
#
# Subcommands (<python> = the environment's interpreter, <extras> = a,b,c):
#   embed-extra                         the embed-* extra this machine gets
#   voice-extras                        the voice extras this machine gets (voice, + voice-cuda on NVIDIA Linux x86_64)
#   torch-index <extra>                 pip flag for that extra's torch build (empty: PyPI's)
#   extras <python>                     the environment's extras: its record, else what it carries
#   record <python> <extras>            add extras to the record (never removes one)
#   install <python> <repo> <extras>    torch from its index first (embed extra in the set), then -e <repo>[<extras>]
#   drop-shims <python> [--dry-run]     remove the .pth files older okuro releases wrote into it
#   converge <python> <repo>            drop-shims, install the environment's extras in one run, record them, pip check
#
# Exit codes: 0 ok · 1 pip install failed · 2 usage · 3 pip check found a broken set.
# Bash 3.2 compatible (macOS /bin/bash): no arrays of arrays, no ${x,,}, no mapfile.
set -euo pipefail

RECORD_NAME="okuro-extras.txt"

die_usage() { sed -n '/^# Subcommands/,/^# Exit codes/p' "$0" >&2; exit 2; }

# The embed extra for this hardware. All embed-* extras pull the same packages
# (pyproject.toml); the name picks the torch build. Linux and Intel macOS get
# the CPU wheels (~250 MB instead of PyPI's ~2 GB CUDA build); NVIDIA users can
# switch by putting embed-cuda in the record.
embed_extra() {
    if [ "$(uname -s 2>/dev/null)" = "Darwin" ] && [ "$(uname -m 2>/dev/null)" = "arm64" ]; then
        echo "embed-apple"   # MPS is built into PyTorch on macOS arm64
    else
        echo "embed-cpu"
    fi
}

# The voice extras for this hardware. faster-whisper's ctranslate2 loads cuBLAS
# 12 by name for GPU Whisper; on an NVIDIA host without it every dictation and
# transcription fell back or failed (doctor: "cannot load libcublas.so.12",
# 3.3.0 install probe). voice-cuda brings that one library as a wheel
# (nvidia-cublas-cu12, Linux x86_64 / Windows AMD64 — pyproject.toml), and
# okuro loads it by full path (okuro.system.native_deps). Other hosts: voice.
voice_extras() {
    if [ "$(uname -s 2>/dev/null)" = "Linux" ] && [ "$(uname -m 2>/dev/null)" = "x86_64" ] \
        && [ -e "${OKURO_NVIDIA_PROBE:-/proc/driver/nvidia/version}" ]; then
        echo "voice,voice-cuda"
    else
        echo "voice"
    fi
}

# The index each embed extra's torch comes from (the comments beside the
# extras in pyproject.toml).
torch_index() {
    case "$1" in
        embed-cpu)  echo "--index-url https://download.pytorch.org/whl/cpu" ;;
        embed-cuda) echo "--index-url https://download.pytorch.org/whl/cu121" ;;
        embed-rocm) echo "--index-url https://download.pytorch.org/whl/rocm6.0" ;;
        *)          echo "" ;;
    esac
}

valid_extras() { printf '%s' "$1" | grep -Eq '^[a-z0-9-]+(,[a-z0-9-]+)*$'; }

record_path() {   # <python>
    local prefix
    prefix="$("$1" -c 'import sys; print(sys.prefix)')" || return 1
    printf '%s/%s\n' "$prefix" "$RECORD_NAME"
}

read_record() {   # <python> → the recorded extras, or nothing
    local f line
    f="$(record_path "$1")" || return 0
    [ -f "$f" ] || return 0
    line="$(grep -v '^[[:space:]]*#' "$f" | tr -d ' \t\r' | grep -m1 . || true)"
    if valid_extras "$line"; then
        printf '%s\n' "$line"
    else
        echo "[venv] ignoring an unreadable extras record at $f" >&2
    fi
}

# An install that predates the record: the set its environment carries. Read
# from the installed distributions' metadata, NOT by importing them — in the
# broken state this file exists to repair, `import sentence_transformers`
# fails while the distribution is still installed.
derive_extras() {   # <python>
    local landed set
    landed=" $("$1" -c '
import sys
from importlib import metadata
for name in sys.argv[1:]:
    try:
        metadata.distribution(name)
    except metadata.PackageNotFoundError:
        continue
    print(name)
' sentence-transformers PySide6-Essentials | tr '\n' ' ') "
    set=""
    case "$landed" in *" sentence-transformers "*) set="$(embed_extra)," ;; esac
    set="${set}$(voice_extras)"   # every install puts voice in (+ voice-cuda on an NVIDIA host)
    case "$landed" in *" PySide6-Essentials "*) set="${set},desktop" ;; esac
    printf '%s\n' "$set"
}

cmd_extras() {   # <python>
    local rec
    rec="$(read_record "$1")"
    if [ -n "$rec" ]; then printf '%s\n' "$rec"; else derive_extras "$1"; fi
}

cmd_record() {   # <python> <extras> — union with what is recorded
    local py="$1" add="$2" f cur e merged
    valid_extras "$add" || { echo "[venv] refusing to record extras '$add'" >&2; return 2; }
    f="$(record_path "$py")"
    cur="$(read_record "$py")"
    merged="$cur"
    for e in $(printf '%s' "$add" | tr ',' ' '); do
        case ",$merged," in
            *",$e,"*) ;;
            *) merged="${merged:+$merged,}$e" ;;
        esac
    done
    {
        echo "# okuro: the optional extras this environment was installed with."
        echo "# Written by install.sh / scripts/update.sh (scripts/venv-converge.sh); every"
        echo "# update re-installs exactly this set. Edit it to add or drop one."
        printf '%s\n' "$merged"
    } > "$f.tmp"
    mv -f "$f.tmp" "$f"
}

# torch FIRST, from its own index, when an embed extra is in the set. `pip
# install -e .[embed-cpu] --index-url <torch-cpu>` replaces PyPI entirely, so
# pip cannot fetch okuro's own build backend (hatchling) and dies with "Failed
# to build 'file:///…' when installing build dependencies" (CPU-only Linux,
# 2026-09-12). `--extra-index-url` is no answer either: PyPI's Linux torch is
# the ~2 GB CUDA build and can win the resolution. With torch already there,
# the second run takes the rest from PyPI. A torch that is already installed is
# "already satisfied" and costs no download.
cmd_install() {   # <python> <repo> <extras>
    local py="$1" repo="$2" extras="$3" e idx=""
    valid_extras "$extras" || { echo "[venv] refusing to install extras '$extras'" >&2; return 2; }
    for e in $(printf '%s' "$extras" | tr ',' ' '); do
        case "$e" in embed-*) idx="$(torch_index "$e")" ;; esac
    done
    if [ -n "$idx" ]; then
        # shellcheck disable=SC2086
        PYTHONUNBUFFERED=1 "$py" -m pip install ${PIP_FLAGS:-} "torch>=2.1" $idx || return 1
    fi
    # shellcheck disable=SC2086
    PYTHONUNBUFFERED=1 "$py" -m pip install ${PIP_FLAGS:-} -e "${repo}[${extras}]" || return 1
}

# .pth files an older okuro wrote into the environment, by EXACT name — never
# another package's. okuro-system-gi.pth: 3.1.x install.sh wrote it on Linux
# whenever no Qt window was installed, into the venv's own site-packages
# (`next(p for p in site.getsitepackages() if p.startswith(sys.prefix))`),
# naming /usr/lib/python3/dist-packages so the venv saw WebKitGTK's gi. 3.3.0
# retired that window (owner ruling 2026-10-13) and stopped writing the file,
# but nothing removed it: every Debian/Ubuntu install updated in place kept
# reading the system's packages, and `okuro doctor` failed "Python packages"
# (probe L4, 2026-11-30). Removed BEFORE the pip run, so pip installs into the
# venv whatever that system folder used to satisfy (Pillow, 2026-10-27).
STALE_SHIMS="okuro-system-gi.pth"

cmd_drop_shims() {   # <python> [--dry-run]
    local py="$1" dry="${2:-}" sp name
    "$py" -c '
import site, sys
for p in site.getsitepackages():
    if p.startswith(sys.prefix):
        print(p)
' | while IFS= read -r sp; do
        for name in $STALE_SHIMS; do
            [ -f "$sp/$name" ] || continue
            if [ "$dry" = "--dry-run" ]; then
                echo "[venv] would remove $sp/$name (left by an older okuro)"
            else
                rm -f "$sp/$name"
                echo "[venv] removed $sp/$name — left by an older okuro; the environment reads only its own packages again"
            fi
        done
    done
}

cmd_converge() {   # <python> <repo>
    local py="$1" repo="$2" extras out rc=0
    cmd_drop_shims "$py"
    extras="$(cmd_extras "$py")"
    echo "[venv] installing okuro with the extras this environment carries: [${extras}]"
    PIP_FLAGS="--quiet" cmd_install "$py" "$repo" "$extras" || {
        echo "[venv] pip install -e .[${extras}] FAILED" >&2
        return 1
    }
    cmd_record "$py" "$extras"
    out="$("$py" -m pip check 2>&1)" || rc=$?
    if [ "$rc" = "0" ]; then
        echo "[venv] pip check: ${out:-ok}"
        return 0
    fi
    echo "[venv] BROKEN DEPENDENCY SET — pip check says:" >&2
    printf '%s\n' "$out" | sed 's/^/[venv]   /' >&2
    return 3
}

cmd="${1:-}"; [ $# -gt 0 ] && shift
case "$cmd" in
    embed-extra) [ $# -eq 0 ] || die_usage; embed_extra ;;
    voice-extras) [ $# -eq 0 ] || die_usage; voice_extras ;;
    torch-index) [ $# -eq 1 ] || die_usage; torch_index "$1" ;;
    extras)      [ $# -eq 1 ] || die_usage; cmd_extras "$1" ;;
    record)      [ $# -eq 2 ] || die_usage; cmd_record "$1" "$2" ;;
    install)     [ $# -eq 3 ] || die_usage; cmd_install "$1" "$2" "$3" ;;
    drop-shims)  [ $# -ge 1 ] && [ $# -le 2 ] || die_usage; cmd_drop_shims "$@" ;;
    converge)    [ $# -eq 2 ] || die_usage; cmd_converge "$1" "$2" ;;
    *)           die_usage ;;
esac
