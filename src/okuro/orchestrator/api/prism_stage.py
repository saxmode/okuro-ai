# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: HTTP surface for prism motion decks — start a new deck from what + to whom,
#   list the runs (built and in progress) for the prism page, serve a built deck and its
#   contact sheets. Bearer-protected like every /api route: decks carry reader-specific
#   content and must not be reachable by URL alone.
# index: router | new_deck | list_runs | deck_html | deck_sheet
# AGENT_HEADER_END -->
"""/api/prism-stage — motion decks for the prism page."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response

router = APIRouter(prefix="/api/prism-stage", tags=["prism"])


def _reader_dir(run_id: str, reader: str):
    from okuro.prism.stage.runs import load_run
    try:
        return load_run(run_id).reader_dir(reader)
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/decks")
def new_deck(payload: dict) -> dict:
    """``{brief, recipients: [{person_id, channel_id?}]}`` -> the run and the orchestrator task that makes it.
    Everything else (research, language, purpose, design) the process decides itself."""
    from okuro.orchestrator.workflow_start import WorkflowStartError
    from okuro.prism.stage.workflow import launch

    brief = str(payload.get("brief") or "").strip()
    recipients = payload.get("recipients") or []
    if not brief:
        raise HTTPException(400, "say what the deck should carry")
    if not isinstance(recipients, list) or not recipients:
        raise HTTPException(400, "pick at least one recipient")
    try:
        return launch(brief=brief, recipients=recipients)
    except WorkflowStartError as e:
        raise HTTPException(e.status, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/runs")
def list_runs() -> dict:
    from okuro.prism.stage.runs import list_runs as _list
    return {"runs": _list()}


@router.get("/runs/{run_id}/{reader}/deck")
def deck_html(run_id: str, reader: str) -> Response:
    f = _reader_dir(run_id, reader) / "deck" / "index.html"
    if not f.is_file():
        raise HTTPException(404, "this reader's deck is not built yet")
    from okuro.orchestrator.api.security_headers import STAGE_DECK_CSP
    # The deck's own CSP wins over the app's (the middleware only setdefault()s): without it the
    # deck's inline engine is blocked and the deck is a frozen first frame.
    return Response(f.read_bytes(), media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Content-Security-Policy": STAGE_DECK_CSP})


@router.get("/runs/{run_id}/{reader}/sheet/{kind}")
def deck_sheet(run_id: str, reader: str, kind: str) -> Response:
    if kind not in ("rest", "motion"):
        raise HTTPException(404, "kind is rest or motion")
    f = _reader_dir(run_id, reader) / "deck" / "check" / f"{kind}-sheet.png"
    if not f.is_file():
        raise HTTPException(404, "no contact sheet — the deck has not been checked")
    return Response(f.read_bytes(), media_type="image/png", headers={"Cache-Control": "no-store"})
