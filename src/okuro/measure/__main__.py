# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: `python -m okuro.measure` — the entry the recurring definition runs:
#   every overdue or never-run recurring measurement, judged by exit code.
# index: main
# AGENT_HEADER_END -->
"""Entry point for the `measure-due` recurring definition."""

from __future__ import annotations


def main() -> None:
    from okuro.cli.cmd_measure import run_due_cmd

    run_due_cmd.main(args=[], standalone_mode=True)


if __name__ == "__main__":
    main()
