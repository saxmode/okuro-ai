# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: The ONE declaration of third-party software okuro installs and runs
#   alongside itself. Read by GET /api/about (the About page's "Third-party
#   components" block) and enforced complete by tests/system/test_third_party.py.
# index:
#   class ThirdPartyComponent
#   COMPONENTS
#   def components / by_id / source_urls
# AGENT_HEADER_END -->
"""Third-party components, declared once.

THE DEFECT THIS EXISTS FOR. The About page's third-party block was written by
hand when the bundled SearXNG shipped (2026-09-22), and it listed SearXNG.
ComfyUI — GPL-3.0, cloned by ``inference.comfy_install`` and run unmodified as
a separate process since long before that — was not there, because nothing
connected "okuro now installs some upstream software" to "the page that says
so". Prose in a component is a copy of a fact, and a copy has no way of
noticing that the fact moved.

So the list is DATA. One tuple here, rendered by whatever surface needs it.
Adding a surface does not duplicate the list; adding a component does not
require finding the surfaces.

WHAT COUNTS. Software okuro INSTALLS onto the user's machine and then runs or
loads — a cloned program, a downloaded model weight. Not okuro's own Python
dependencies: those are declared in ``pyproject.toml``, resolved by pip, and
already visible to every tool that reads a lockfile. The line is "did okuro
fetch this itself, outside the package manager" — because that is exactly the
software a user cannot discover any other way.

THE OBLIGATION. Every entry here is run UNMODIFIED and at arm's length: okuro
never imports, patches, forks or vendors any of it, which is what keeps
okuro's own Apache-2.0 code outside a copyleft component's reach. What remains
owed is attribution and an offer of source, which is what ``source_url`` and
``license_url`` are for. Not legal advice; it is the shape the owner decided
on for SearXNG (2026-09-22) and for ComfyUI before it.

HOW A MISSING ENTRY IS CAUGHT. ``tests/system/test_third_party.py`` walks
``src/okuro`` with ``ast`` and collects every module-level string constant
holding a forge URL (github/gitlab/codeberg). That is not a convention someone
has to remember — it is the shape all three existing components already have,
because you cannot clone or download from a host you have not named. Every
such URL must be covered by an entry here, and okuro's own repository is the
only exemption. A fourth component added the same way fails the test on the
commit that adds it, not on the release that ships it.

The second arm covers units: every service in
``okuro.system.install.get_optional_service_registry`` must be claimed by an
entry, so an on-demand service cannot appear without its licence.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class ThirdPartyComponent:
    """One piece of upstream software okuro installs and runs.

    ``relationship`` is prose for the About page and says HOW okuro keeps its
    distance — the sentence a reader needs in order to know that okuro's own
    licence is not implicated. ``unmodified`` is the machine-readable half of
    the same claim; an entry that ever has to set it False is a decision, not
    a field edit.
    """

    id: str
    name: str
    purpose: str
    license: str
    license_url: str
    source_url: str
    relationship: str
    unmodified: bool = True
    #: Installed only on an explicit user action, never during onboarding.
    on_demand: bool = True
    #: The ``service_manager`` unit name, when okuro supervises it as a service.
    service: Optional[str] = None


#: THE LIST. Order is the order the About page shows.
COMPONENTS: tuple[ThirdPartyComponent, ...] = (
    ThirdPartyComponent(
        id="searxng",
        name="SearXNG",
        purpose="Web search without an API key.",
        license="AGPL-3.0-or-later",
        license_url="https://github.com/searxng/searxng/blob/master/LICENSE",
        source_url="https://github.com/searxng/searxng",
        relationship=(
            "Installed only when you choose to, unmodified from upstream, and "
            "run as a separate process on the loopback interface of this "
            "machine. okuro talks to it over HTTP and never imports it."
        ),
        service="okuro-searxng",
    ),
    ThirdPartyComponent(
        id="comfyui",
        name="ComfyUI",
        purpose="Image and video generation.",
        # Verified against the upstream LICENSE file on 2026-09-23: GPL-3.0.
        license="GPL-3.0",
        license_url="https://github.com/comfyanonymous/ComfyUI/blob/master/LICENSE",
        # The path okuro actually clones (inference/comfy_install.py
        # COMFY_REPO). Upstream moved the repo to the Comfy-Org organisation
        # and GitHub redirects this permanently, so the link still resolves;
        # it is written here as okuro fetches it so the two cannot drift.
        source_url="https://github.com/comfyanonymous/ComfyUI",
        relationship=(
            "Installed only when you consent, unmodified from upstream, and "
            "run as a separate process. Every interaction is an HTTP call to "
            "its own API — okuro never imports, forks or vendors it."
        ),
    ),
    ThirdPartyComponent(
        id="kokoro",
        name="Kokoro-82M (ONNX)",
        purpose="The offline voice okuro speaks with when no other engine is available.",
        # Two licences, one download: the kokoro-onnx release okuro pulls the
        # files from is MIT, and the model weights inside it are Apache-2.0.
        # Verified against the upstream README on 2026-09-23.
        license="Apache-2.0 (model) / MIT (kokoro-onnx)",
        license_url="https://github.com/thewh1teagle/kokoro-onnx/blob/main/LICENSE",
        source_url="https://github.com/thewh1teagle/kokoro-onnx",
        relationship=(
            "Unmodified upstream release files, downloaded on first use and "
            "loaded by the ONNX runtime. The weights are data okuro reads, "
            "not code it links."
        ),
    ),
)


def components() -> list[dict[str, Any]]:
    """The declaration as plain dicts, for an API response."""
    return [asdict(c) for c in COMPONENTS]


def by_id(component_id: str) -> Optional[ThirdPartyComponent]:
    return next((c for c in COMPONENTS if c.id == component_id), None)


def source_urls() -> set[str]:
    """Every upstream okuro declares it fetches from. Used by the gate test."""
    return {c.source_url for c in COMPONENTS}
