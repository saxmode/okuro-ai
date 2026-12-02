# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Secret hygiene rule 2 — ONE declaration of what an agent may not
#   read or run (the vault, its key material, the encrypted config backups,
#   value-printing commands), rendered per client: Claude Code permission
#   deny rules, an Antigravity PreToolUse hook, Codex execpolicy rules.
# index: protected_paths | SECRET_COMMAND_RX | command_reason | path_reason |
#   claude_deny_rules | codex_rules_text | ANTIGRAVITY_HOOK | merge_claude_deny
# AGENT_HEADER_END -->
"""What an agent session may never touch, and how each client enforces it.

Paths (from okuro.keyring.storage): ``~/.okuro/keyring/`` holds ``keys.enc``,
``salt``, ``config.json``, ``.machine-fallback``, ``.initialized`` and
``key_meta.json``; a machine-bound vault derives its key from
``/etc/machine-id`` (or ``/var/lib/dbus/machine-id``); a master-password vault
keeps the password in the OS keyring, readable with ``secret-tool``.
``~/.okuro/keyring-config-backups/`` holds the encrypted config copies.

ENFORCEMENT IS PER CLIENT AND NOT EQUAL — see :data:`CLIENT_ENFORCEMENT`.
None of it stops a process running as the owner from reading the files; the
point is that an AGENT's tool calls are refused before they run.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional

#: Marker on every okuro-managed Codex rules file / Antigravity hook.
MANAGED = "okuro secret hygiene"


def protected_paths(home: Optional[Path] = None) -> list[str]:
    """Absolute paths an agent may not read (directories end with '/').

    ``home`` places the agent CLIs' credential files only; the vault dirs are
    wherever their owners put them (both resolve the real user home)."""
    from okuro.keyring import storage
    from okuro.keyring.config_migrate import backup_dir

    h = home or storage.real_user_home()
    # The two vault dirs are read from their owners, never re-spelled here
    # (todo 46b03937, class "keyring assumes one vault"): storage opens the
    # vault, config_migrate writes the backups. Production opens no other
    # vault — tests/keyring/test_agent_deny.py names a caller that would.
    return [
        f"{storage._default_keyring_dir()}/",
        f"{backup_dir()}/",
        f"{h}/.claude/.credentials.json",
        f"{h}/.codex/auth.json",
        f"{h}/.gemini/oauth_creds.json",
        "/etc/machine-id",
        "/var/lib/dbus/machine-id",
    ]


#: Shell commands that print (or hand over) a secret value or the vault key.
SECRET_COMMAND_RX = re.compile(
    r"""(?x)
      \bokuro\s+keys\s+(?:get|unlock-code|export|bind|unbind)\b
    | \bokuro\s+secret\s+restore-config\b
    | \bsecret-tool\s+(?:lookup|search)\b
    | \bKeyringStorage\b
    | \bokuro\.keyring\.(?:storage|scope)\b
    | \bget_all_keys\b
    | \b_get_fernet\b
    | \.okuro/keyring(?:-config-backups)?\b
    | /etc/machine-id\b
    | /var/lib/dbus/machine-id\b
    """
)


def command_reason(command: str) -> Optional[str]:
    """Why ``command`` is refused for an agent, else None."""
    m = SECRET_COMMAND_RX.search(command or "")
    if not m:
        return None
    return (
        f"okuro secret hygiene: '{m.group(0)}' would expose a secret value or the "
        "vault key to this agent. Use the secret BY NAME: "
        "okuro secret run VAR=<name> -- <command>"
    )


def path_reason(path: str, home: Optional[Path] = None) -> Optional[str]:
    p = os.path.abspath(os.path.expanduser(path or ""))
    for prot in protected_paths(home):
        if p == prot.rstrip("/") or (prot.endswith("/") and p.startswith(prot)):
            return f"okuro secret hygiene: {prot} is the secret vault or its key material"
    return None


# ── Claude Code ─────────────────────────────────────────────────────────────

def claude_deny_rules() -> list[str]:
    """``permissions.deny`` entries for ~/.claude/settings.json.

    Read/Edit rules: ``~/`` is home-relative, ``//`` an absolute path
    (Claude Code permission syntax). Bash rules are prefix / wildcard
    matches — a speed bump, not a wall: a command that reaches the same
    file another way is not caught (the agent_guard refusal and the
    redaction seam are the layers behind it).
    """
    rules = [
        "Read(~/.okuro/keyring/**)",
        "Edit(~/.okuro/keyring/**)",
        "Read(~/.okuro/keyring-config-backups/**)",
        "Edit(~/.okuro/keyring-config-backups/**)",
        "Read(//etc/machine-id)",
        "Read(//var/lib/dbus/machine-id)",
        # The agent CLIs' own login credentials (OAuth tokens) — same class.
        "Read(~/.claude/.credentials.json)",
        "Read(~/.codex/auth.json)",
        "Read(~/.gemini/oauth_creds.json)",
        "Bash(okuro keys get:*)",
        "Bash(okuro keys unlock-code:*)",
        "Bash(okuro keys export:*)",
        "Bash(okuro secret restore-config:*)",
        "Bash(secret-tool lookup:*)",
        "Bash(secret-tool search:*)",
        "Bash(*KeyringStorage*)",
        "Bash(*okuro.keyring.storage*)",
        "Bash(*get_all_keys*)",
        "Bash(*.okuro/keyring/*)",
        "Bash(*keyring-config-backups*)",
        "Bash(*/etc/machine-id*)",
    ]
    return rules


def merge_claude_deny(settings: dict) -> tuple[dict, int]:
    """``settings`` with okuro's deny rules added (union, order kept).

    Never removes a rule — a user's own deny list only grows. Returns the new
    dict and how many rules were added.
    """
    out = dict(settings)
    perms = dict(out.get("permissions") or {})
    deny = list(perms.get("deny") or [])
    added = 0
    for rule in claude_deny_rules():
        if rule not in deny:
            deny.append(rule)
            added += 1
    perms["deny"] = deny
    out["permissions"] = perms
    return out, added


# ── Codex (execpolicy, ~/.codex/rules/*.rules) ──────────────────────────────

#: argv prefixes Codex's execpolicy refuses. Prefix matching on argv only —
#: Codex has no per-path read deny (its read-only sandbox reads everything).
CODEX_FORBIDDEN_PREFIXES = (
    ("okuro", "keys", "get"),
    ("okuro", "keys", "unlock-code"),
    ("okuro", "keys", "export"),
    ("okuro", "secret", "restore-config"),
    ("secret-tool", "lookup"),
    ("secret-tool", "search"),
)


def codex_rules_text() -> str:
    lines = [f"# {MANAGED} — generated by okuro; edits are overwritten.",
             "# Commands that would print a secret value to the agent."]
    for prefix in CODEX_FORBIDDEN_PREFIXES:
        lines.append(
            "prefix_rule(pattern=" + json.dumps(list(prefix)) + ', decision="forbidden", '
            'justification="okuro secret hygiene: use okuro secret run VAR=<name> -- <cmd>")'
        )
    return "\n".join(lines) + "\n"


# ── Antigravity (PreToolUse command hook) ───────────────────────────────────

ANTIGRAVITY_HOOK_NAME = "okuro-secret-guard"
ANTIGRAVITY_HOOK_FILENAME = "okuro-secret-guard.py"


def antigravity_hook_script(home: Optional[Path] = None) -> str:
    """Self-contained PreToolUse hook (Antigravity may run it under a bare
    system python). Denies a tool call whose command matches
    :data:`SECRET_COMMAND_RX` or whose arguments name a protected path.

    Every exit path prints a ``decision``: agy's contract makes it required,
    and an empty ``{}`` is read as deny — which once blocked every tool call.
    ``allow`` only clears the hook; agy's own permission check still runs."""
    return (
        "#!/usr/bin/env python3\n"
        f"# {MANAGED}: Antigravity PreToolUse guard. Auto-generated by okuro.\n"
        "import json, os, re, sys\n"
        f"RX = re.compile({SECRET_COMMAND_RX.pattern!r}, re.X)\n"
        f"PROTECTED = {protected_paths(home)!r}\n"
        "def strings(o):\n"
        "    if isinstance(o, str):\n"
        "        yield o\n"
        "    elif isinstance(o, dict):\n"
        "        for v in o.values():\n"
        "            yield from strings(v)\n"
        "    elif isinstance(o, list):\n"
        "        for v in o:\n"
        "            yield from strings(v)\n"
        "def deny(reason):\n"
        "    print(json.dumps({'decision': 'deny', 'reason': reason}))\n"
        "    sys.exit(0)\n"
        "try:\n"
        "    payload = json.load(sys.stdin)\n"
        "except Exception:\n"
        "    print(json.dumps({'decision': 'allow'})); sys.exit(0)\n"
        "args = ((payload or {}).get('toolCall') or {}).get('args') or {}\n"
        "for s in strings(args):\n"
        "    m = RX.search(s)\n"
        "    if m:\n"
        "        deny('okuro secret hygiene: ' + m.group(0) + ' would expose a secret value. '\n"
        "             'Use the secret by NAME: okuro secret run VAR=<name> -- <command>')\n"
        "    if len(s) < 4096:\n"
        "        p = os.path.abspath(os.path.expanduser(s.strip()))\n"
        "        for prot in PROTECTED:\n"
        "            if p == prot.rstrip('/') or (prot.endswith('/') and p.startswith(prot)):\n"
        "                deny('okuro secret hygiene: ' + prot + ' is the secret vault or its key material')\n"
        "print(json.dumps({'decision': 'allow'}))\n"
    )


def merge_antigravity_hooks(data: dict, hook_path: str) -> dict:
    """hooks.json with okuro's named PreToolUse guard; other hooks verbatim."""
    out = dict(data)
    out[ANTIGRAVITY_HOOK_NAME] = {
        "PreToolUse": [
            {
                "matcher": "*",
                "hooks": [{"type": "command", "command": f'python3 "{hook_path}"', "timeout": 10}],
            }
        ]
    }
    return out


#: What each client can and cannot enforce (report + `okuro doctor` input).
CLIENT_ENFORCEMENT = {
    "claude-code": {
        "file_read_deny": "yes — permissions.deny Read()/Edit() rules",
        "command_deny": "yes — permissions.deny Bash() prefix/wildcard rules (bypassable by rephrasing)",
        "cli_refusal": "yes — okuro keys get refuses on CLAUDECODE / CLAUDE_CODE_ENTRYPOINT / AI_AGENT",
    },
    "codex": {
        "file_read_deny": "no — the sandbox can read every file the user can",
        "command_deny": "yes — execpolicy prefix_rule(decision=forbidden) on argv prefixes",
        "cli_refusal": "yes — okuro keys get refuses on CODEX_CI / CODEX_THREAD_ID / CODEX_SESSION_ID",
    },
    "antigravity": {
        "file_read_deny": "yes — PreToolUse hook denies any tool call naming a protected path",
        "command_deny": "yes — the same hook denies run_command matching the secret patterns",
        "cli_refusal": "yes — okuro keys get refuses on ANTIGRAVITY_AGENT / ANTIGRAVITY_CONVERSATION_ID",
    },
}


__all__ = [
    "ANTIGRAVITY_HOOK_FILENAME",
    "ANTIGRAVITY_HOOK_NAME",
    "CLIENT_ENFORCEMENT",
    "CODEX_FORBIDDEN_PREFIXES",
    "SECRET_COMMAND_RX",
    "antigravity_hook_script",
    "claude_deny_rules",
    "codex_rules_text",
    "command_reason",
    "merge_antigravity_hooks",
    "merge_claude_deny",
    "path_reason",
    "protected_paths",
]
