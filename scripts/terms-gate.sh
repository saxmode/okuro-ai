#!/usr/bin/env bash
# Show okuro's terms of use and require an explicit "I accept".
#
# The ONE shell-side gate, shared by install.sh and scripts/update.sh. Both
# run it before they change anything, which is why it is bash and not
# `okuro terms accept`: on a fresh install there is no okuro yet, and on an
# update the installed okuro may predate the terms. The answer is RECORDED
# later by the installed CLI (`okuro terms accept --yes --version V`), which
# owns the record's format and location.
#
# The version is read from the terms file's own `Version:` header — the same
# line okuro.legal.terms.parse reads — so the text is its own version.
#
# Usage:
#   terms-gate.sh version <terms-file>
#       print the terms version; exit 1 if the file has none
#   terms-gate.sh ask <terms-file> <preaccepted: 0|1>
#       exit 0 accepted · 1 declined · 3 no terminal to ask on and not
#       pre-accepted · 4 unreadable terms file
#
# Prompts on stdin. The caller hands it the real terminal; install.sh runs it
# before its phases close stdin.

set -u

field() {   # <name> <file>
    sed -n "1,10s/^$1:[[:space:]]*//p" "$2" 2>/dev/null | head -n 1 | tr -d '\r'
}

cmd="${1:-}"
file="${2:-}"

case "$cmd" in
    version)
        v="$(field Version "$file")"
        [ -n "$v" ] || exit 1
        printf '%s\n' "$v"
        exit 0
        ;;
    ask) ;;
    *)
        echo "usage: terms-gate.sh version <file> | ask <file> <preaccepted 0|1>" >&2
        exit 2
        ;;
esac

pre="${3:-0}"
version="$(field Version "$file")"
effective="$(field Effective "$file")"
if [ -z "$version" ]; then
    echo "[terms] cannot read the terms of use at $file" >&2
    exit 4
fi

if [ "$pre" = "1" ]; then
    printf '[terms] terms of use version %s (effective %s) accepted with --accept-terms / OKURO_ACCEPT_TERMS=1\n' \
        "$version" "$effective"
    exit 0
fi

if [ ! -t 0 ]; then
    {
        printf '[terms] okuro'"'"'s terms of use (version %s) must be accepted first.\n' "$version"
        printf '[terms] There is no terminal to ask on. Read them here:\n'
        printf '[terms]   %s\n' "$file"
        printf '[terms] Then re-run with --accept-terms (or OKURO_ACCEPT_TERMS=1) to accept them.\n'
    } >&2
    exit 3
fi

printf '\n'
cat "$file"
printf '\n'
printf 'Type "I accept" to accept these terms. Anything else cancels.\n> '
answer=""
IFS= read -r answer || answer=""
normalized="$(printf '%s' "$answer" | tr -s '[:space:]' ' ' | sed 's/^ //; s/ $//' | tr '[:upper:]' '[:lower:]')"
if [ "$normalized" = "i accept" ]; then
    printf '[terms] accepted: terms of use version %s\n' "$version"
    exit 0
fi
printf '[terms] not accepted.\n' >&2
exit 1
