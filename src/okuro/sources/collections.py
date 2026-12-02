# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: code
# purpose: Logged-in sources — a TikTok favourites page / collection listed
#          through Playwright with the user's session cookie from the okuro
#          keyring. Ported from the external scanner's favourites monitor.
# index: COOKIE_NAMES | def load_cookie | def cookiefile_from_keyring |
#        def list_collection | def _scrape_tiktok
# AGENT_HEADER_END -->
"""Collections: what the USER saved, which needs the user's session.

The cookie lives in the okuro keyring as JSON
(``{"sessionid": "...", "ms_token": "..."}``) under the source's
``secret_key`` — never in a file in a container, never in a .env.

Failure semantics follow the liveness contract: a collection is never
legitimately empty, so 0 captured items is a scrape FAILURE (broken selector,
dead cookie, changed API) and raises — it must not read as "nothing new".
A redirect to login, or a visible login control, is an expired cookie
(TikTok serves anonymous pages without redirecting — measured 2026-07-15).

The scanner's other hard-won rule — "new" means first sight, not createTime —
is enforced by the caller: ``store.add_item`` dedups on (platform, id), and
``poll.py`` seeds a collection's backlog silently on its first run.
"""

from __future__ import annotations

import json
import tempfile
import time
from typing import Optional

from okuro.sources.platforms import FetchError, Found

COOKIE_NAMES = ("sessionid", "ms_token", "tt_webid_v2", "s_v_web_id")
_ITEM_ENDPOINTS = ("/api/favorite/item_list", "/api/bookmark/list", "/api/collection/item_list")
SCROLLS = 5
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")


def load_cookie(key: str) -> dict:
    from okuro.keyring.storage import KeyringStorage

    raw = KeyringStorage().get_key(key)
    if not raw:
        raise FetchError(f"keyring entry {key!r} is empty — store the session cookie JSON there")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {"sessionid": raw.strip()}   # a bare sessionid value is accepted
    if not data.get("sessionid"):
        raise FetchError(f"keyring entry {key!r} has no 'sessionid'")
    return data


def cookiefile_from_keyring(key: str, domain: str = ".tiktok.com") -> str:
    """Write the cookie as a Netscape cookie file for yt-dlp; return its path."""
    cookies = load_cookie(key)
    f = tempfile.NamedTemporaryFile("w", prefix="okuro-cookie-", suffix=".txt", delete=False)
    f.write("# Netscape HTTP Cookie File\n")
    exp = int(time.time()) + 86400 * 30
    for k, v in cookies.items():
        if v:
            f.write(f"{domain}\tTRUE\t/\tTRUE\t{exp}\t{k}\t{v}\n")
    f.close()
    return f.name


def _scrape_tiktok(url: str, cookies: dict) -> list[Found]:
    from playwright.sync_api import sync_playwright

    captured: dict[str, Found] = {}

    def on_response(resp):
        if not any(ep in resp.url for ep in _ITEM_ENDPOINTS):
            return
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            return
        for it in data.get("itemList", data.get("items", [])) or []:
            vid = str(it.get("id") or "")
            if not vid:
                continue
            author = (it.get("author") or {}).get("uniqueId") or "unknown"
            ts = it.get("createTime")
            captured[vid] = Found(
                platform_id=vid, url=f"https://www.tiktok.com/@{author}/video/{vid}",
                title=(it.get("desc") or None), author=author,
                posted_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts))) if ts else None)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(user_agent=UA, viewport={"width": 1920, "height": 1080})
            ctx.add_cookies([{"name": k, "value": v, "domain": ".tiktok.com", "path": "/"}
                             for k, v in cookies.items() if v and k in COOKIE_NAMES])
            page = ctx.new_page()
            page.on("response", on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3000)
            if "login" in page.url or "signup" in page.url:
                raise FetchError("redirected to login — the session cookie expired")
            for _ in range(SCROLLS):
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(2000)
            if not captured and page.locator(
                    '[data-e2e="top-login-button"], [data-e2e="login-button"]').count():
                raise FetchError("login control visible — the session is anonymous (cookie expired)")
        finally:
            browser.close()   # explicit close — zombie chrome gotcha (memory: PID-1 reaper)
    if not captured:
        raise FetchError("collection returned 0 items — scrape failure, not 'nothing new'")
    return list(captured.values())


def list_collection(source: dict) -> list[Found]:
    if source["platform"] != "tiktok":
        raise FetchError(f"collections are implemented for tiktok only, not {source['platform']!r}")
    if not source.get("secret_key"):
        raise FetchError("a collection needs secret_key: the keyring entry holding the session cookie")
    # source_scan_now reaches this from an async MCP handler, on the event-loop
    # thread, where sync_playwright refuses to start. Off the loop it is a
    # plain call (the daemon poller, the CLI).
    from okuro.offloop import call_off_loop

    return call_off_loop(_scrape_tiktok, source["url"], load_cookie(source["secret_key"]))


__all__ = ["list_collection", "load_cookie", "cookiefile_from_keyring"]
