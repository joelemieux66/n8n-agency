"""Responses shared by the OIDC and SAML routers: login-page failure redirect, popup page, safe `next`."""

from __future__ import annotations

import html
import json

from fastapi.responses import HTMLResponse, RedirectResponse

from backend.db import Database

POPUP_MESSAGE_TYPE = "agd-sso"


def safe_next(value: str | None) -> str:
    """A same-site path for the post-login redirect, else "/".

    Refused: no leading slash, a leading `//`, any backslash, any control
    character. Browsers strip tabs and newlines and read `\\` as `/`.
    """
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return "/"
    return value


async def org_by_slug(db: Database, slug: str) -> dict | None:
    rows = await db.fetch("SELECT * FROM orgs WHERE slug = ? AND deleted_at IS NULL", (slug,))
    return dict(rows[0]) if rows else None


def login_fail(code: str, org: str, detail: str = "", *, clear_cookie: str | None = None) -> RedirectResponse:
    q = f"/login?sso_error={code}&org={org}"
    if detail:
        q += f"&sso_detail={html.escape(detail[:120])}"
    resp = RedirectResponse(q, status_code=303)
    if clear_cookie:
        resp.delete_cookie(clear_cookie, path="/")
    return resp


def popup(purpose: str, ok: bool, error: str = "", summary: dict | None = None, detail: str = "",
          *, clear_cookie: str | None = None) -> HTMLResponse:
    """A page the test and step-up popups land on: reports to the opener and closes."""
    msg = {"type": POPUP_MESSAGE_TYPE, "purpose": purpose, "ok": ok, "error": error, "detail": detail,
           "summary": summary or {}}
    # The HTML parser processes script end tags before JavaScript parses JSON strings.
    message_json = json.dumps(msg).replace("<", "\\u003c")
    text = "Signed in. You can close this window." if ok else f"Failed: {error}. {detail}".strip()
    body = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>SSO</title>"
        "<link rel='stylesheet' href='/css/base.css'></head><body style='padding:24px;font-size:14px'>"
        f"<p>{html.escape(text)}</p><script>"
        f"var m = {message_json};"
        "try { if (window.opener) window.opener.postMessage(m, location.origin); } catch (e) {}"
        "setTimeout(function () { window.close(); }, 1200);"
        "</script></body></html>"
    )
    resp = HTMLResponse(body, status_code=200 if ok else 400)
    if clear_cookie:
        resp.delete_cookie(clear_cookie, path="/")
    return resp
