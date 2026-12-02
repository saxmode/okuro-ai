# SPDX-License-Identifier: Apache-2.0
"""The automatic review aid for review gates (owner decision 13677e0b).

kinds   — per-kind checklists (data) + the kind of a result
measure — per-file and per-pair measurements, Module auto checks
sheets  — inputs × variants comparison sheets (PNG)
ports   — where it reads from (this process's store | an okuro over HTTP)
aid     — build / recommend / render / write the Stream-B report
"""

from okuro.media.review_aid.aid import build, prepare, recommend, render_markdown, view, write_artifact

__all__ = ["build", "prepare", "recommend", "render_markdown", "view", "write_artifact"]
