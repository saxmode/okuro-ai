# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Abstract base for provider adapters.
# index: class ProviderAdapter (footprint, enforcement_capability, event_capabilities, hook_emissions, gate_bodies)
# AGENT_HEADER_END -->
"""Abstract base for provider adapters."""

from abc import ABC, abstractmethod


class ProviderAdapter(ABC):
    """Each provider adapter configures a specific agent provider.

    Responsibilities:
    - Generate provider-specific instruction files
    - Install enforcement hooks where supported
    - Detect if the provider is available on this system
    - Produce protocol fragments for subagent prompts
    """

    name: str  # e.g. "claude", "codex", "gemini"

    @abstractmethod
    def generate_instructions(self) -> list[str]:
        """Generate provider-specific instruction files to canonical paths.

        Each adapter writes to its provider's standard config location
        (e.g., ~/.claude/, ~/.codex/, ~/.gemini/). No output_dir needed —
        paths are fixed per provider.

        Returns:
            List of absolute paths of files written.
        """

    @abstractmethod
    def install_hooks(self) -> list[str]:
        """Install enforcement hooks for this provider.

        Returns empty list if the provider has no hook system.
        """

    def skills_dir(self) -> str | None:
        """Where this provider reads USER-level skills (`<dir>/<name>/SKILL.md`, the open skills standard).

        None = this provider has no skill surface, and `install_skills()` writes nothing for it.
        """
        return None

    def install_skills(self) -> list[str]:
        """Write okuro's shared skills (today: `closeout`) into this provider's skills folder.

        The content comes from `okuro.sense.closeout`, the same for every provider apart from the tool form and
        the provider's own frontmatter/policy extras, so a provider gets the trigger and the server keeps the logic.
        A skill of the same name that okuro did not write (no okuro marker in its SKILL.md) is left alone and
        logged: the user's own file wins.
        """
        import logging
        import os

        from okuro.sense import closeout
        from okuro.sense.providers._profile_compliance import atomic_write_text

        root = self.skills_dir()
        if not root:
            return []
        skill_dir = os.path.join(root, closeout.SKILL_NAME)
        existing = os.path.join(skill_dir, "SKILL.md")
        if os.path.exists(existing):
            with open(existing, encoding="utf-8") as fh:
                if "okuro.sense.closeout" not in fh.read():
                    logging.getLogger(__name__).warning(
                        "provider %s: %s exists and was not written by okuro; left untouched", self.name, existing
                    )
                    return []
        written = []
        for rel, text in closeout.skill_files(self.name).items():
            path = os.path.join(skill_dir, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            current = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    current = fh.read()
            if current != text:
                atomic_write_text(path, text)
            written.append(path)
        return written

    def footprint(self) -> list[dict]:
        """Every file this adapter writes into the provider's home — or okuro's part of a shared file — as
        ``_footprint`` entries with HOME-relative paths.

        The one list ``okuro uninstall`` and the wipe scripts remove (``okuro.sense.providers._footprint``). Build
        it from the same names the install code writes from; ``tests/providers/test_footprint.py`` installs every
        adapter into a temp HOME and fails on a write no entry covers. Default: nothing written, nothing listed.
        """
        return []

    def enforcement_capability(self) -> dict:
        """Declare what this provider can ENFORCE, versus merely be told.

        Rule 4 of the tier model: adapters detect capability and degrade
        LOUDLY, never silently. The failure this prevents is the default one —
        when a provider changes or lacks a hook surface, nothing raises and
        nothing logs, so an absent gate is indistinguishable from a working
        one with nothing to deny. Three of the four known churn modes produce
        no error at all (openai/codex#21639, antigravity config-path churn,
        a matcher that stops matching); the fourth denies everything
        (manaflow-ai/cmux#5358).

        The default is the SAFE claim: no blocking capability. An adapter that
        can enforce must say so explicitly, and say where the claim came from —
        `verified` is a provenance string, not a boolean, because "we read it
        in a blog post" and "we read it out of the installed binary" are not
        the same evidence and should not render the same.

        Keys:
          blocking_pre_tool  can a hook refuse a tool call before it runs
          shell_tool         the tool name carrying shell commands, if any
          command_field      dotted path to the command text in the payload
          deny_contract      how a refusal is expressed
          verified           where the claim comes from, and when
          degradation        what is LOST when this provider cannot enforce;
                             None only when nothing is lost
        """
        return {
            "provider": self.name,
            "blocking_pre_tool": False,
            "shell_tool": None,
            "command_field": None,
            "deny_contract": None,
            "verified": "not probed",
            "degradation": (
                "no declared enforcement capability — treat every gate as "
                "advisory on this provider until an adapter overrides this"
            ),
        }

    def event_capabilities(self) -> dict:
        """Per EVENT KIND, what this provider can do: {kind: EventCapability(native, can_block, contract, provenance)}.

        Extends :meth:`enforcement_capability`, which describes pre-tool only and so cannot say "the event exists
        but cannot block" (Claude's SubagentStart), "stop is a follow-up only" (Cursor) or "no subagent stop"
        (Antigravity). Every kind in ``_hook_registry.EVENT_KINDS`` must be present; the parity ratchet checks each
        emitted hook lands on a seam that can carry it. The default is the SAFE claim: no seam anywhere, not probed.
        """
        from ._hook_registry import EVENT_KINDS, EventCapability

        return {kind: EventCapability(None, False, None, "not probed — no adapter override") for kind in EVENT_KINDS}

    def hook_emissions(self) -> dict:
        """{spec id: Emission | NoSeam} — what this provider emits for each registry spec (``_hook_registry``)."""
        from ._hook_registry import emissions_for

        return emissions_for(self.name)

    def gate_bodies(self) -> dict[str, str]:
        """The gate scripts this provider would emit: {name: rendered source}.

        Rendered, not installed — this must work on a machine where the
        provider is absent, because the parity test that reads it runs in CI.

        Why it exists: `enforcement_capability()` says whether a provider CAN
        block, and that boolean cannot say WHICH rules it blocks on. Cursor
        answers True, emits a real gate, and carries no hunt detection; the
        record read as full coverage and nothing disagreed. Coverage is
        therefore measured from what an adapter actually emits, and this is the
        seam that exposes it.

        Default: every pre-tool script the hook-spec registry emits for this
        provider, rendered exactly as install_hooks() writes it (each file
        once). A provider the registry does not know returns {} — no gate,
        honestly reported as covering no rules.
        """
        from ._hook_registry import render_emission, scripts_for

        bodies: dict[str, str] = {}
        for name, em in scripts_for(self.name).items():
            if em.seam != "pre_tool":
                continue
            try:
                bodies[name] = render_emission(em)
            except Exception:  # a body that cannot render enforces nothing
                bodies[name] = ""
        return bodies

    def gate_coverage(self) -> dict[str, bool]:
        """Which contract rules this provider's emitted gates enforce."""
        from ._gate_contract import gate_coverage

        return gate_coverage(self.gate_bodies())

    @abstractmethod
    def detect(self) -> bool:
        """Check if this provider is available on this system."""

    @abstractmethod
    def get_subagent_protocol(self, bootstrap_context: str) -> str:
        """Protocol fragment to inject when this provider runs as a subagent."""
