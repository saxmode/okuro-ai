# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Command line for the stage: build a deck folder, render-check a built deck.
# index: main
# AGENT_HEADER_END -->
"""python -m okuro.stage build <deck-dir> --input <dir> [--kit <dir>]
python -m okuro.stage check <index.html> <out-dir> [--source <file>] [--show <file>]"""

from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m okuro.stage", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build <deck-dir>/index.html")
    b.add_argument("deck")
    b.add_argument("--input", required=True, help="folder with show.js and meta.json")
    b.add_argument("--kit", default=None, help="design kit folder (default: okuro)")
    c = sub.add_parser("check", help="render-check a built deck")
    c.add_argument("deck_html")
    c.add_argument("out")
    c.add_argument("--source")
    c.add_argument("--show")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        from okuro.stage.builder import StageError, build
        try:
            out = build(a.deck, a.input, a.kit)
        except StageError as e:
            print(f"build failed: {e}", file=sys.stderr)
            return 2
        print(f"{out} {out.stat().st_size / 1024:.0f} KB")
        return 0
    from okuro.stage.checker import check, passed
    res = check(a.deck_html, a.out, source=a.source, show=a.show)
    print(json.dumps(res["summary"], indent=1))
    return 0 if passed(res["summary"]) else 1


if __name__ == "__main__":
    sys.exit(main())
