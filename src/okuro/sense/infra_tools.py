# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Infra module tools — the INFRASTRUCTURE MAP for agents (okuro-produce
#          architecture v2 P1b): what is installed and ready on this machine,
#          read before anything is tried. infra_map (GPUs, the current image of
#          every install per arch with its doors and a class summary, the model
#          store by kind; ≤ 6 KB), infra_provides (a node class, a loader option
#          such as "CLIPLoader type", a CLI -> FOUND only from a runtime's own
#          report, UNVERIFIED from a code read, NOT HERE / NOT SEEN),
#          infra_snapshot (one image row in full). All read-only for the
#          machine: no runtime start, no lease, no GPU; the rows they refresh
#          are okuro's own (inference/infra_map, table infra_images).
# index: imports | def _text | def get_tools | async def handle_tool
# AGENT_HEADER_END -->
"""Infra module tools — the infrastructure map."""

import json
import logging

from mcp.types import TextContent, Tool

logger = logging.getLogger(__name__)


def _text(data) -> list[TextContent]:
    if isinstance(data, str):
        return [TextContent(type="text", text=data)]
    return [TextContent(type="text", text=json.dumps(data, indent=2, default=str))]


def get_tools() -> list[Tool]:
    return [
        Tool(
            name="infra_map",
            description=(
                "The installation map of THIS machine — call it BEFORE planning a model, a "
                "runtime or an install, so nothing is tried blind or done twice. Returns (≤ 6 KB): "
                "the GPUs with their arch (ada / bw), the CURRENT image of every runtime install "
                "(today: each ComfyUI home, a pseudo:sha256 digest = an install with no image "
                "yet) with its status, the doors and GPUs that run it, ComfyUI / torch / CUDA, "
                "packs and a node-class summary, an image -> door line per arch, and the model "
                "store by kind — images grouped per arch, every line with its source and its "
                "age. 'proven' = the runtime's own report; 'UNVERIFIED — nothing ran' = a read "
                "of the install's code. Never starts a runtime, takes a lease or uses a GPU. "
                "Follow up with infra_provides(need) or infra_snapshot(digest)."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "family": {"type": "string",
                               "description": "Only images of this family (comfyui)."},
                    "arch": {"type": "string",
                             "description": "Only this GPU arch: ada (cc 8.9), bw (cc 12.0), "
                                            "or sm_<NN>."},
                },
            },
        ),
        Tool(
            name="infra_provides",
            description=(
                "Which current images provide a need, with what each has — or NOT HERE. A need "
                "is a node class ('CLIPLoader'), an input's choices ('CLIPLoader type' or "
                "'CLIPLoader.type'), one choice ('CLIPLoader type <value>' -> the images "
                "that have it and those that lack it), a CLI ('ffmpeg': an install's venv, and "
                "the host PATH a host install sees), or a bare choice value. The verdict: FOUND "
                "only when a runtime's own report shows it; UNVERIFIED when only a read of the "
                "install's code or a file on disk does (nothing ran — a pack may fail to load); "
                "NOT HERE when every runtime report lacks it; NOT SEEN when it is missing but "
                "some image was only code-read. Every line names its source and its age. A "
                "model-file choice (ckpt_name …) is the model store, not the image — said so."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "need": {"type": "string",
                             "description": "A node class, 'Class input [value]', a CLI, or a "
                                            "choice value."},
                    "family": {"type": "string", "description": "Only images of this family."},
                },
                "required": ["need"],
            },
        ),
        Tool(
            name="infra_snapshot",
            description=(
                "One image row in full, by the digest infra_map prints (a unique prefix "
                "works): tag, arch, base / layer, what it was built from (lock, base digest, "
                "layer file), and its capability snapshot — every loader option, packs at "
                "commits, torch / CUDA, venv CLIs, class counts. Pass classes=true for every "
                "class name and choice, or a filter to list only those that contain it. Rows "
                "never change: a new build or reading is a new row."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "digest": {"type": "string",
                               "description": "sha256:… or pseudo:sha256:… (a unique prefix)."},
                    "classes": {"type": "boolean", "default": False,
                                "description": "List every node class and every choice."},
                    "filter": {"type": "string",
                               "description": "Only classes / choices whose name contains this "
                                              "(case-insensitive)."},
                },
                "required": ["digest"],
            },
        ),
    ]


async def handle_tool(name: str, arguments: dict) -> list[TextContent]:
    from okuro.inference import infra_map as M

    args = arguments or {}
    try:
        if name == "infra_map":
            data = M.map_data(family=str(args.get("family") or "").strip() or None,
                              arch=str(args.get("arch") or "").strip() or None)
            return _text(M.render_map(data))
        if name == "infra_provides":
            res = M.provides(str(args.get("need") or ""),
                             family=str(args.get("family") or "").strip() or None)
            return _text(M.render_provides(res))
        if name == "infra_snapshot":
            view = M.snapshot_view(str(args.get("digest") or ""),
                                   classes=bool(args.get("classes")),
                                   filter=str(args.get("filter") or "").strip() or None)
            return _text(M.render_snapshot(view))
    except M.InfraMapError as exc:
        return _text(f"{name}: {exc}")
    return _text({"error": f"unknown tool: {name}"})
