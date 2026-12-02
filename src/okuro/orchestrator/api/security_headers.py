# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: FastAPI middleware that sets baseline security hardening headers on every response
# index:
#   class SecurityHeadersMiddleware
#   SECURITY_HEADERS (module-level mapping)
#   DELIVERABLE_CSP · REDLINE_CSP · STAGE_DECK_CSP (per-route overrides)
# AGENT_HEADER_END -->
"""Security headers middleware for the Okuro orchestrator API.

Sets CSP, X-Frame-Options, X-Content-Type-Options, Referrer-Policy and
Permissions-Policy on every response. Registered AFTER the bearer auth
middleware so unauthenticated 401 responses also carry the headers.
"""
from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


SECURITY_HEADERS: dict[str, str] = {
    # pywebview injects its js_api bridge into every loaded page by calling
    # `new Function(params, funcBody)` at runtime — which is governed by
    # script-src and requires 'unsafe-eval'. Without it, window.pywebview
    # exists but window.pywebview.api is an empty object: every
    # get_bounds / resize_to / close / minimize call from the React chrome
    # silently throws "not a function" and the user's min/max/close/resize
    # interactions look broken. okuro binds to 127.0.0.1 only and all page
    # content is first-party, so the practical XSS surface that
    # 'unsafe-eval' opens is effectively zero here — the trade-off is
    # acceptable for a local app. A stricter CSP would need pywebview to
    # move to a trusted-types / per-origin-script model, which upstream
    # hasn't.
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        # media-src for prism's on-box audio/video briefs embedded as data: URIs
        # (audiobrief block) — same-origin generation, nothing external.
        "media-src 'self' data: blob:; "
        "connect-src 'self' ws: wss:; "
        "font-src 'self' data:; "
        # 'self' (not 'none') so okuro can embed its OWN pages — e.g. a live
        # okuro·flow chart inside an okuro·slides deck. Cross-origin framing
        # (clickjacking) stays blocked. okuro binds to 127.0.0.1 only.
        "frame-ancestors 'self'; "
        "frame-src 'self'; "
        "base-uri 'self'; "
        "form-action 'self'"
    ),
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    # microphone=(self), NOT microphone=(). The empty allowlist disables the
    # feature for EVERY origin including okuro's own, and okuro dictates:
    # notes, the chat composer, the pulse overlay and the gantt all call
    # getUserMedia through `lib/dictation`. Measured in Chromium against this
    # server on 2026-09-23 — `document.featurePolicy.allowsFeature('microphone')`
    # was false and `navigator.permissions.query({name:'microphone'})` read
    # `denied`, against `true`/`prompt` on a control page served with no header.
    # It looked fine for a year because the desktop shell (then WebKitGTK) did
    # not enforce Permissions-Policy: dictation worked in the app and was dead in
    # every real browser on the LAN. `(self)` grants the mic to okuro's own
    # origin only — no cross-origin frame gets it, and camera / geolocation /
    # payment stay fully closed because nothing here asks for them.
    "Permissions-Policy": "camera=(), microphone=(self), geolocation=(), payment=()",
}


# CSP for SERVED DELIVERABLES only (GET /api/preview/{id}/file). Agent-
# generated decks/reports are standalone HTML that legitimately use inline
# <script>/<style> and pull fonts/CSS/images from CDNs — the app's strict
# script-src (no 'unsafe-inline') blocks the inline reveal JS, leaving the
# whole deck at opacity:0 (renders BLANK), and style/font-src 'self' blocks
# Google Fonts. This relaxed policy is applied ONLY to the file endpoint, so
# the SPA keeps its strict CSP. Threat model matches the rest of okuro:
# 127.0.0.1-only, first-party artifacts, opened in a separate tab. script-src
# stays inline-only (NOT https:) — we run the deck's own inline JS, not
# arbitrary remote scripts.
DELIVERABLE_CSP: str = (
    "default-src 'self' data: blob:; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob:; "
    "style-src 'self' 'unsafe-inline' https:; "
    "font-src 'self' data: https:; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' data: blob: https:; "
    "connect-src 'self' https: data:; "
    "frame-src 'self' https:; "
    "frame-ancestors 'self'; "
    "base-uri 'self'"
)


# CSP for REDLINE-SERVED DOCUMENTS only. Derived from DELIVERABLE_CSP with
# every `https:` source removed: a redline document is served into a sandbox
# that carries a per-document token in its own URL, and DELIVERABLE_CSP's
# `connect-src https:` / `img-src https:` were measured to permit beaconing
# that token to any external host with ZERO violations. connect-src is 'none'
# because the overlay talks to the parent by postMessage and never fetches;
# the PARENT holds the global bearer and performs every write.
# 127.0.0.1/localhost are listed explicitly because the document is served
# into an OPAQUE origin (sandbox without allow-same-origin), where `'self'`
# has no tuple origin to match.
REDLINE_CSP: str = (
    "default-src 'self' data: blob: http://127.0.0.1:* http://localhost:*; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' blob: "
    "http://127.0.0.1:* http://localhost:*; "
    "style-src 'self' 'unsafe-inline' http://127.0.0.1:* http://localhost:*; "
    "font-src 'self' data: http://127.0.0.1:* http://localhost:*; "
    "img-src 'self' data: blob: http://127.0.0.1:* http://localhost:*; "
    "media-src 'self' data: blob: http://127.0.0.1:* http://localhost:*; "
    "connect-src 'none'; "
    "frame-src 'none'; "
    "object-src 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'self'; "
    "base-uri 'none'"
)


# CSP for STAGE DECKS only (GET /api/prism-stage/runs/{run}/{reader}/deck). A stage deck is ONE
# self-contained file: its engine is an inline <script>, fonts and images are data: URIs, and it
# never fetches anything. The app CSP (no 'unsafe-inline') leaves it a frozen first frame, and a
# blob: copy opened from the SPA inherits the SPA's CSP, so the deck is always opened by its real
# URL. Because that URL may carry the bearer as ?token= (desktop-app path), the deck gets NO
# network at all: nothing to connect, frame, post or load from outside, so its own script cannot
# carry the token anywhere. Navigation (the presenter / script views open the same URL with a
# #fragment) is not governed by CSP; Referrer-Policy no-referrer stays from the app headers.
STAGE_DECK_CSP: str = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "media-src data: blob:; "
    "connect-src 'none'; "
    "frame-src 'none'; "
    "object-src 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'self'; "
    "base-uri 'none'"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Attach defense-in-depth headers to every HTTP response."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response
