import base64
import difflib
import hashlib
import html
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, StringConstraints
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import catalog, render
from .oidc import PRODUCT, PRODUCTS, Keys, KeysUnavailable, account, https_origin

SESSION = "__Host-docs-session"
STATE = "__Host-docs-challenge"
REGISTRATION = "__Host-docs-registration"
EXPIRED_SIGN_IN = "Return to the document to start sign-in again"
SIGN_OUT = '<form method="post" action="/logout"><button>Sign out</button></form>'
# A Docs session lasts as long as its access token (300 s in production).
# The browser keeps the session handle for a working day so that a lapsed
# session renews silently instead of looking signed out, and so an editor's
# unsaved text can be kept for that same person while they sign in again.
RENEWAL_GRACE = 8 * 3600
# Unsaved text waits this long for the sign-in that will save it...
PENDING_SECONDS = 600
# ...and this long for its author to review it if saving still failed.
RECOVERED_SECONDS = 3600
# The sign-in that would have saved a text was interrupted, so its author can review it.
INTERRUPTED = "interrupted"
READY = "(challenge IS NULL OR reason='" + INTERRUPTED + "')"
# At most this many unsaved texts are kept per person.
RECOVERED_LIMIT = 3
# A reviewer's note waits this long while they sign in again.
NOTE_SECONDS = 3600
# The longest document text, in characters.
BODY_LIMIT = 2_000_000
# Form encoding uses up to six bytes for a letter such as "ä" or "д", so the
# request may be far larger than the text it carries.
DRAFT_BYTES = 12_100_000
# What an unknown browser may send: enough to give a long text back to it.
ANONYMOUS_BYTES = 2_100_000
STYLE = (
    # Onesa Design System 1.0 tokens with the Docs accent.
    ":root{color-scheme:light dark;--bg:#f5f7fa;--fg:#10263e;--muted:#56677b;--card:#fff;"
    "--line:#dae1e9;--field:#6e7d90;--accent:#1d4ed8;--on-accent:#fff;--ok:#1f7a3f;--warn:#a15c00;--code:#eef2f7;--brand-ink:#10263e;--brand-tint:#4a66c4}"
    "@media (prefers-color-scheme:dark){:root{--bg:#0b1523;--fg:#e5edf6;--muted:#b4c4d6;"
    "--card:#14243a;--line:#2a3f5a;--field:#7592ac;--accent:#9bc8ff;--on-accent:#0b1523;--ok:#6fd08f;--warn:#f0b45a;"
    "--code:#0f1d30;--brand-ink:#f3f7fb;--brand-tint:#a9cbff}}"
    "*{box-sizing:border-box}"
    "body{margin:0;background:var(--bg);color:var(--fg);font:1rem/1.6 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}"
    "header{background:var(--card);border-bottom:1px solid var(--line)}"
    "header nav{max-width:72rem;margin:0 auto;padding:.6rem 1.25rem;display:flex;flex-wrap:wrap;align-items:center;gap:.5rem 1.25rem}"
    "header form{margin:0}.tools{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem 1.25rem}"
    # Onesa product lockup: mark + "onesa" + small product name on one baseline.
    # The wordmark grows with text zoom but never past the narrowest phones.
    ".brand{--brand-size:min(1.75rem,10vw);display:inline-flex;align-items:center;gap:calc(var(--brand-size)*.3);"
    "color:var(--fg);text-decoration:none;margin-right:auto;white-space:nowrap}"
    ".brand img{width:calc(var(--brand-size)*.82);height:auto;flex:none}"
    ".brand .wordmark{font:800 var(--brand-size)/1 system-ui,-apple-system,'Segoe UI',Roboto,Arial,sans-serif;"
    "letter-spacing:-.03em;color:var(--brand-ink)}"
    ".brand .wordmark small{display:inline;font-size:.43em;font-weight:400;letter-spacing:0;"
    "color:var(--brand-tint)}"
    # Long file names and emails have no spaces: let them wrap rather than widen the page.
    "main{max-width:72rem;margin:2rem auto 3rem;padding:0 1.25rem;overflow-wrap:break-word}"
    "h1{line-height:1.2;margin:.25rem 0 1rem;font-size:2rem}"
    "h2{line-height:1.3;font-size:1.375rem;margin:2rem 0 .75rem}h3{font-size:1.125rem;margin:1.5rem 0 .5rem}"
    "a{color:var(--accent)}"
    "a:focus-visible,button:focus-visible,input:focus-visible,textarea:focus-visible,summary:focus-visible,"
    "[tabindex]:focus-visible{outline:3px solid var(--accent);outline-offset:2px}"
    # Buttons and one-line fields share a height, so they line up side by side.
    "button,.button,input,select{min-height:2.75rem}"
    "button,.button{display:inline-flex;align-items:center;justify-content:center;font:inherit;line-height:1.2;"
    "padding:.5rem 1rem;border-radius:.5rem;border:1px solid var(--field);background:var(--card);color:var(--fg);cursor:pointer;text-decoration:none}"
    ".primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}"
    ".actions{display:flex;flex-wrap:wrap;gap:.75rem;margin:1.5rem 0}"
    # Form fields need a 3:1 boundary (WCAG 1.4.11), unlike decorative lines.
    "input,textarea{font:inherit;width:100%;margin-top:.25rem;padding:.5rem .75rem;border:1px solid var(--field);"
    "border-radius:.5rem;background:var(--card);color:var(--fg)}"
    "textarea{min-height:12rem;resize:vertical}"
    ".edit textarea{min-height:60vh;font:.9375rem/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}"
    ".skip{position:absolute;left:-999px;top:.5rem;z-index:1;background:var(--card);padding:.5rem 1rem}"
    ".skip-label{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}"
    ".skip:focus{left:1rem}"
    ".notice{border:1px solid var(--line);border-left:4px solid var(--accent);background:var(--card);"
    "border-radius:.5rem;padding:.75rem 1rem;margin:1rem 0;max-width:50rem}"
    ".notice.success{border-left-color:var(--ok)}.notice.warning{border-left-color:var(--warn)}"
    ".notice p{margin:.25rem 0}"
    ".meta{color:var(--muted);font-size:.9375rem;margin:.25rem 0}"
    ".hint{color:var(--muted);font-size:.9375rem}"
    ".files{list-style:none;padding:0}.files li{margin:.5rem 0}"
    ".files small{display:inline;margin-left:.5rem}"
    ".editor{margin-top:2.5rem;padding-top:1.5rem;border-top:1px solid var(--line)}"
    "label{display:block;margin:.75rem 0}"
    "form[role=search]{display:flex;align-items:end;gap:.75rem;margin:1rem 0}"
    "form[role=search] label{flex:1 1 0;min-width:0;margin:0}"
    "pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;background:var(--card);"
    "border:1px solid var(--line);border-radius:.5rem;padding:1rem 1.25rem}"
    "ul.documents{list-style:none;padding:0;margin:.5rem 0 1.5rem;display:grid;gap:.75rem;"
    "grid-template-columns:repeat(auto-fill,minmax(min(100%,21rem),1fr))}"
    "ul.documents li{background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.75rem 1rem;margin:0}"
    "ul.documents a{font-weight:600}"
    "article,li{margin:1rem 0}small{display:block;color:var(--muted)}"
    # Collections, breadcrumbs and the document heading.
    ".chips{display:flex;flex-wrap:wrap;gap:.5rem;margin:0 0 1.5rem;padding:0;list-style:none}"
    ".chips li{margin:0}.chips a{display:inline-block;padding:.3rem .8rem;border:1px solid var(--field);"
    "border-radius:999px;color:var(--fg);text-decoration:none}"
    ".chips a[aria-current]{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}"
    ".chips span{color:inherit;opacity:.85}"
    ".crumbs ol{display:flex;flex-wrap:wrap;gap:.25rem;list-style:none;padding:0;margin:0 0 .5rem;"
    "font-size:.9375rem;color:var(--muted)}.crumbs li{margin:0}"
    ".crumbs li+li::before{content:'/';margin-right:.25rem}"
    ".heading{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;gap:.75rem 1.5rem;"
    "max-width:50rem}"
    ".heading h1{margin-bottom:.25rem}"
    # Flex items size to their longest word, so these must break anywhere.
    ".heading h1,.crumbs li,.people li>span{overflow-wrap:anywhere}"
    # Reading: a comfortable line length, real headings, tables and code.
    ".reading{display:grid;grid-template-columns:minmax(0,50rem);gap:1.5rem;margin:1.5rem 0}"
    "@media (min-width:64rem){.reading.with-toc{grid-template-columns:minmax(0,50rem) 15rem}"
    ".toc{order:2;position:sticky;top:1rem;align-self:start}}"
    ".toc{font-size:.9375rem;border-left:3px solid var(--line);padding-left:1rem}"
    ".toc p{margin:0 0 .25rem;font-weight:600}.toc ol{margin:0;padding-left:1.1rem}.toc li{margin:.25rem 0}"
    ".doc{background:var(--card);border:1px solid var(--line);border-radius:.75rem;padding:1.25rem 1.5rem;min-width:0}"
    "@media (max-width:40rem){.doc{padding:1rem}}"
    ".prose{overflow-wrap:break-word}"
    ".prose>:first-child{margin-top:0}.prose li{margin:.25rem 0}"
    ".prose .checklist{list-style:none;padding-left:.25rem}.prose .checklist .checklist{padding-left:1.5rem}"
    # Wrapped lines start under the text, not under the box.
    ".prose .checklist>li{padding-left:1.4em;text-indent:-1.4em}.prose .checklist>li>*{text-indent:0}"
    ".prose code,.source code{font:.9em ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}"
    ".prose :not(pre)>code{background:var(--code);border-radius:.25rem;padding:.1em .3em}"
    ".prose pre,.source pre{background:var(--code);border:0;white-space:pre-wrap;overflow-wrap:anywhere}"
    ".prose pre.text{background:none;padding:0;font:inherit}"
    ".prose blockquote{margin:1rem 0;padding:.25rem 1rem;border-left:4px solid var(--line);color:var(--muted)}"
    ".prose hr{border:0;border-top:1px solid var(--line);margin:2rem 0}"
    ".table{overflow-x:auto;margin:1rem 0}"
    ".table table{border-collapse:collapse;min-width:100%}"
    ".table th,.table td{border:1px solid var(--line);padding:.4rem .7rem;text-align:left;vertical-align:top}"
    ".table th{background:var(--code)}"
    ".source{margin:0}.source figcaption{color:var(--muted);font-size:.9375rem;margin-bottom:.5rem}"
    ".source pre{margin:0;padding:1rem}"
    ".about{margin-top:2rem}"
    # Sharing and review.
    ".people{list-style:none;padding:0;margin:.5rem 0 1rem;max-width:50rem}.people li{display:grid;align-items:center;"
    "grid-template-columns:minmax(0,1fr) 5.25rem 4.25rem;"
    "gap:.25rem 1rem;padding:.5rem 0;border-bottom:1px solid var(--line);margin:0}"
    ".people.accounts li{grid-template-columns:minmax(0,1fr) auto}"
    ".people form{margin:0;justify-self:end}.link-button{min-height:1.5rem;background:none;border:0;padding:0;color:var(--accent);"
    "text-decoration:underline;cursor:pointer}.share{display:flex;flex-wrap:wrap;align-items:end;gap:.75rem;max-width:50rem}"
    ".share label{flex:1 1 16rem;margin:0}.share .access{flex:0 1 10rem}"
    ".share select{display:block;width:100%;margin-top:.25rem}select{font:inherit;padding:.5rem;border:1px solid var(--field);"
    "border-radius:.5rem;background:var(--card);color:var(--fg)}"
    ".diff{font:.875rem/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;white-space:pre-wrap;"
    "overflow-wrap:anywhere;background:var(--card)}.diff .add{display:block;background:color-mix(in srgb,var(--ok) 14%,transparent)}"
    ".diff .del{display:block;background:color-mix(in srgb,var(--warn) 16%,transparent)}.diff .gap{display:block;color:var(--muted)}"
    # Landing: a short hero, then one icon card per thing people come here to do.
    ".hero{max-width:44rem;margin:1rem 0 2rem}.hero h1{font-size:clamp(2rem,7vw,3rem);margin-bottom:.5rem}"
    ".lede{font-size:1.125rem;color:var(--muted);margin:0}.nw{white-space:nowrap}"
    ".features{list-style:none;padding:0;margin:0 0 2rem;display:grid;gap:1rem;"
    "grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr))}"
    ".features li{margin:0;background:var(--card);border:1px solid var(--line);border-radius:.75rem;padding:1.25rem}"
    ".features svg{display:block;width:2rem;height:2rem;color:var(--accent);margin-bottom:.75rem}"
    ".features h2{font-size:1.125rem;margin:0 0 .25rem}.features p{margin:0;color:var(--muted)}"
)


# Decorative icons from Lucide (lucide.dev, ISC licence), drawn inline so the
# strict content policy needs no image requests.
def icon(paths):
    return (
        '<svg aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + paths + "</svg>"
    )


FEATURES = (
    (icon('<circle cx="11" cy="11" r="8"/><path d="m21 21-4.34-4.34"/>'),
     "Find what you need", "Search every document shared with you."),
    (icon('<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 '
          '1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>'),
     "Read with ease", "Clean pages, with their files to download."),
    (icon('<path d="M13 21h8"/><path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 '
          '4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/>'),
     "Make it better", "Editors save drafts for approval."),
)


# The Onesa product lockup, used wherever Internal Documents shows its brand.
# One accessible name; the parts are hidden so it isn't read twice. The space
# keeps the visible words matching that name (WCAG 2.5.3, label in name).
LOCKUP = (
    '<a class="brand" href="/" aria-label="Onesa Documents">'
    '<img src="/brand/onesa-docs.svg" alt="" width="23" height="23">'
    '<span class="wordmark" aria-hidden="true">onesa <small>documents</small></span></a>'
)


def hash_value(value):
    return hashlib.sha256(value.encode()).hexdigest()


def berlin(moment):
    """Onesa's office time (CET/CEST) without relying on an OS time-zone database."""

    def last_sunday(month):
        day = datetime(moment.year, month, 31, 1, tzinfo=timezone.utc)
        return day - timedelta(days=(day.weekday() + 1) % 7)

    if last_sunday(3) <= moment < last_sunday(10):
        return moment + timedelta(hours=2), "CEST"
    return moment + timedelta(hours=1), "CET"


def parse_time(value):
    try:
        moment = datetime.fromisoformat(value.strip())
    except (AttributeError, TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def when(value, *, with_time=False):
    """A date staff can read at a glance, e.g. 18 Nov 2026, 15:40 CET."""
    moment = parse_time(value)
    if moment is None:
        return value if isinstance(value, str) else ""
    if len(value.strip()) <= 10:
        return f"{moment.day} {moment:%b %Y}"
    local, zone = berlin(moment.astimezone(timezone.utc))
    text = f"{local.day} {local:%b %Y}"
    return text + f", {local:%H:%M} {zone}" if with_time else text


def file_size(size):
    if not isinstance(size, int):
        return ""
    if size < 1024:
        return f"{size} bytes"
    value = float(size)
    for unit in ("KB", "MB", "GB"):
        value /= 1024
        if value < 1024 or unit == "GB":
            return (f"{value:.1f}" if value < 10 else f"{value:.0f}") + " " + unit
    return ""


def file_type(name):
    stem, dot, extension = name.rpartition(".")
    return extension.upper() if dot and stem and 0 < len(extension) <= 5 else "File"


COLLECTION_NAMES = {"hr": "HR", "it": "IT"}


def collection_name(slug):
    return COLLECTION_NAMES.get(slug, slug.replace("-", " ").capitalize())


def product_name(record):
    """Keep imported metadata intact while grouping historical names together."""
    name = record["product"]
    return "Onesa AI" if name in ("Onesa AI Platform", "AI Platform") else name


def shelf(record):
    """Collection, product and discipline in plain words."""
    discipline = record["discipline"]
    return " · ".join(
        part for part in (
            collection_name(record["collection"]),
            product_name(record),
            discipline[:1].upper() + discipline[1:],
        ) if part
    )


def person(author, uid, known=None):
    """A readable name: you, a colleague who has signed in, or an imported author."""
    if author == uid:
        return "you"
    if known and author in known:
        return known[author]
    try:
        UUID(author)
    except (TypeError, ValueError, AttributeError):
        # Imported documents carry their original author's name.
        return author
    return "Onesa user " + author[:8]


def version_label(revision, revisions):
    """What to call a published revision.

    Imported documents keep their original revision name. A revision edited
    here only has a random ID, so it is numbered in the order of publication.
    """
    try:
        UUID(revision)
    except (TypeError, ValueError, AttributeError):
        return "Revision " + str(revision)
    start = datetime.min.replace(tzinfo=timezone.utc)
    # The list is newest first; keep that order for equal or unknown times.
    ordered = sorted(reversed(revisions), key=lambda item: parse_time(item["published"]) or start)
    for number, item in enumerate(ordered, 1):
        if item["id"] == revision:
            return "Version " + str(number)
    return "Latest version"


# Single pages that sign-in may return to. The recovery page keeps an
# editor's unsaved text for an hour, far longer than a 5-minute session.
RETURN_PAGES = ("/", "/drafts/recovered", "/review")
# Signed-in page areas besides bookmarks: the draft editor, one draft under
# review and an attached file.
RETURN_AREAS = ("/docs/", "/edit/", "/review/", "/files/")


def safe_destination(value):
    try:
        u = urlsplit(value)
    except ValueError as exc:
        raise HTTPException(400, "Invalid document return address") from exc
    if (
        u.scheme
        or u.netloc
        or value.startswith("//")
        or not value.startswith("/")
        or any(c in value for c in ("\\", "\r", "\n", "#"))
        or "%" in u.path
        or (u.path not in RETURN_PAGES and not u.path.startswith(RETURN_AREAS))
        or len(value) > 4096
    ):
        raise HTTPException(400, "Invalid document return address")
    return value


class Draft(BaseModel):
    base_revision: str = Field(min_length=1, max_length=256)
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
    body: str = Field(max_length=BODY_LIMIT)


class HeadRequests:
    """Answer HEAD like GET, without the body, for pages and probes.

    Sign-in and registration steps are left out: they start or use up one-time
    state, which a link checker must not do.
    """

    EXCLUDED = ("/sign-in", "/callback", "/register", "/registration/return")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "HEAD" or scope["path"] in self.EXCLUDED:
            return await self.app(scope, receive, send)

        async def headers_only(message):
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app({**scope, "method": "GET"}, receive, headers_only)


def create(settings=None, *, keys=None, exchange=None, clock=time.time):
    cfg = os.environ if settings is None else settings
    issuer = https_origin(cfg["DOCS_ISSUER"]) + "/"
    origin = https_origin(cfg["DOCS_ORIGIN"])
    auth0_logout_enabled = cfg.get("DOCS_AUTH0_LOGOUT_ENABLED") == "true"
    # The production issuer is Auth0, not the Onesa registration UI.
    default_account_origin = "https://account.onesa.eu" if issuer == "https://auth.onesa.eu/" else issuer
    account_origin = https_origin(cfg.get("DOCS_ACCOUNT_ORIGIN", default_account_origin))
    if account_origin == origin:
        raise ValueError("Internal Documents and the Identity account service require distinct origins")
    if urlsplit(origin).hostname.rstrip(".").lower() == "docs.onesa.eu":
        raise ValueError("docs.onesa.eu is reserved for public documents")
    if urlsplit(origin).hostname.rstrip(".").lower() == "docs.engineering.onesa.eu":
        raise ValueError("The legacy engineering hostname is retired")
    # An unset or mistyped environment must not silently disable production
    # origin/issuer restrictions. Only explicit staging enables nonproduction URLs.
    environment = cfg.get("DOCS_ENVIRONMENT", "production")
    if environment not in ("production", "staging"):
        raise ValueError("DOCS_ENVIRONMENT must be production or staging")
    if environment == "production" and (
        origin != "https://docs.internal.onesa.eu" or issuer != "https://auth.onesa.eu/"
    ):
        raise ValueError(
            "Production Internal Documents requires the dedicated internal origin and Onesa Identity issuer"
        )
    if environment == "staging" and urlsplit(origin).hostname.rstrip(".").lower() == "docs.internal.onesa.eu":
        raise ValueError(
            "Staging Internal Documents must use a separate nonproduction hostname"
        )
    if environment == "staging" and any(
        urlsplit(endpoint).hostname.rstrip(".").lower()
        in {"auth.onesa.eu", "account.onesa.eu", "onesa.eu.auth0.com"}
        for endpoint in (issuer, account_origin)
    ):
        raise ValueError("Staging Internal Documents requires nonproduction Identity hosts")

    def page(title, body, *, signed_in=False, admin=False):
        links = '<a href="/help">Help</a>'
        if admin:
            links += '<a href="/review">Review drafts</a>'
        if signed_in:
            links += '<a href="' + html.escape(account_origin + "/account", quote=True) + '">Your account</a>'
        if admin and environment == "production":
            links += '<a href="https://portal.onesa.eu/admin">Portal Admin</a>'
        tools = '<div class="tools">' + links + (SIGN_OUT if signed_in else "") + "</div>"
        heading = title if title == "Internal Documents" else title + " · Internal Documents"
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<link rel="icon" href="/brand/onesa-docs.svg"><title>'
            + html.escape(heading)
            + "</title><style>" + STYLE + "</style>"
            '<a class="skip" href="#main">Skip to content</a>'
            '<header><nav aria-label="Internal Documents">' + LOCKUP
            + tools
            + '</nav></header><main id="main">'
            + body
            + "</main></html>"
        )

    def sign_in_address(destination="/", *, prompt=""):
        query = {"prompt": prompt} if prompt else {}
        if destination and destination != "/":
            query["next"] = destination
        return "/sign-in" + ("?" + urlencode(query) if query else "")

    def return_address(request):
        """Where this visitor was heading, if sign-in may return there."""
        known = getattr(request.state, "return_to", "")
        if not known and request.method == "GET":
            known = request.url.path + ("?" + request.url.query if request.url.query else "")
        try:
            return safe_destination(known)
        except HTTPException:
            return "/"

    def problem_page(request, status, detail, headers=None):
        """Explain an error to a browser visitor instead of returning raw JSON."""
        signed_in = bool(request.cookies.get(SESSION))
        actions = '<a class="button" href="/">Go to Internal Documents</a>'
        hint = ""
        if status == 404 and detail == "Document unavailable":
            title = "Document unavailable"
            message = (
                "This document doesn't exist, or your Onesa account doesn't have access to it. "
                "Ask the document owner to share it with you."
            )
            if signed_in:
                hint = "<p>Signed in with a different Onesa account? Sign out, then sign in again.</p>"
        elif status == 404 and detail == "Attachment unavailable":
            title = "File unavailable"
            message = (
                "This file was removed or replaced, or your Onesa account doesn't have access to it. "
                "Open the document again to find its current files."
            )
        elif status == 404:
            title, message = "Page not found", "This address is not an Internal Documents page."
        elif status == 400 and detail == EXPIRED_SIGN_IN:
            title = "Sign-in expired"
            message = "This sign-in attempt expired or was already used. Start again to continue."
            if not signed_in:
                actions = (
                    '<a class="button primary" href="'
                    + html.escape(sign_in_address(return_address(request)), quote=True) + '">Sign in again</a>' + actions
                )
        elif status == 401:
            title, message = "Sign in to Internal Documents", "Sign in to continue."
            actions = (
                '<a class="button primary" href="'
                + html.escape(sign_in_address(return_address(request)), quote=True) + '">Sign in</a>'
            )
        elif status == 403 and detail == "Product access required":
            title = "Internal Documents access requires approval"
            message = (
                "Your Onesa account doesn't have Internal Documents access yet. If you requested "
                "access, wait for your Onesa administrator to review it."
            )
            # Home would only show this page again; offer to switch accounts.
            actions = (
                '<a class="button" href="'
                + html.escape(sign_in_address(return_address(request), prompt="login"), quote=True)
                + '">Use a different account</a>' + (SIGN_OUT if signed_in else "")
            )
        elif status == 403 and detail == "Administrator required":
            title, message = "Reviewing not available", "Only Onesa administrators review drafts."
        elif status == 403 and detail == "Document editor required":
            title, message = "Editing not available", "You can read this document, but your account can't edit it."
        elif status == 403:
            title, message = "Request blocked", "Return to Internal Documents and try again."
        elif status == 413:
            title = "Draft too large"
            message = (
                "Nothing was saved. Use your browser's Back button to return to your text, "
                "shorten it and save again."
            )
        elif status in (400, 422):
            title = "Request not accepted"
            message = (
                detail + "."
                if isinstance(detail, str) and detail and detail != "Bad Request"
                else "Check the address and try again."
            )
        elif status >= 500:
            title, message = "Internal Documents is temporarily unavailable", "Try again in a few minutes."
        else:
            title, message = "Something went wrong", "Return to Internal Documents and try again."
        response = page(
            title,
            "<h1>" + html.escape(title) + "</h1><p>" + html.escape(message) + "</p>" + hint
            + '<div class="actions">' + actions + "</div>",
            # The approval page already offers sign-out in its body.
            signed_in=signed_in and detail != "Product access required",
        )
        response.status_code = status
        if headers:
            response.headers.update(headers)
        return response

    audience = cfg["DOCS_AUDIENCE"]
    client = cfg["DOCS_CLIENT_ID"]
    secret_path = cfg.get("DOCS_CLIENT_SECRET_FILE")
    if secret_path is not None:
        if "DOCS_CLIENT_SECRET" in cfg:
            raise ValueError("Configure exactly one Docs client secret source")
        secret = Path(secret_path).read_text(encoding="utf-8").rstrip("\r\n")
    else:
        secret = cfg["DOCS_CLIENT_SECRET"]
    if not all([audience, client, secret]) or audience == client:
        raise ValueError(
            "Configure a distinct Docs API audience and confidential web client"
        )
    directory = Path(cfg["DOCS_DATA"]).resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # DOCS_DATA can be an existing mounted volume; mkdir(mode=...) does not
    # tighten its permissions when it already exists. This directory holds
    # access tokens, ACLs, drafts and issuer signing-key cache files.
    try:
        os.chmod(directory, 0o700)
        if directory.stat().st_mode & 0o077:
            raise OSError("private directory remains accessible to group/other")
    except OSError as exc:
        raise RuntimeError("Cannot secure private Documents data directory") from exc
    database = directory / "documents.sqlite"
    if database.is_symlink():
        raise RuntimeError("Private Documents database must not be a symlink")
    # The private mount may disappear across a production restart. Never
    # silently bootstrap a replacement empty catalog on the container disk:
    # an empty store could look healthy while documents and ACLs are gone.
    if environment == "production":
        if not database.is_file() or database.stat().st_size == 0:
            raise RuntimeError("Production Documents store missing; restore the private volume")
        try:
            with catalog.connection(database) as db:
                existing = {
                    row[0] for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if not {
                    "documents", "revisions", "grants",
                    "objects", "attachments", "imports",
                }.issubset(existing):
                    raise RuntimeError("Production Documents schema missing; restore the private volume")
        except sqlite3.Error as exc:
            raise RuntimeError("Production Documents store invalid; restore the private volume") from exc
    catalog.initialize(database)
    # Also restrict an existing database file. The containing directory is
    # private, but file mode is defense in depth for backups and mount changes.
    try:
        os.chmod(database, 0o600)
        if database.stat().st_mode & 0o077:
            raise OSError("private database remains accessible to group/other")
    except OSError as exc:
        raise RuntimeError("Cannot secure private Documents database") from exc
    keys = keys or Keys(issuer, directory, clock=clock)
    with catalog.connection(database) as db:
        db.executescript("""CREATE TABLE IF NOT EXISTS challenges(
            state TEXT PRIMARY KEY,binding TEXT NOT NULL,verifier TEXT NOT NULL, nonce TEXT NOT NULL,
            destination TEXT NOT NULL,expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS registration_returns(
                binding TEXT PRIMARY KEY,destination TEXT NOT NULL,expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,access_token TEXT NOT NULL,expires INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS pending_drafts(
                id TEXT PRIMARY KEY,challenge TEXT UNIQUE,principal TEXT NOT NULL,document TEXT NOT NULL,
                base_revision TEXT NOT NULL,title TEXT NOT NULL,body TEXT NOT NULL,reason TEXT NOT NULL,
                created INTEGER NOT NULL,expires INTEGER NOT NULL);""")
        try:
            catalog.verify_schema(db)
        except sqlite3.DatabaseError as exc:
            raise RuntimeError("Private Documents schema invalid; restore the private volume") from exc
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(HeadRequests)
    # form-action also governs where a form's redirects may go. Signing out
    # continues to the provider, and saving after a lapsed session continues
    # through Onesa sign-in, so both Identity hosts must be allowed targets.
    form_targets = " ".join(dict.fromkeys(("'self'", issuer.rstrip("/"), account_origin)))
    policy = (
        "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action "
        + form_targets
        + "; base-uri 'none'; frame-ancestors 'none'"
    )

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers.update(
            {
                # no-transform keeps edge features from rewriting private pages.
                "Cache-Control": "private, no-store, no-transform",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "same-origin",
                "Content-Security-Policy": policy,
                # The service is only reachable through its HTTPS origin.
                "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
                # Even the signed-out overview is an intranet page.
                "X-Robots-Tag": "noindex, nofollow",
            }
        )
        return response

    def wants_html(request):
        path = request.url.path
        return (
            not path.startswith("/api/")
            and path not in ("/healthz", "/readyz")
            and "text/html" in request.headers.get("accept", "").lower()
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_problem(request, exc):
        # API clients, health probes and non-browser callers keep JSON errors.
        if not wants_html(request):
            return await http_exception_handler(request, exc)
        return problem_page(request, exc.status_code, exc.detail, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        if not wants_html(request):
            return await request_validation_exception_handler(request, exc)
        return problem_page(request, 422, None)

    def identity(request):
        auth = request.headers.get("authorization", "")
        token = None
        if auth:
            scheme, separator, credential = auth.partition(" ")
            if not separator or scheme.casefold() != "bearer" or not credential.strip():
                raise HTTPException(401, "Bearer token required")
            token = credential.strip()
        else:
            with catalog.connection(database) as db:
                s = db.execute(
                    "SELECT access_token FROM sessions WHERE id=? AND expires>?",
                    (hash_value(request.cookies.get(SESSION, "")), clock()),
                ).fetchone()
                if s:
                    token = s[0]
        if not token:
            raise HTTPException(401, "Sign in to Internal Documents")
        try:
            claims = keys.verify(token, audience)
            request.state.engineering_only = engineering_only(claims)
            request.state.docs_roles = claims.get("https://onesa.eu/claims/roles", [])
            return account(claims)
        except jwt.PyJWTError:
            raise HTTPException(401, "Session expired or invalid")
        except PermissionError:
            raise HTTPException(403, "Product access required")
        except KeysUnavailable:
            raise HTTPException(503, "Signing keys temporarily unavailable")

    def engineering_only(claims):
        products = claims.get(PRODUCTS)
        return PRODUCT not in products if isinstance(products, list) else True

    def lapsed_identity(request):
        """Who held this browser's recently lapsed session, if anyone.

        Identifies the author of unsaved text only. It never authorizes a read
        or a write: saving still waits for a fresh sign-in by the same person.
        """
        handle = request.cookies.get(SESSION)
        if not handle:
            return None
        with catalog.connection(database) as db:
            row = db.execute(
                "SELECT access_token FROM sessions WHERE id=? AND expires>?",
                (hash_value(handle), clock() - RENEWAL_GRACE),
            ).fetchone()
        if not row:
            return None
        try:
            claims = keys.verify(row[0], audience, allow_expired=True)
            return account(claims), claims
        except (jwt.PyJWTError, PermissionError, KeysUnavailable):
            return None

    def web_identity(request):
        try:
            return identity(request)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            target = request.url.path + (
                "?" + request.url.query if request.url.query else ""
            )
            return RedirectResponse(
                "/sign-in?" + urlencode({"next": safe_destination(target)}), 303
            )

    @app.get("/brand/onesa-docs.svg")
    def icon():
        return Response(
            Path(__file__).with_name("onesa-docs.svg").read_bytes(),
            media_type="image/svg+xml",
        )

    @app.get("/healthz")
    def health():
        return {"service": "internal-documents"}

    @app.get("/readyz")
    def readiness():
        # Liveness must stay independent from the private store. Readiness,
        # however, must fail if a persistent volume disappears or SQLite is
        # unavailable; never let SQLite silently create an empty replacement.
        if database.is_symlink() or not database.is_file():
            raise HTTPException(503, "Document store unavailable")
        try:
            with catalog.connection(database, timeout=1) as db:
                catalog.verify_schema(db)
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
        except sqlite3.Error:
            raise HTTPException(503, "Document store unavailable")
        return {"service": "internal-documents", "ready": True}

    @app.get("/register")
    def register(audience: str = "user", next: str = "/"):
        if audience not in ("user", "admin"):
            raise HTTPException(400, "Choose user or administrator registration")
        target = safe_destination(next)
        binding = secrets.token_urlsafe(32)
        with catalog.connection(database) as db:
            db.execute("DELETE FROM registration_returns WHERE expires<=?", (clock(),))
            db.execute("INSERT INTO registration_returns VALUES(?,?,?)",
                       (hash_value(binding), target, clock() + 3600))
        response = RedirectResponse(account_origin + "/register?" + urlencode({
            "audience": audience, "product": "internal-documents", "platform": "web",
        }), 303)
        response.set_cookie(REGISTRATION, binding, secure=True, httponly=True, samesite="lax", max_age=3600)
        return response

    @app.get("/registration/return")
    def registration_return(request: Request):
        with catalog.connection(database) as db:
            row = db.execute(
                "DELETE FROM registration_returns WHERE binding=? AND expires>? RETURNING destination",
                (hash_value(request.cookies.get(REGISTRATION, "")), clock()),
            ).fetchone()
        if row:
            response = begin_sign_in(request, row["destination"], reuse_session=True)
        else:
            response = RedirectResponse("/sign-in?" + urlencode({"next": "/"}), 303)
        response.delete_cookie(REGISTRATION, secure=True, httponly=True, samesite="lax")
        return response

    @app.get("/sign-in")
    def sign_in(request: Request, next: str = "/", prompt: str = ""):
        # prompt=login asks for credentials again, so signing back in after
        # signing out never silently reuses the previous person's session.
        if prompt not in ("", "login"):
            raise HTTPException(400, "Unsupported sign-in option")
        return begin_sign_in(request, next, prompt=prompt)

    def signing_in(db, binding):
        """Whether this browser still has a sign-in under way, such as in another tab."""
        return bool(binding) and db.execute(
            "SELECT 1 FROM challenges WHERE binding=? AND expires>? LIMIT 1", (hash_value(binding), clock()),
        ).fetchone() is not None

    def begin_sign_in(request, destination, *, reuse_session=False, prompt="", pending=None):
        target = safe_destination(destination)
        state, binding, verifier, nonce = [secrets.token_urlsafe(36) for _ in range(4)]
        with catalog.connection(database) as db:
            db.execute("DELETE FROM challenges WHERE expires<=?", (clock(),))
            # Keep lapsed sessions for the renewal grace period only.
            db.execute("DELETE FROM sessions WHERE expires<=?", (clock() - RENEWAL_GRACE,))
            db.execute("DELETE FROM pending_drafts WHERE expires<=?", (clock(),))
            db.execute("DELETE FROM review_notes WHERE expires<=?", (clock(),))
            # Tabs that sign in at the same time share the browser's binding.
            # Every attempt still has its own state, which works only once.
            if signing_in(db, request.cookies.get(STATE, "")):
                binding = request.cookies[STATE]
            db.execute(
                "INSERT INTO challenges VALUES(?,?,?,?,?,?)",
                (
                    hash_value(state),
                    hash_value(binding),
                    verifier,
                    nonce,
                    target,
                    clock() + 600,
                ),
            )
            if pending:
                # Bound storage: keep only this person's newest unsaved texts.
                db.execute(
                    """DELETE FROM pending_drafts WHERE principal=? AND id NOT IN (
                       SELECT id FROM pending_drafts WHERE principal=?
                       ORDER BY created DESC LIMIT ?)""",
                    (pending["principal"], pending["principal"], RECOVERED_LIMIT - 1),
                )
                db.execute(
                    "INSERT INTO pending_drafts VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(uuid4()), hash_value(state), pending["principal"], pending["document"],
                        pending["base_revision"], pending["title"], pending["body"], "sign-in",
                        clock(), clock() + PENDING_SECONDS,
                    ),
                )
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        parameters = {
            "client_id": client,
            "response_type": "code",
            "redirect_uri": origin + "/callback",
            "scope": "openid profile email",
            "audience": audience,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if reuse_session:
            parameters["prompt"] = "none"
        elif prompt:
            parameters["prompt"] = prompt
        url = issuer + "authorize?" + urlencode(parameters)
        response = RedirectResponse(url, 303)
        response.set_cookie(
            STATE, binding, secure=True, httponly=True, samesite="lax", max_age=600
        )
        return response

    def get_tokens(code, verifier):
        data = {
            "grant_type": "authorization_code",
            "client_id": client,
            "client_secret": secret,
            "redirect_uri": origin + "/callback",
            "code": code,
            "code_verifier": verifier,
        }
        res = httpx.post(
            issuer + "oauth/token", data=data, timeout=8, follow_redirects=False
        )
        res.raise_for_status()
        return res.json()

    @app.get("/callback")
    def callback(
        request: Request,
        state: str,
        code: str = "",
        error: str = "",
        error_description: str = "",
    ):
        with catalog.connection(database) as db:
            tx = db.execute(
                "DELETE FROM challenges WHERE state=? AND binding=? AND expires>? RETURNING *",
                (
                    hash_value(state),
                    hash_value(request.cookies.get(STATE, "")),
                    clock(),
                ),
            ).fetchone()
            if not tx:
                # The same browser's expired attempt still knows where it was going.
                late = db.execute(
                    "SELECT destination FROM challenges WHERE state=? AND binding=?",
                    (hash_value(state), hash_value(request.cookies.get(STATE, ""))),
                ).fetchone()
                request.state.return_to = late["destination"] if late else "/"
            others = signing_in(db, request.cookies.get(STATE, ""))
        if not tx:
            raise HTTPException(400, EXPIRED_SIGN_IN)

        def finish_attempt(response):
            # Another tab may still be signing in with the same binding.
            if not others:
                response.delete_cookie(STATE, secure=True, httponly=True, samesite="lax")

        retry = (
            '<div class="actions"><a class="button primary" href="/sign-in?'
            + html.escape(urlencode({"next": tx["destination"]}))
            + '">Try again</a><a class="button" href="'
            + html.escape(sign_in_address(tx["destination"], prompt="login"), quote=True)
            + '">Use a different account</a>'
            + '<a class="button" href="/register?' + html.escape(urlencode({"next": tx["destination"]}))
            + '">Sign up</a><a class="button" href="/register?'
            + html.escape(urlencode({"audience": "admin", "next": tx["destination"]}))
            + '">Request administrator access</a></div>'
        )

        def sign_in_problem(title, message, status):
            result = page(title, f"<h1>{title}</h1><p>{message}</p>" + retry)
            result.status_code = status
            finish_attempt(result)
            return result

        def approval_required():
            return sign_in_problem(
                "Internal Documents access requires approval",
                "If you requested access, wait for your Onesa administrator to review it. "
                "If your access is already approved, try signing in again. "
                "If you have another Onesa account, sign in with that one.",
                403,
            )

        if error or not code:
            if (
                error == "access_denied"
                and error_description == "Onesa access is unavailable for this application."
            ):
                return approval_required()
            if error in ("login_required", "interaction_required", "consent_required"):
                return sign_in_problem(
                    "Sign in to Internal Documents",
                    "Sign in to continue to your original destination.",
                    200,
                )
            return sign_in_problem("Sign-in interrupted", "Sign-in could not finish.", 200)

        try:
            tokens = (exchange or get_tokens)(code, tx["verifier"])
            # Treat malformed upstream JSON exactly like an unavailable token
            # response. A non-object (or non-string token fields) previously
            # raised TypeError here and escaped the outage response as HTTP 500.
            if (
                not isinstance(tokens, dict)
                or not isinstance(tokens.get("id_token"), str)
                or not tokens["id_token"]
                or not isinstance(tokens.get("access_token"), str)
                or not tokens["access_token"]
            ):
                raise ValueError("Invalid OIDC token response")
            profile = keys.verify(tokens["id_token"], client)
            access = keys.verify(tokens["access_token"], audience)
            if (
                profile.get("nonce") != tx["nonce"]
                or profile["sub"] != access["sub"]
                or profile.get("azp", client) != client
            ):
                raise jwt.InvalidTokenError("OIDC response mismatch")
            if (
                isinstance(profile["aud"], list)
                and len(profile["aud"]) > 1
                and profile.get("azp") != client
            ):
                raise jwt.InvalidTokenError("OIDC authorized party missing")
            uid = account(access)
        except PermissionError:
            return approval_required()
        except (KeyError, ValueError, httpx.HTTPError, jwt.PyJWTError, KeysUnavailable):
            return sign_in_problem("Retry sign-in", "Sign-in could not finish.", 503)
        session = secrets.token_urlsafe(48)
        name = profile.get("name") if isinstance(profile.get("name"), str) else ""
        email = profile.get("email") if isinstance(profile.get("email"), str) else ""
        # Only a verified address can be used to share documents.
        email = email.strip().lower()[:320] if profile.get("email_verified") is True else ""
        name = "" if name.strip().lower() == email else name.strip()[:200]
        roles = access.get("https://onesa.eu/claims/roles", [])
        admin = isinstance(roles, list) and any(r in ("admin", "administrator") for r in roles)
        with catalog.connection(database) as db:
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (hash_value(session), tokens["access_token"], access["exp"]),
            )
            catalog.remember_person(db, uid, name, email, admin, editor_role(roles))
            # Text whose own sign-in was interrupted is now safe to show to its
            # author. If that sign-in still finishes, it is saved as usual.
            db.execute(
                "UPDATE pending_drafts SET reason=?,expires=? "
                "WHERE principal=? AND challenge IS NOT NULL AND challenge<>? AND reason='sign-in' AND expires>?",
                (INTERRUPTED, clock() + RECOVERED_SECONDS, uid, hash_value(state), clock()),
            )
            pending = db.execute(
                "SELECT * FROM pending_drafts WHERE challenge=? AND expires>?",
                (hash_value(state), clock()),
            ).fetchone()
        destination = tx["destination"]
        if pending:
            destination = finish_pending_draft(pending, uid, access) or destination
        result = RedirectResponse(destination, 303)
        finish_attempt(result)
        # The server enforces the token's own expiry. The browser keeps the
        # handle longer so a lapsed session renews instead of looking signed out.
        result.set_cookie(
            SESSION,
            session,
            secure=True,
            httponly=True,
            samesite="lax",
            max_age=RENEWAL_GRACE,
        )
        return result

    def finish_pending_draft(pending, uid, access):
        """Save the text an editor submitted just before their session lapsed.

        Returns where to send them, or None to continue to the sign-in target.
        """
        with catalog.connection(database) as db:
            if pending["principal"] != uid:
                # Someone else signed in on this browser: never show them the text.
                db.execute("DELETE FROM pending_drafts WHERE id=?", (pending["id"],))
                return None
        payload = Draft(
            base_revision=pending["base_revision"], title=pending["title"], body=pending["body"],
        )
        try:
            _, rec = save_draft(
                uid, access.get("https://onesa.eu/claims/roles", []), engineering_only(access),
                pending["document"], payload,
            )
        except HTTPException as failure:
            reason = {409: "conflict", 403: "forbidden"}.get(failure.status_code, "unavailable")
            with catalog.connection(database) as db:
                db.execute(
                    "UPDATE pending_drafts SET challenge=NULL,reason=?,expires=? WHERE id=?",
                    (reason, clock() + RECOVERED_SECONDS, pending["id"]),
                )
            return "/drafts/recovered"
        return rec["bookmark"] + "?draft=saved"

    def api_record(record):
        """The API keeps its published shape; pages use these two extra details."""
        return {
            key: [api_record(item) for item in value] if key == "revisions" else value
            for key, value in record.items() if key not in ("published", "format_source")
        }

    def bounded_search_query(query):
        if len(query) > 256:
            raise HTTPException(422, "Search query too long")
        return query

    @app.get("/api/documents")
    def find(request: Request, q: str = ""):
        uid = identity(request)
        q = bounded_search_query(q)
        with catalog.connection(database) as db:
            return [api_record(row) for row in catalog.search(db, uid, q, request.state.engineering_only)]

    def load_doc(request, uid, k, bookmark=False):
        with catalog.connection(database) as db:
            db.execute("BEGIN")
            result = catalog.document(
                db, uid, k, bookmark, request.state.engineering_only
            )
        if not result:
            raise HTTPException(404, "Document unavailable")
        return result

    @app.get("/api/documents/{key}")
    def metadata(request: Request, key: str):
        return api_record(load_doc(request, identity(request), key))

    @app.get("/api/documents/{key}/revisions")
    def revisions(request: Request, key: str):
        return api_record(load_doc(request, identity(request), key))["revisions"]

    @app.get("/api/attachments/{key}")
    def attachment(request: Request, key: str):
        return attached_file(request, identity(request), key)

    @app.get("/files/{key}")
    def file_page(request: Request, key: str):
        # Links on a page renew a lapsed sign-in first; the API answers 401.
        uid = web_identity(request)
        return uid if isinstance(uid, Response) else attached_file(request, uid, key)

    def attached_file(request, uid, key):
        with catalog.connection(database) as db:
            row = catalog.attachment(db, uid, key, request.state.engineering_only)
        if not row:
            raise HTTPException(404, "Attachment unavailable")
        return Response(
            row["bytes"],
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(row["name"], safe="")
            },
        )

    def editor_role(roles):
        return isinstance(roles, list) and any(r in ("editor", "admin", "administrator") for r in roles)

    def may_edit(request):
        return editor_role(request.state.docs_roles)

    def is_admin(request):
        roles = getattr(request.state, "docs_roles", None)
        return isinstance(roles, list) and any(role in ("admin", "administrator") for role in roles)

    def save_draft(uid, roles, only_engineering, key, payload):
        """Store a draft for review. Returns its revision ID and the document."""
        with catalog.connection(database) as db:
            db.execute("BEGIN IMMEDIATE")
            rec = catalog.document(db, uid, key, engineering_only=only_engineering)
            if not rec:
                raise HTTPException(404, "Document unavailable")
            if rec["permission"] != "edit" or not editor_role(roles):
                raise HTTPException(403, "Document editor required")
            if rec["revision"] != payload.base_revision:
                raise HTTPException(409, "Published revision changed")
            rid = str(uuid4())
            db.execute(
                """INSERT INTO revisions VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),?,?,?,0)""",
                (key, rid, uid, payload.title, payload.body, ""),
            )
            # A saved draft supersedes any unsaved copy of the same document.
            db.execute("DELETE FROM pending_drafts WHERE principal=? AND document=?", (uid, key))
            return rid, rec

    def store_draft(request, key, payload):
        if (
            not request.headers.get("authorization")
            and request.headers.get("origin") != origin
        ):
            raise HTTPException(403, "Invalid Origin")
        uid = identity(request)
        rid, _ = save_draft(
            uid, request.state.docs_roles, request.state.engineering_only, key, payload
        )
        return {"id": rid, "document": key, "approved": False}

    def text_fields(title, body, *, editable, hint=""):
        state = "" if editable else " readonly"
        described = ' aria-describedby="body-hint"' if hint else ""
        return (
            '<label>Title <input name="title" required maxlength="512"' + state + ' value="'
            + html.escape(title, quote=True)
            + '"></label><label>Document text <textarea name="body" rows="16"' + state + described + ">"
            + html.escape(body)
            + "</textarea></label>"
            + ('<p class="hint" id="body-hint">' + html.escape(hint) + "</p>" if hint else "")
        )

    def draft_form(key, base_revision, title, body, button="Save draft"):
        return (
            '<form method="post" action="/edit/' + quote(key, safe="") + '">'
            '<input type="hidden" name="base_revision" value="'
            + html.escape(base_revision, quote=True) + '">'
            + text_fields(title, body, editable=True)
            + '<button class="primary">' + html.escape(button) + "</button></form>"
        )

    def unsaved_view(key, draft, reason, current=None, level="h1"):
        """Explain why text was not saved and give it back. Never drop it."""
        title, body, base = draft["title"], draft["body"], draft["base_revision"]
        if reason == "conflict" and current:
            heading = "This document changed while you were editing"
            latest = (
                '<a target="_blank" rel="noopener" href="' + html.escape(current["bookmark"], quote=True)
                + '">Open the latest version in a new tab</a>'
            )
            content = (
                "<p>Someone published a newer version, so your draft wasn't saved. Your text is below.</p>"
                "<p>" + latest + ", compare it with your text, then save your text as a draft of the latest version.</p>"
                + draft_form(key, current["revision"], title, body, "Save as a draft of the latest version")
                + "<details><summary>Latest published text</summary><pre>"
                + html.escape(current["body"]) + "</pre></details>"
            )
        elif reason == "resume":
            heading = "Your draft hasn't been saved yet"
            content = (
                "<p>Internal Documents kept your text when saving didn't finish. "
                "Review it, then select <strong>Save draft</strong>.</p>"
                + draft_form(key, base, title, body)
            )
        elif reason == "sign-in":
            heading = "Sign in again to save your draft"
            content = (
                "<p>Your sign-in ended before your draft was saved. Your text is still on this page.</p>"
                '<ol><li><a target="_blank" rel="noopener" href="/sign-in">Sign in in a new tab</a>.</li>'
                "<li>Come back to this tab and select <strong>Save draft</strong>.</li></ol>"
                + draft_form(key, base, title, body)
            )
        elif reason == "outage":
            heading = "Your draft hasn't been saved yet"
            content = (
                "<p>Internal Documents can't confirm your sign-in right now. Your text is below. "
                "Wait a minute, then select <strong>Save draft</strong> again.</p>"
                + draft_form(key, base, title, body)
            )
        elif reason in ("no-title", "long-title", "too-long"):
            heading = {
                "no-title": "Add a title to save your draft",
                "long-title": "Shorten the title to save your draft",
                "too-long": "Shorten the text to save your draft",
            }[reason]
            detail = {
                "no-title": "A document needs a title.",
                "long-title": "A title can have up to 512 characters.",
                "too-long": f"A document can have up to {BODY_LIMIT:,} characters. This text has {len(body):,}.",
            }[reason]
            content = "<p>" + detail + " Your text is below and hasn't been saved yet.</p>" + draft_form(key, base, title, body)
        elif reason == "forbidden":
            heading = "You can no longer edit this document"
            content = (
                "<p>Your account can't save drafts of this document any more, so your text wasn't saved. "
                "Copy it below and send it to the document owner.</p>"
                + text_fields(title, body, editable=False)
            )
        else:
            heading = "This document is no longer available to you"
            content = (
                "<p>Your text wasn't saved because this document was removed or is no longer shared with you. "
                "Copy it below and keep it somewhere safe.</p>"
                + text_fields(title, body, editable=False)
            )
        return heading, "<" + level + ">" + heading + "</" + level + ">" + content

    def unsaved_page(key, draft, reason, status, current=None):
        heading, content = unsaved_view(key, draft, reason, current)
        response = page(heading, content, signed_in=reason not in ("sign-in", "outage"))
        response.status_code = status
        return response

    @app.post("/api/documents/{key}/drafts", status_code=201)
    async def draft(request: Request, key: str):
        # Authenticate before reading untrusted JSON; FastAPI's automatic body
        # parsing would otherwise buffer an unlimited anonymous request.
        if (
            not request.headers.get("authorization")
            and request.headers.get("origin") != origin
        ):
            raise HTTPException(403, "Invalid Origin")
        identity(request)
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected JSON")
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > DRAFT_BYTES:
                raise HTTPException(413, "Draft too large")
            chunks.extend(chunk)
        try:
            data = json.loads(bytes(chunks))
            if not isinstance(data, dict):
                raise ValueError("Draft must be an object")
            payload = Draft(**data)
        except (ValueError, TypeError):
            raise HTTPException(422, "Invalid draft")
        return store_draft(request, key, payload)

    @app.post("/edit/{key}")
    async def save_form(request: Request, key: str):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "Invalid Origin")
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/x-www-form-urlencoded"
        ):
            raise HTTPException(415, "Expected form data")
        # Only someone who signed in here recently may send a very long text.
        limit = DRAFT_BYTES if lapsed_identity(request) else ANONYMOUS_BYTES
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > limit:
                raise HTTPException(413, "Draft too large")
            chunks.extend(chunk)
        try:
            form = parse_qs(
                chunks.decode("utf-8"), max_num_fields=3, keep_blank_values=True,
                strict_parsing=True, errors="strict",
            )
            fields = {k: form[k][0] for k in ("base_revision", "title", "body")}
        except (KeyError, ValueError):
            raise HTTPException(422, "Invalid draft")
        try:
            payload = Draft(**fields)
        except ValueError:
            if not 1 <= len(fields["base_revision"]) <= 256:
                raise HTTPException(422, "Invalid draft")
            title = fields["title"].strip()
            reason = "no-title" if not title else "long-title" if len(title) > 512 else "too-long"
            return unsaved_page(key, fields, reason, 422)
        unsaved = payload.model_dump()
        uid = None
        try:
            uid = identity(request)
            _, rec = save_draft(
                uid, request.state.docs_roles, request.state.engineering_only, key, payload
            )
        except HTTPException as failure:
            # Never discard an editor's text. Every failure below either saves
            # it after sign-in or shows it back in this private no-store page.
            if failure.status_code == 401:
                lapsed = lapsed_identity(request)
                if lapsed:
                    author, claims = lapsed
                    with catalog.connection(database) as db:
                        rec = catalog.document(db, author, key, engineering_only=engineering_only(claims))
                    if rec and rec["permission"] == "edit":
                        # Renew sign-in, then save automatically for the same person.
                        return begin_sign_in(
                            request, rec["bookmark"], pending={"principal": author, "document": key, **unsaved},
                        )
                return unsaved_page(key, unsaved, "sign-in", 401)
            if failure.status_code == 503:
                return unsaved_page(key, unsaved, "outage", 503)
            if failure.status_code == 409:
                with catalog.connection(database) as db:
                    current = catalog.document(
                        db, uid, key, engineering_only=request.state.engineering_only
                    )
                return unsaved_page(key, unsaved, "conflict" if current else "unavailable", 409, current)
            if failure.status_code in (403, 404) and uid:
                reason = "forbidden" if failure.status_code == 403 else "unavailable"
                return unsaved_page(key, unsaved, reason, failure.status_code)
            raise
        # Post/redirect/get: reloading the confirmation never saves a second copy.
        return RedirectResponse(rec["bookmark"] + "?draft=saved", 303)

    @app.get("/drafts/recovered")
    def recovered(request: Request):
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        with catalog.connection(database) as db:
            rows = db.execute(
                "SELECT * FROM pending_drafts WHERE principal=? AND " + READY
                + " AND expires>? ORDER BY created DESC",
                (uid, clock()),
            ).fetchall()
            documents = {
                row["id"]: catalog.document(
                    db, uid, row["document"], engineering_only=request.state.engineering_only
                )
                for row in rows
            }
        if not rows:
            return RedirectResponse("/", 303)
        sections = []
        for row in rows:
            current = documents[row["id"]]
            if not current:
                reason = "unavailable"
            elif row["reason"] == "forbidden" and not (current["permission"] == "edit" and may_edit(request)):
                reason = "forbidden"
            elif current["revision"] == row["base_revision"]:
                reason = "resume"
            else:
                # Offer to save the text as a draft of whatever is published now.
                reason = "conflict"
            heading, content = unsaved_view(
                row["document"], dict(row), reason, current, level="h2" if len(rows) > 1 else "h1"
            )
            sections.append(
                "<section><p class=\"meta\">Unsaved since " + html.escape(when(
                    datetime.fromtimestamp(row["created"], timezone.utc).isoformat(), with_time=True
                )) + " · kept until " + html.escape(when(
                    datetime.fromtimestamp(row["expires"], timezone.utc).isoformat(), with_time=True
                )) + "</p>" + content + "</section>"
            )
        title = heading if len(rows) == 1 else "Your unsaved changes"
        intro = "" if len(rows) == 1 else "<h1>Your unsaved changes</h1>"
        return page(title, intro + "".join(sections), signed_in=True)

    def administrator_contacts():
        """Signed-in staff can reach the administrators who use Internal Documents."""
        with catalog.connection(database) as db:
            people = catalog.administrators(db)[:5]
        if not people:
            return ""
        return (
            '<p class="contacts">Onesa administrators: '
            + ", ".join(
                '<a href="mailto:' + html.escape(row["email"], quote=True) + '">'
                + html.escape(row["name"] or row["email"]) + "</a>"
                for row in people
            )
            + "</p>"
        )

    def signed_in_person(request):
        try:
            return identity(request)
        except HTTPException:
            return None

    @app.get("/help")
    def help_page(request: Request):
        signed_in = bool(request.cookies.get(SESSION))
        # Contact details are for colleagues only, never on the public page.
        contacts = administrator_contacts() if signed_in and signed_in_person(request) else ""
        return page(
            "Help",
            "<h1>Help</h1>"
            "<h2>Who can see a document</h2>"
            "<p>Every document is shared with specific Onesa accounts. You only see documents shared with you, "
            "and search only finds those. If a link says a document is unavailable, ask its owner to share it "
            "with your Onesa account.</p>"
            "<h2>Signing in</h2>"
            "<p>Sign in with your Onesa account and a code from your authenticator app. While you're working, "
            "Internal Documents renews your sign-in in the background. After a long break you may be asked "
            "to sign in again. If you signed in with the wrong account, sign out and sign in with the other one. Manage your password and authenticator in "
            '<a href="' + html.escape(account_origin + "/account", quote=True) + '">your Onesa account</a>.</p>'
            "<h2>Getting access</h2>"
            "<p>New staff sign up with their work email. An Onesa administrator then approves access to "
            "Internal Documents. To read a document, ask one of its editors or an Onesa administrator "
            "to share it with you.</p>"
            + contacts
            + "<h2>Sharing</h2>"
            "<p>Editors share a document from the <strong>Sharing</strong> section at the end of it. "
            "Enter a colleague's work email. They need to have signed in to Internal Documents once. "
            "To edit, a colleague also needs the editor role on their Onesa account.</p>"
            "<h2>Finding documents</h2>"
            "<p>Search looks for every word you type in titles, collections, products and document text. "
            "Use the collection buttons to narrow the list. Bookmarks to documents keep working.</p>"
            "<h2>Editing</h2>"
            "<p>If you can edit a document, it shows an <strong>Edit</strong> button. Saving creates a draft. "
            "An Onesa administrator reviews it, then publishes it or returns it to you with a note. Readers "
            "keep seeing the published version until then. The administrator needs access to the document, so share "
            "it with one if your draft says it may not be reviewed. If your sign-in ends while you're editing, your "
            "text is kept: sign in again and it's saved for you.</p>"
            "<h2>On a shared computer</h2>"
            "<p>Select <strong>Sign out</strong> when you're done.</p>",
            signed_in=signed_in,
        )

    @app.get("/signed-out")
    def signed_out():
        # Without the provider handoff the shared Onesa session stays active.
        shared_session = (
            ""
            if auth0_logout_enabled
            else "<p>Other Onesa apps in this browser may still be signed in.</p>"
        )
        return page(
            "Signed out",
            "<h1>Signed out of Internal Documents</h1>"
            + shared_session
            + '<div class="actions"><a class="button primary" href="/sign-in?prompt=login">Sign in again</a></div>',
        )

    @app.post("/logout")
    def logout(request: Request):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "Invalid Origin")
        with catalog.connection(database) as db:
            removed = db.execute(
                "DELETE FROM sessions WHERE id=?",
                (hash_value(request.cookies.get(SESSION, "")),),
            ).rowcount
        if auth0_logout_enabled and removed:
            result = RedirectResponse(issuer + "oidc/logout?" + urlencode({
                "client_id": client, "post_logout_redirect_uri": origin + "/signed-out",
            }), 303)
        else:
            # Post/redirect/get: the browser shows /signed-out, and reloading
            # it never asks to resubmit the sign-out form.
            result = RedirectResponse("/signed-out", 303)
        result.delete_cookie(SESSION, secure=True, httponly=True, samesite="lax")
        return result

    @app.get("/")
    def index(request: Request, q: str = "", collection: str = ""):
        if not request.cookies.get(SESSION) and not request.headers.get("authorization"):
            return page(
                "Internal Documents",
                '<section class="hero"><h1>Your team’s <span class="nw">know-how</span>, on hand</h1>'
                '<p class="lede">Designs, runbooks and policies for Onesa staff.</p>'
                '<div class="actions"><a class="button primary" href="/sign-in">Sign in</a>'
                '<a class="button" href="/register">Sign up</a></div></section>'
                '<ul class="features">'
                + "".join(f"<li>{svg}<h2>{name}</h2><p>{line}</p></li>" for svg, name, line in FEATURES)
                + "</ul>"
                '<p class="hint">You’ll need a code from your authenticator app. New here? Sign up and an '
                'administrator approves your access. <a href="/help">How access works</a></p>',
            )
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        q = bounded_search_query(q)
        with catalog.connection(database) as db:
            found = catalog.search(db, uid, q, request.state.engineering_only)
            unsaved = db.execute(
                "SELECT 1 FROM pending_drafts WHERE principal=? AND " + READY + " AND expires>? LIMIT 1",
                (uid, clock()),
            ).fetchone()
        counts = {}
        for row in found:
            counts[row["collection"]] = counts.get(row["collection"], 0) + 1
        shown = dict(counts)
        if collection and collection not in shown:
            # Keep a chosen collection while searching, even with no matches in it.
            if q and len(collection) <= 64 and collection.replace("-", "").isalnum():
                shown[collection] = 0
            else:
                collection = ""
        rows = [row for row in found if not collection or row["collection"] == collection]

        def address(slug, words=q):
            query = {key: value for key, value in (("q", words), ("collection", slug)) if value}
            return "/" + ("?" + urlencode(query) if query else "")

        def entry(row, detail):
            return (
                '<li><a href="' + html.escape(row["bookmark"]) + '">' + html.escape(row["title"]) + "</a>"
                "<small>" + html.escape(detail) + "</small></li>"
            )

        def updated(row):
            return "Updated " + when(row["published"])

        chips = ""
        if len(shown) > 1:
            choices = [("", "All", len(found))] + [
                (slug, collection_name(slug), shown[slug])
                for slug in sorted(shown, key=lambda slug: collection_name(slug).casefold())
            ]
            chips = '<nav aria-label="Collections"><ul class="chips">' + "".join(
                '<li><a href="' + html.escape(address(slug), quote=True) + '"'
                + (' aria-current="page"' if slug == collection else "")
                + ">" + html.escape(name) + " <span>" + str(number) + "</span></a></li>"
                for slug, name, number in choices
            ) + "</ul></nav>"
        count = str(len(rows)) + (" document" if len(rows) == 1 else " documents")
        place = " in " + collection_name(collection) if collection else ""
        if rows and q:
            # Search results keep their ranking: matching titles first.
            listing = (
                '<p class="meta" role="status">' + count + place + (" matches “" if len(rows) == 1 else " match “") + html.escape(q)
                + '”. <a href="' + html.escape(address(collection, ""), quote=True) + '">Clear search</a></p>'
                '<ul class="documents">'
                + "".join(entry(row, shelf(row) + " · " + updated(row)) for row in rows)
                + "</ul>"
            )
        elif rows:
            # Browsing: grouped by collection, then product.
            groups = {}
            for row in sorted(rows, key=lambda row: (
                collection_name(row["collection"]).casefold(), product_name(row).casefold(), row["title"].casefold()
            )):
                groups.setdefault(row["collection"], {}).setdefault(product_name(row), []).append(row)
            sections = []
            for slug, products in groups.items():
                level = "h2" if collection else "h3"
                parts = "".join(
                    "<" + level + ">" + html.escape(product) + "</" + level + '><ul class="documents">'
                    + "".join(
                        entry(row, row["discipline"][:1].upper() + row["discipline"][1:] + " · " + updated(row))
                        for row in items
                    )
                    + "</ul>"
                    for product, items in products.items()
                )
                sections.append(
                    parts if collection else "<section><h2>" + html.escape(collection_name(slug)) + "</h2>" + parts + "</section>"
                )
            listing = '<p class="meta">' + count + place + " shared with you</p>" + "".join(sections)
        elif q:
            wider = (
                '<a href="' + html.escape("/?" + urlencode({"q": q}), quote=True) + '">Search all collections</a> or '
                if collection else ""
            )
            listing = (
                '<p role="status">No matching documents for “' + html.escape(q) + "”" + place + ".</p>"
                "<p>Try fewer or different words. Search looks at titles, collections, products "
                "and document text. " + wider + '<a href="/">show all documents</a>.</p>'
            )
        else:
            listing = (
                "<p>No documents are shared with you yet.</p>"
                "<p>Ask a document's editor or an Onesa administrator to share documents with you. "
                '<a href="/help">How access works</a></p>'
                + administrator_contacts()
            )
        administrator_link = (
            '<p><a href="'
            + html.escape(account_origin + "/admin?product=internal-documents", quote=True)
            + '">Manage Onesa administrators</a></p>'
            if is_admin(request)
            else ""
        )
        title = "Search: " + q if q else collection_name(collection) + " documents" if collection else "Internal Documents"
        return page(
            title,
            "<h1>Documents</h1>"
            + (UNSAVED_NOTICE if unsaved else "")
            + administrator_link
            + '<form role="search">'
            + ('<input type="hidden" name="collection" value="' + html.escape(collection, quote=True) + '">' if collection else "")
            + '<label>Search documents <input type="search" name="q" value="'
            + html.escape(q, quote=True)
            + '"></label><button>Search</button></form>'
            + chips
            + listing,
            signed_in=True,
            admin=is_admin(request),
        )

    UNSAVED_NOTICE = (
        '<div class="notice warning"><p>You have changes that weren\'t saved. '
        '<a href="/drafts/recovered">Review your unsaved changes</a></p></div>'
    )

    def crumbs(rec, *, link_title=False):
        trail = (
            '<li><a href="/">Documents</a></li><li><a href="/?'
            + html.escape(urlencode({"collection": rec["collection"]}), quote=True)
            + '">' + html.escape(collection_name(rec["collection"])) + "</a></li>"
        )
        if link_title:
            trail += '<li><a href="' + html.escape(rec["bookmark"], quote=True) + '">' + html.escape(rec["title"]) + "</a></li>"
        else:
            trail += "<li>" + html.escape(product_name(rec)) + "</li>"
        return '<nav class="crumbs" aria-label="Breadcrumb"><ol>' + trail + "</ol></nav>"

    def edit_address(rec, start=""):
        return "/edit/" + quote(rec["id"], safe="") + ("?start=published" if start else "")

    def own_drafts(uid, rec):
        with catalog.connection(database) as db:
            own_draft = catalog.latest_draft(db, uid, rec["id"])
            unsaved = db.execute(
                "SELECT created FROM pending_drafts WHERE principal=? AND document=? AND " + READY
                + " AND expires>? ORDER BY created DESC LIMIT 1",
                (uid, rec["id"], clock()),
            ).fetchone()
        return own_draft, unsaved

    @app.get("/docs/{bookmark:path}")
    def preview(
        request: Request, bookmark: str, draft: str = "", start: str = "", view: str = "", share: str = ""
    ):
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        rec = load_doc(request, uid, "/docs/" + bookmark, True)
        can_edit = rec["permission"] == "edit" and may_edit(request)
        if can_edit and start == "published":
            # Older links to restart a draft now open the editor.
            return RedirectResponse(edit_address(rec, start), 303)
        own_draft, unsaved = own_drafts(uid, rec) if can_edit else (None, None)
        admin = is_admin(request)
        can_share = can_edit or admin
        with catalog.connection(database) as db:
            known = catalog.names(
                db, [r["author"] for r in rec["revisions"]] + [own_draft["reviewer"] if own_draft else None]
            )
            waiting = catalog.review_queue(db, uid, request.state.engineering_only, rec["id"]) if admin else []
            sharing_people = catalog.access_list(db, rec["id"]) if can_share else []
            unreviewed = bool(own_draft) and not catalog.has_reviewer(db, rec["id"])
        history = "".join(
            "<li>" + html.escape(version_label(revision["id"], rec["revisions"]))
            + (" (current)" if revision["id"] == rec["revision"] else "")
            + "<small>" + html.escape(when(revision["published"], with_time=True)) + " · by "
            + html.escape(person(revision["author"], uid, known)) + "</small></li>"
            for revision in rec["revisions"]
        )
        links = "".join(
            '<li><a href="/files/'
            + quote(a["id"], safe="")
            + '">'
            + html.escape(a["name"])
            + "</a><small>"
            + html.escape(file_type(a["name"]) + " · " + file_size(a["size"]))
            + "</small></li>"
            for a in rec["attachments"]
        )
        files = (
            '<section aria-labelledby="files"><h2 id="files">Attachments</h2><ul class="files">'
            + links + "</ul></section>"
            if links else ""
        )
        rendered, outline, form = render.document(rec["format_source"], rec["body"], rec["title"])
        plain = view == "text" and form == "markdown"
        if plain:
            rendered, outline = '<div class="prose"><pre class="text">' + html.escape(rec["body"]) + "</pre></div>", []
        views = []
        if form == "markdown":
            views.append(
                '<a href="' + html.escape(rec["bookmark"], quote=True) + '">View formatted</a>'
                if plain else
                '<a href="' + html.escape(rec["bookmark"] + "?view=text", quote=True) + '">View plain text</a>'
            )
        if rec["source"]:
            views.append(
                '<a rel="noreferrer" href="' + html.escape(rec["source"], quote=True) + '">View the approved source</a>'
            )
        toc = ""
        if len(outline) >= 3:
            toc = (
                '<nav class="toc" aria-label="On this page"><p>On this page</p><ol>'
                + "".join(
                    '<li><a href="#' + html.escape(slug, quote=True) + '">' + html.escape(text) + "</a></li>"
                    for slug, text in outline
                )
                + "</ol></nav>"
            )
        notices = ""
        if can_share and share == "again":
            notices += (
                '<div class="notice warning" role="status"><p>Your sign-in had to be renewed, so access to this '
                'document wasn\'t changed. <a href="#sharing">Go to Sharing</a> and try again.</p></div>'
            )
        # Administrators need access to a document before they can review it.
        no_reviewer = (
            " No Onesa administrator seems to have access to this document, so your draft may not be reviewed. "
            '<a href="#sharing">Share it with an administrator</a>.'
            if unreviewed else ""
        )
        if can_edit and draft == "saved" and own_draft:
            notices += (
                '<div class="notice success" role="status"><p><strong>Draft saved.</strong> '
                "Readers keep seeing the published version until your draft is approved." + no_reviewer
                + ' <a href="' + html.escape(edit_address(rec), quote=True) + '">Continue editing</a></p></div>'
            )
        elif own_draft and own_draft["decision"] == "returned":
            note = own_draft["note"].strip()
            notices += (
                '<div class="notice warning"><p>Your draft saved ' + html.escape(when(own_draft["created"], with_time=True))
                + " was returned by " + html.escape(person(own_draft["reviewer"], uid, known))
                + (": “" + html.escape(note) + "”" if note else ".")
                + ' <a href="' + html.escape(edit_address(rec), quote=True) + '">Continue editing</a></p></div>'
            )
        elif own_draft:
            notices += (
                '<div class="notice"><p>Your draft saved ' + html.escape(when(own_draft["created"], with_time=True))
                + " is waiting for approval." + no_reviewer + ' <a href="' + html.escape(edit_address(rec), quote=True)
                + '">Continue editing</a></p></div>'
            )
        if waiting:
            target = (
                "/review/" + quote(rec["id"], safe="") + "/" + quote(waiting[0]["id"], safe="")
                if len(waiting) == 1 else "/review"
            )
            count = "1 draft" if len(waiting) == 1 else str(len(waiting)) + " drafts"
            notices += (
                '<div class="notice"><p>' + count + " of this document "
                + ("is" if len(waiting) == 1 else "are") + ' waiting for review. <a href="'
                + html.escape(target, quote=True) + '">Review</a></p></div>'
            )
        if unsaved:
            notices += (
                '<div class="notice warning"><p>You have changes to this document that weren\'t saved. '
                '<a href="/drafts/recovered">Review your unsaved changes</a></p></div>'
            )
        edit = (
            '<a class="button" href="' + html.escape(edit_address(rec), quote=True) + '">Edit</a>'
            if can_edit else ""
        )
        discipline = rec["discipline"][:1].upper() + rec["discipline"][1:]
        return page(
            rec["title"],
            crumbs(rec)
            + '<div class="heading"><div><h1 id="title">' + html.escape(rec["title"]) + "</h1>"
            + '<p class="meta">' + html.escape(discipline) + " · Updated " + html.escape(when(rec["published"]))
            + " · " + html.escape(version_label(rec["revision"], rec["revisions"])) + "</p></div>" + edit + "</div>"
            + notices
            + '<div class="reading' + (" with-toc" if toc else "") + '">' + toc
            + '<article class="doc" aria-labelledby="title">' + rendered + "</article></div>"
            + files
            + '<section class="about" aria-labelledby="about"><h2 id="about">About this document</h2>'
            + ('<p class="meta">' + " · ".join(views) + "</p>" if views else "")
            + "<details><summary>Approved revision history ("
            + str(len(rec["revisions"]))
            + ")</summary><ol>"
            + history
            + "</ol></details></section>"
            + (sharing(rec, uid, admin, sharing_people, share) if can_share else ""),
            signed_in=True,
            admin=admin,
        )

    SHARE_NOTES = {
        "added": ("success", "Shared. They can now find it in Internal Documents."),
        "removed": ("success", "Access removed."),
        "unknown": ("warning", "No one with that email has signed in to Internal Documents yet. "
                    "Ask them to sign in once, then share again."),
        "read": ("success", "Access changed to Can read."),
        "edit": ("success", "Access changed to Can edit."),
        "same": ("success", "They already have this access. Nothing changed."),
        "no-role": ("warning", "Shared, but they can only read for now. Their Onesa account doesn't have the editor role. "
                    "Once an administrator adds it, they can edit after signing in again."),
        "ambiguous": ("warning", "More than one Onesa account uses that email. Ask an Onesa administrator to share it."),
        "self": ("warning", "You already have access."),
        "editor": ("warning", "They can already edit this document."),
        "forbidden": ("warning", "Only an Onesa administrator can change an editor's access."),
    }

    def sharing(rec, uid, admin, people, note=""):
        """Who can open this document, and a way to add a colleague."""
        def label(row):
            if row["principal"] == uid:
                return "You"
            return row["name"] or row["email"] or "Onesa user " + row["principal"][:8]

        def removable(row):
            return row["principal"] != uid and (admin or row["permission"] == "read")

        action = "/share/" + quote(rec["id"], safe="")
        rows = "".join(
            "<li><span>" + html.escape(label(row))
            + ("<small>" + html.escape(row["email"]) + "</small>" if row["email"] and row["name"] else "")
            # An unknown role (nobody has signed in since roles are recorded) is not a problem to report.
            + ("<small>Can only read until their account has the editor role</small>"
               if row["permission"] == "edit" and row["editor"] == 0 else "")
            + "</span><span class=\"meta\">" + ("Can edit" if row["permission"] == "edit" else "Can read") + "</span>"
            + (
                '<form method="post" action="' + action + '/remove"><input type="hidden" name="principal" value="'
                + html.escape(row["principal"], quote=True) + '"><button class="link-button">Remove<span class="skip-label"> '
                + html.escape(label(row)) + "</span></button></form>"
                if removable(row) else ""
            )
            + "</li>"
            for row in people
        )
        level, message = SHARE_NOTES.get(note, ("", ""))
        status = (
            '<div class="notice ' + level + '" role="status"><p>' + html.escape(message) + "</p></div>"
            if message else ""
        )
        choice = (
            '<label class="access">Access <select name="permission"><option value="read">Can read</option>'
            '<option value="edit">Can edit</option></select></label>'
            if admin else ""
        )
        return (
            '<section class="about" aria-labelledby="sharing"><h2 id="sharing">Sharing</h2>' + status
            + '<ul class="people">' + rows + "</ul>"
            + '<form class="share" method="post" action="' + action + '">'
            '<label>Colleague\'s work email <input type="email" name="email" required autocomplete="off" '
            'aria-describedby="share-hint"></label>' + choice + "<button>Share</button></form>"
            '<p class="hint" id="share-hint">They need to have signed in to Internal Documents once.</p></section>'
        )

    async def read_form(request, fields, limit=20_000):
        """A small same-origin form post, parsed strictly."""
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "Invalid Origin")
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/x-www-form-urlencoded"
        ):
            raise HTTPException(415, "Expected form data")
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > limit:
                raise HTTPException(413, "Form too large")
            chunks.extend(chunk)
        try:
            form = parse_qs(
                chunks.decode("utf-8"), max_num_fields=len(fields), keep_blank_values=True,
                strict_parsing=bool(chunks), errors="strict",
            )
        except ValueError:
            raise HTTPException(422, "Invalid form")
        if set(form) - set(fields) or any(len(v) != 1 for v in form.values()):
            raise HTTPException(422, "Invalid form")
        return {k: form[k][0] if k in form else "" for k in fields}

    def back_to_sharing(rec, note):
        return RedirectResponse(rec["bookmark"] + "?share=" + note + "#sharing", 303)

    def signed_in_form(request):
        """The person posting a form, or None when their session has lapsed."""
        try:
            return identity(request)
        except HTTPException as failure:
            if failure.status_code != 401 or request.headers.get("authorization"):
                raise
            return None

    def renew_sharing(request, key):
        """Sign in again and return to the document. Nothing is changed meanwhile."""
        destination, lapsed = "/", lapsed_identity(request)
        if lapsed:
            author, claims = lapsed
            with catalog.connection(database) as db:
                rec = catalog.document(db, author, key, engineering_only=engineering_only(claims))
            if rec:
                destination = rec["bookmark"] + "?share=again"
        return RedirectResponse(sign_in_address(destination), 303)

    def sharer(request, uid, key):
        rec = load_doc(request, uid, key)
        admin = is_admin(request)
        if not (admin or (rec["permission"] == "edit" and may_edit(request))):
            raise HTTPException(403, "Document editor required")
        return rec, admin

    @app.post("/share/{key}")
    async def share_document(request: Request, key: str):
        form = await read_form(request, ("email", "permission", "principal"))
        uid = signed_in_form(request)
        if not uid:
            return renew_sharing(request, key)
        rec, admin = sharer(request, uid, key)
        email = form["email"].strip()
        if not email or len(email) > 320 or "@" not in email:
            raise HTTPException(422, "Enter a colleague's work email")
        permission = "edit" if admin and form["permission"] == "edit" else "read"
        with catalog.connection(database) as db:
            db.execute("BEGIN IMMEDIATE")
            # Never merge accounts by email: the address must name exactly one person.
            matches = catalog.people_with_email(db, email)
            if not matches:
                return back_to_sharing(rec, "unknown")
            if len(matches) > 1 and not admin:
                return back_to_sharing(rec, "ambiguous")
            if len(matches) > 1:
                # An administrator picks the account; the choice must be one of these.
                matches = [row for row in matches if row["id"] == form["principal"]] or matches
            if len(matches) > 1:
                return choose_account(rec, matches, email, permission)
            target = matches[0]["id"]
            if target == uid:
                return back_to_sharing(rec, "self")
            existing = catalog.permission_of(db, rec["id"], target)
            if existing == "edit" and not admin:
                return back_to_sharing(rec, "editor")
            catalog.set_grant(db, rec["id"], target, permission)
            if permission == "edit" and catalog.not_an_editor(db, target):
                return back_to_sharing(rec, "no-role")
        if existing is None:
            return back_to_sharing(rec, "added")
        return back_to_sharing(rec, "same" if existing == permission else permission)

    def choose_account(rec, matches, email, permission):
        """Several accounts share an email: an administrator says which one is meant."""
        rows = "".join(
            '<li><span>' + html.escape(row["name"] or "No name") + "<small>Account " + html.escape(row["id"][:8])
            + " · last signed in " + html.escape(when(row["seen"], with_time=True)) + "</small></span>"
            '<form method="post" action="/share/' + quote(rec["id"], safe="") + '">'
            '<input type="hidden" name="email" value="' + html.escape(email, quote=True) + '">'
            '<input type="hidden" name="permission" value="' + permission + '">'
            '<input type="hidden" name="principal" value="' + html.escape(row["id"], quote=True) + '">'
            '<button>Share<span class="skip-label"> with account ' + html.escape(row["id"][:8]) + "</span></button></form></li>"
            for row in matches
        )
        return page(
            "Choose an account",
            crumbs(rec, link_title=True) + "<h1>Which account do you mean?</h1>"
            "<p>" + str(len(matches)) + " Onesa accounts use " + html.escape(email)
            + ". Choose the one that " + ("may edit" if permission == "edit" else "may read") + " “"
            + html.escape(rec["title"]) + "”. Nothing has been shared yet.</p>"
            '<ul class="people accounts">' + rows + "</ul>"
            '<div class="actions"><a class="button" href="' + html.escape(rec["bookmark"], quote=True) + '">Cancel</a></div>',
            signed_in=True,
            admin=True,
        )

    @app.post("/share/{key}/remove")
    async def unshare_document(request: Request, key: str):
        form = await read_form(request, ("principal",))
        uid = signed_in_form(request)
        if not uid:
            return renew_sharing(request, key)
        rec, admin = sharer(request, uid, key)
        target = form["principal"]
        with catalog.connection(database) as db:
            db.execute("BEGIN IMMEDIATE")
            existing = catalog.permission_of(db, rec["id"], target)
            if existing is None or target == uid:
                return back_to_sharing(rec, "removed" if existing is None else "self")
            if existing == "edit" and not admin:
                return back_to_sharing(rec, "forbidden")
            catalog.remove_grant(db, rec["id"], target)
        return back_to_sharing(rec, "removed")

    def reviewer(request):
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        if not is_admin(request):
            raise HTTPException(403, "Administrator required")
        return uid

    REVIEW_NOTES = {
        "published": ("success", "Published. Readers now see the new version."),
        "returned": ("success", "Returned to the editor with your note."),
        "gone": ("warning", "That draft was already reviewed or replaced by a newer draft."),
        "changed": ("warning", "The published version changed while you were reviewing. Review the draft again."),
    }

    @app.get("/review")
    def review_list(request: Request, done: str = ""):
        uid = reviewer(request)
        if isinstance(uid, Response):
            return uid
        with catalog.connection(database) as db:
            drafts = catalog.review_queue(db, uid, request.state.engineering_only)
            known = catalog.names(db, [d["author"] for d in drafts])
        level, message = REVIEW_NOTES.get(done, ("", ""))
        status = (
            '<div class="notice ' + level + '" role="status"><p>' + html.escape(message) + "</p></div>"
            if message else ""
        )
        if drafts:
            listing = '<ul class="documents">' + "".join(
                '<li><a href="/review/' + quote(d["document"], safe="") + "/" + quote(d["id"], safe="") + '">'
                + html.escape(d["title"]) + "</a><small>By " + html.escape(person(d["author"], uid, known))
                + " · saved " + html.escape(when(d["created"], with_time=True)) + " · "
                + html.escape(collection_name(d["collection"]) + " · " + product_name(d)) + "</small></li>"
                for d in drafts
            ) + "</ul>"
        else:
            listing = "<p>No drafts are waiting for review.</p>"
        return page(
            "Drafts to review",
            "<h1>Drafts to review</h1>" + status
            + '<p class="hint">Drafts of documents you can open. Publishing replaces what readers see.</p>'
            + listing,
            signed_in=True,
            admin=True,
        )

    def changes(old, new):
        lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2))[2:]
        out = []
        for index, line in enumerate(lines):
            if line.startswith("@@"):
                # Nothing is left out before a first change near the top.
                if index or not line.startswith(("@@ -0,", "@@ -1,", "@@ -1 ")):
                    out.append('<span class="gap">…</span>')
            elif line.startswith("+"):
                out.append('<span class="add">+ ' + html.escape(line[1:]) + "</span>")
            elif line.startswith("-"):
                out.append('<span class="del">− ' + html.escape(line[1:]) + "</span>")
            else:
                out.append("  " + html.escape(line[1:]) + "\n")
        return "".join(out)

    @app.get("/review/{key}/{revision}")
    def review_draft(request: Request, key: str, revision: str):
        uid = reviewer(request)
        if isinstance(uid, Response):
            return uid
        with catalog.connection(database) as db:
            d = catalog.queued_draft(db, uid, key, revision, request.state.engineering_only)
            known = catalog.names(db, [d["author"]]) if d else {}
            kept = db.execute(
                "SELECT note FROM review_notes WHERE principal=? AND document=? AND revision=? AND expires>?",
                (uid, key, revision, clock()),
            ).fetchone()
        if not d:
            return RedirectResponse("/review?done=gone", 303)
        rendered, _, _ = render.document(d["source"], d["body"], d["title"])
        diff = changes(d["current_body"], d["body"])
        stale = (
            '<div class="notice warning"><p>The published version changed after this draft was written. '
            "Check the changes before publishing.</p></div>"
            if parse_time(d["current_published"]) and parse_time(d["created"])
            and parse_time(d["current_published"]) > parse_time(d["created"]) else ""
        )
        renewed = (
            '<div class="notice warning" role="status"><p>Your sign-in had to be renewed, so this draft is still '
            "waiting for your decision." + (" Your note is kept below." if kept["note"] else "") + "</p></div>"
            if kept else ""
        )
        retitled = (
            '<p class="meta">Title: ' + html.escape(d["current_title"]) + " → " + html.escape(d["title"]) + "</p>"
            if d["current_title"] != d["title"] else ""
        )
        action = "/review/" + quote(key, safe="") + "/" + quote(revision, safe="")
        return page(
            "Review " + d["title"],
            '<nav class="crumbs" aria-label="Breadcrumb"><ol><li><a href="/review">Drafts to review</a></li>'
            "<li>" + html.escape(d["title"]) + "</li></ol></nav>"
            + "<h1>Review “" + html.escape(d["title"]) + "”</h1>"
            + '<p class="meta">By ' + html.escape(person(d["author"], uid, known)) + " · saved "
            + html.escape(when(d["created"], with_time=True)) + ' · <a href="' + html.escape(d["bookmark"], quote=True)
            + '">Published version</a></p>'
            + renewed + stale + retitled
            + '<h2 id="changes">Changes</h2>'
            + ('<pre class="diff" aria-labelledby="changes">' + diff + "</pre>" if diff else "<p>No text changes.</p>")
            + "<details><summary>Draft as readers will see it</summary>"
            + '<article class="doc">' + rendered + "</article></details>"
            + '<div class="actions"><form method="post" action="' + action + '">'
            '<input type="hidden" name="decision" value="publish"><input type="hidden" name="note" value="">'
            # Publish only over the version this page was compared with.
            '<input type="hidden" name="current" value="' + html.escape(d["current"], quote=True) + '">'
            '<button class="primary">Publish this draft</button></form></div>'
            + '<form method="post" action="' + action + '"><input type="hidden" name="decision" value="return">'
            '<label>Note for the editor <textarea name="note" rows="3" maxlength="2000">'
            + html.escape(kept["note"] if kept else "") + '</textarea></label>'
            "<button>Return to editor</button></form>",
            signed_in=True,
            admin=True,
        )

    def renew_review(request, key, revision, note):
        """Sign in again and return to the draft with the note. Nothing is decided meanwhile."""
        lapsed = lapsed_identity(request)
        address = "/review/" + quote(key, safe="") + "/" + quote(revision, safe="")
        if lapsed:
            author, claims = lapsed
            with catalog.connection(database) as db:
                # Only for a draft this person could open, so notes stay few.
                if catalog.queued_draft(db, author, key, revision, engineering_only(claims)):
                    db.execute(
                        "INSERT OR REPLACE INTO review_notes VALUES(?,?,?,?,?)",
                        (author, key, revision, note, clock() + NOTE_SECONDS),
                    )
                    note = ""
        if not note.strip():
            return RedirectResponse(sign_in_address(address), 303)
        response = page(
            "Sign in again to finish your review",
            "<h1>Sign in again to finish your review</h1>"
            "<p>Your sign-in ended, so nothing was decided. Copy your note first, then sign in and open the draft again.</p>"
            '<label>Your note <textarea rows="6" readonly>' + html.escape(note) + "</textarea></label>"
            '<div class="actions"><a class="button primary" href="' + html.escape(sign_in_address(address), quote=True)
            + '">Sign in</a></div>',
        )
        response.status_code = 401
        return response

    @app.post("/review/{key}/{revision}")
    async def decide_draft(request: Request, key: str, revision: str):
        form = await read_form(request, ("decision", "note", "current"))
        uid = signed_in_form(request)
        if not uid:
            return renew_review(request, key, revision, form["note"][:2000])
        if not is_admin(request):
            raise HTTPException(403, "Administrator required")
        if form["decision"] not in ("publish", "return") or len(form["note"]) > 2000:
            raise HTTPException(422, "Invalid review")
        with catalog.connection(database) as db:
            db.execute("BEGIN IMMEDIATE")
            d = catalog.queued_draft(db, uid, key, revision, request.state.engineering_only)
            if not d:
                return RedirectResponse("/review?done=gone", 303)
            if form["decision"] == "publish" and form["current"] != d["current"]:
                return RedirectResponse("/review?done=changed", 303)
            db.execute(
                "DELETE FROM review_notes WHERE principal=? AND document=? AND revision=?", (uid, key, revision)
            )
            if form["decision"] == "return":
                catalog.record_review(db, key, revision, uid, "returned", form["note"].strip())
                return RedirectResponse("/review?done=returned", 303)
            try:
                catalog.publish(db, key, revision, uid, d["current"])
            except ValueError:
                db.rollback()
                return RedirectResponse("/review?done=changed", 303)
        return RedirectResponse("/review?done=published", 303)

    @app.get("/edit/{key}")
    def edit_page(request: Request, key: str, start: str = ""):
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        rec = load_doc(request, uid, key)
        if not (rec["permission"] == "edit" and may_edit(request)):
            raise HTTPException(403, "Document editor required")
        own_draft, unsaved = own_drafts(uid, rec)
        continuing = own_draft and start != "published"
        source = own_draft if continuing else rec
        notes = ""
        if continuing:
            notes = (
                '<div class="notice"><p>You\'re continuing your draft saved '
                + html.escape(when(own_draft["created"], with_time=True))
                + '. <a href="' + html.escape(edit_address(rec, "published"), quote=True)
                + '">Start again from the published version</a></p>'
            )
            if own_draft["decision"] == "returned" and own_draft["note"].strip():
                notes += "<p>Reviewer's note: “" + html.escape(own_draft["note"].strip()) + "”</p>"
            saved_at, published_at = parse_time(own_draft["created"]), parse_time(rec["published"])
            if saved_at and published_at and saved_at < published_at:
                notes += (
                    "<p>A newer version was published after you saved this draft. "
                    '<a target="_blank" rel="noopener" href="' + html.escape(rec["bookmark"], quote=True)
                    + '">Check the published text in a new tab</a> before you save.</p>'
                )
            notes += "</div>"
        if unsaved:
            notes += (
                '<div class="notice warning"><p>You have changes to this document that weren\'t saved. '
                '<a href="/drafts/recovered">Review your unsaved changes</a></p></div>'
            )
        markdown_hint = (
            "Formatting uses Markdown: # Heading, **bold**, - list item, [link text](https://…)."
            if render.kind(rec["format_source"], rec["body"]) == "markdown" else ""
        )
        return page(
            "Edit " + rec["title"],
            crumbs(rec, link_title=True)
            + "<h1>Edit “" + html.escape(rec["title"]) + "”</h1>"
            + notes
            + '<form class="edit" method="post" action="/edit/' + quote(rec["id"], safe="") + '">'
            + '<input type="hidden" name="base_revision" value="' + html.escape(rec["revision"], quote=True) + '">'
            + text_fields(source["title"], source["body"], editable=True, hint=markdown_hint)
            + '<p class="hint">Saving creates a draft. Readers keep seeing the published version until your draft is approved.</p>'
            + '<div class="actions"><button class="primary">Save draft</button>'
            + '<a class="button" href="' + html.escape(rec["bookmark"], quote=True) + '">Cancel</a></div></form>',
            signed_in=True,
            admin=is_admin(request),
        )

    return app
