# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: okuro bridge — LLM invocation via routing.
# index: imports | def bridge | def bridge_invoke | def bridge_providers
# AGENT_HEADER_END -->
"""okuro bridge — LLM invocation via routing."""

import click

from .output import console, data_table, heading


@click.group()
def bridge():
    """LLM invocation via hashi routing."""


@bridge.command("invoke")
@click.argument("prompt", required=False)
@click.option("--prompt-file", "prompt_file", default=None, type=click.Path(exists=True, dir_okay=False),
              help="Read the prompt from a file (for large prompts, e.g. full bootstrap packets).")
@click.option("--capability", default="quality", help="Routing capability (quality, fast-draft, deep-research, analysis).")
@click.option("--provider", default=None, help="Force a specific provider.")
@click.option("--system-prompt", "system_prompt", default=None, help="System prompt for the model.")
@click.option("--temperature", type=float, default=None,
              help="Sampling temperature (only some routes honour it; a drop is reported).")
@click.option("--require", "require", multiple=True,
              help="A parameter the call must not run without (repeatable), e.g. temperature.")
def bridge_invoke(prompt, prompt_file, capability, provider, system_prompt=None,
                  temperature=None, require=()):
    """Send a prompt to an LLM via routing. Provide PROMPT or --prompt-file."""
    from okuro.bridge import invoke

    # Route parameters only when given: the report below says what the route
    # did with them (okuro.bridge.params).
    extra = {k: v for k, v in (("system_prompt", system_prompt),
                                ("temperature", temperature)) if v is not None}
    if require:
        extra["require"] = tuple(require)
    result = invoke(prompt=prompt, prompt_file=prompt_file,
                    capability=capability, provider=provider, **extra)
    if not result.get("success"):
        console.print(f"[red]{result.get('error') or 'invocation failed'}[/red]")
        raise SystemExit(1)
    click.echo(result.get("output", ""))
    rep = result.get("params") or {}
    if rep.get("dropped"):
        route = f"{result.get('provider')}/{result.get('model')}"
        for name in rep["dropped"]:
            click.echo(f"note: {route} did not honour {name}: "
                       f"{(rep.get('why') or {}).get(name, '')}", err=True)


@bridge.command("providers")
def bridge_providers():
    """List available LLM providers and routing."""
    from okuro.bridge import list_providers, get_routing_table

    providers = list_providers()
    routing = get_routing_table()

    heading("Providers")
    rows = []
    for p in providers:
        rows.append([p.get("name", "?"), p.get("status", "?"), str(p.get("models", "?"))])
    console.print(data_table(["NAME", "STATUS", "MODELS"], rows))

    if routing:
        heading("Routing")
        rows = []
        for cap, target in routing.items():
            rows.append([str(cap), str(target)])
        console.print(data_table(["CAPABILITY", "PROVIDER"], rows))
