import base64
import hashlib
import html
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from uuid import uuid4

import httpx
import jwt
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import catalog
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
# At most this many unsaved texts are kept per person.
RECOVERED_LIMIT = 3
STYLE = (
    ":root{color-scheme:light dark;--bg:#f5f7fa;--fg:#14191f;--muted:#5a6472;--card:#fff;"
    "--line:#d9dee5;--field:#6e7d90;--accent:#1d5bd6;--on-accent:#fff;--ok:#1f7a3f;--warn:#a15c00}"
    "@media (prefers-color-scheme:dark){:root{--bg:#0e1217;--fg:#e7ebf0;--muted:#a3acb9;"
    "--card:#161b22;--line:#2b323c;--field:#7592ac;--accent:#82acff;--on-accent:#0a1324;--ok:#6fd08f;--warn:#f0b45a}}"
    "*{box-sizing:border-box}"
    "body{margin:0;background:var(--bg);color:var(--fg);font:1rem/1.6 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}"
    "header{background:var(--card);border-bottom:1px solid var(--line)}"
    "header nav{max-width:66rem;margin:0 auto;padding:.6rem 1.25rem;display:flex;flex-wrap:wrap;align-items:center;gap:.5rem 1.25rem}"
    "header form{margin:0}"
    ".brand{display:flex;align-items:center;gap:.5rem;font-weight:600;color:var(--fg);text-decoration:none;margin-right:auto}"
    "main{max-width:66rem;margin:2rem auto 3rem;padding:0 1.25rem}"
    "h1{line-height:1.2;margin:.25rem 0 1rem}"
    "a{color:var(--accent)}"
    "a:focus-visible,button:focus-visible,input:focus-visible,textarea:focus-visible,summary:focus-visible"
    "{outline:3px solid var(--accent);outline-offset:2px}"
    "button,.button{display:inline-block;font:inherit;line-height:1.2;padding:.55rem 1rem;border-radius:.5rem;"
    "border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer;text-decoration:none}"
    ".primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}"
    ".actions{display:flex;flex-wrap:wrap;gap:.75rem;margin:1.5rem 0}"
    # Form fields need a 3:1 boundary (WCAG 1.4.11), unlike decorative lines.
    "input,textarea{font:inherit;width:100%;margin-top:.25rem;padding:.5rem .75rem;border:1px solid var(--field);"
    "border-radius:.5rem;background:var(--card);color:var(--fg)}"
    "textarea{min-height:12rem;resize:vertical}"
    ".skip{position:absolute;left:-999px;top:.5rem;z-index:1;background:var(--card);padding:.5rem 1rem}"
    ".skip:focus{left:1rem}"
    ".notice{border:1px solid var(--line);border-left:4px solid var(--accent);background:var(--card);"
    "border-radius:.5rem;padding:.75rem 1rem;margin:1rem 0}"
    ".notice.success{border-left-color:var(--ok)}.notice.warning{border-left-color:var(--warn)}"
    ".notice p{margin:.25rem 0}"
    ".meta{color:var(--muted);font-size:.9375rem;margin:.25rem 0}"
    ".hint{color:var(--muted);font-size:.9375rem}"
    ".files{list-style:none;padding:0}.files li{margin:.5rem 0}"
    ".files small{display:inline;margin-left:.5rem}"
    ".editor{margin-top:2.5rem;padding-top:1.5rem;border-top:1px solid var(--line)}"
    "label{display:block;margin:.75rem 0}"
    "form[role=search]{display:flex;flex-wrap:wrap;align-items:end;gap:.75rem;margin:1rem 0 1.5rem}"
    "form[role=search] label{flex:1 1 16rem;margin:0}"
    "pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;background:var(--card);"
    "border:1px solid var(--line);border-radius:.5rem;padding:1rem 1.25rem}"
    "ul.documents{list-style:none;padding:0}"
    "ul.documents li{background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.75rem 1rem;margin:.75rem 0}"
    "article,li{margin:1rem 0}small{display:block;color:var(--muted)}"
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


def shelf(record):
    """Collection, product and discipline in plain words."""
    discipline = record["discipline"]
    return " · ".join(
        part for part in (
            collection_name(record["collection"]),
            record["product"],
            discipline[:1].upper() + discipline[1:],
        ) if part
    )


def person(author, uid):
    return "you" if author == uid else "Onesa user " + author[:8]


# Pages outside /docs/ that sign-in may return to. The recovery page keeps an
# editor's unsaved text for an hour, far longer than a 5-minute session.
RETURN_PAGES = ("/", "/drafts/recovered")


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
        or (u.path not in RETURN_PAGES and not u.path.startswith("/docs/"))
        or len(value) > 4096
    ):
        raise HTTPException(400, "Invalid document return address")
    return value


class Draft(BaseModel):
    base_revision: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=512)
    body: str = Field(max_length=2_000_000)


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

    def page(title, body, *, signed_in=False):
        intranet = (
            '<a href="https://portal.onesa.eu/admin">Portal Admin</a>'
            if environment == "production"
            else ""
        )
        heading = title if title == "Internal Documents" else title + " · Internal Documents"
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<link rel="icon" href="/brand/onesa-docs.svg"><title>'
            + html.escape(heading)
            + "</title><style>" + STYLE + "</style>"
            '<a class="skip" href="#main">Skip to content</a>'
            '<header><nav aria-label="Onesa Intranet"><a class="brand" href="/">'
            '<img src="/brand/onesa-docs.svg" alt="" width="28" height="28">Internal Documents</a>'
            + intranet
            + (SIGN_OUT if signed_in else "")
            + '</nav></header><main id="main">'
            + body
            + "</main></html>"
        )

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
        elif status == 404:
            title, message = "Page not found", "This address is not an Internal Documents page."
        elif status == 400 and detail == EXPIRED_SIGN_IN:
            title = "Sign-in expired"
            message = "This sign-in attempt expired or was already used. Start again to continue."
            if not signed_in:
                actions = '<a class="button primary" href="/sign-in">Sign in again</a>' + actions
        elif status == 401:
            title, message = "Sign in to Internal Documents", "Sign in to continue."
            actions = '<a class="button primary" href="/sign-in">Sign in</a>'
        elif status == 403 and detail == "Product access required":
            title = "Internal Documents access requires approval"
            message = (
                "Your Onesa account doesn't have Internal Documents access yet. If you requested "
                "access, wait for your Onesa administrator to review it."
            )
            # Home would only show this page again; offer to switch accounts.
            actions = SIGN_OUT if signed_in else ""
        elif status == 403 and detail == "Document editor required":
            title, message = "Editing not available", "You can read this document, but your account can't edit it."
        elif status == 403:
            title, message = "Request blocked", "Return to Internal Documents and try again."
        elif status == 413:
            title, message = "Draft too large", "Shorten the document text and save again."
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
            response = begin_sign_in(row["destination"], reuse_session=True)
        else:
            response = RedirectResponse("/sign-in?" + urlencode({"next": "/"}), 303)
        response.delete_cookie(REGISTRATION, secure=True, httponly=True, samesite="lax")
        return response

    @app.get("/sign-in")
    def sign_in(next: str = "/", prompt: str = ""):
        # prompt=login asks for credentials again, so signing back in after
        # signing out never silently reuses the previous person's session.
        if prompt not in ("", "login"):
            raise HTTPException(400, "Unsupported sign-in option")
        return begin_sign_in(next, prompt=prompt)

    def begin_sign_in(destination, *, reuse_session=False, prompt="", pending=None):
        target = safe_destination(destination)
        state, binding, verifier, nonce = [secrets.token_urlsafe(36) for _ in range(4)]
        with catalog.connection(database) as db:
            db.execute("DELETE FROM challenges WHERE expires<=?", (clock(),))
            # Keep lapsed sessions for the renewal grace period only.
            db.execute("DELETE FROM sessions WHERE expires<=?", (clock() - RENEWAL_GRACE,))
            db.execute("DELETE FROM pending_drafts WHERE expires<=?", (clock(),))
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
            "scope": "openid",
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
            raise HTTPException(400, EXPIRED_SIGN_IN)
        retry = (
            '<div class="actions"><a class="button primary" href="/sign-in?'
            + html.escape(urlencode({"next": tx["destination"]}))
            + '">Retry sign-in for this document</a>'
            + '<a class="button" href="/register?' + html.escape(urlencode({"next": tx["destination"]}))
            + '">Sign up</a><a class="button" href="/register?'
            + html.escape(urlencode({"audience": "admin", "next": tx["destination"]}))
            + '">Request administrator access</a></div>'
        )

        def sign_in_problem(title, message, status):
            result = page(title, f"<h1>{title}</h1><p>{message}</p>" + retry)
            result.status_code = status
            result.delete_cookie(STATE, secure=True, httponly=True, samesite="lax")
            return result

        def approval_required():
            return sign_in_problem(
                "Internal Documents access requires approval",
                "If you requested access, wait for your Onesa administrator to review it. "
                "If your access is already approved, try signing in again.",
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
        with catalog.connection(database) as db:
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (hash_value(session), tokens["access_token"], access["exp"]),
            )
            pending = db.execute(
                "SELECT * FROM pending_drafts WHERE challenge=? AND expires>?",
                (hash_value(state), clock()),
            ).fetchone()
        destination = tx["destination"]
        if pending:
            destination = finish_pending_draft(pending, uid, access) or destination
        result = RedirectResponse(destination, 303)
        result.delete_cookie(STATE, secure=True, httponly=True, samesite="lax")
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

    def bounded_search_query(query):
        if len(query) > 256:
            raise HTTPException(422, "Search query too long")
        return query

    @app.get("/api/documents")
    def find(request: Request, q: str = ""):
        uid = identity(request)
        q = bounded_search_query(q)
        with catalog.connection(database) as db:
            return catalog.search(db, uid, q, request.state.engineering_only)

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
        return load_doc(request, identity(request), key)

    @app.get("/api/documents/{key}/revisions")
    def revisions(request: Request, key: str):
        return load_doc(request, identity(request), key)["revisions"]

    @app.get("/api/attachments/{key}")
    def attachment(request: Request, key: str):
        uid = identity(request)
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

    def text_fields(title, body, *, editable):
        state = "" if editable else " readonly"
        return (
            '<label>Title <input name="title" required' + state + ' value="'
            + html.escape(title, quote=True)
            + '"></label><label>Document text <textarea name="body" rows="16"' + state + ">"
            + html.escape(body)
            + "</textarea></label>"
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
            if len(chunks) + len(chunk) > 2_100_000:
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
        chunks = bytearray()
        async for chunk in request.stream():
            if len(chunks) + len(chunk) > 2_100_000:
                raise HTTPException(413, "Draft too large")
            chunks.extend(chunk)
        try:
            form = parse_qs(
                chunks.decode("utf-8"), max_num_fields=3, keep_blank_values=True,
                strict_parsing=True, errors="strict",
            )
            payload = Draft(
                **{k: form[k][0] for k in ("base_revision", "title", "body")}
            )
        except (KeyError, ValueError):
            raise HTTPException(422, "Invalid draft")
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
                            rec["bookmark"], pending={"principal": author, "document": key, **unsaved},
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
                """SELECT * FROM pending_drafts WHERE principal=? AND challenge IS NULL AND expires>?
                   ORDER BY created DESC""",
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
    def index(request: Request, q: str = ""):
        if not request.cookies.get(SESSION) and not request.headers.get("authorization"):
            return page(
                "Internal Documents",
                "<h1>Internal Documents</h1>"
                "<p>Onesa team members with approved access can find company documents, "
                "read revision history, and download files they have permission to use.</p>"
                '<div class="actions"><a class="button primary" href="/sign-in">Sign in</a>'
                '<a class="button" href="/register">Sign up</a></div>',
            )
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        q = bounded_search_query(q)
        with catalog.connection(database) as db:
            rows = catalog.search(db, uid, q, request.state.engineering_only)
        entries = "".join(
            '<li><a href="'
            + html.escape(row["bookmark"])
            + '">'
            + html.escape(row["title"])
            + "</a><small>"
            + html.escape(shelf(row))
            + "</small></li>"
            for row in rows
        )
        administrator_link = (
            '<p><a href="'
            + html.escape(account_origin + "/admin?product=internal-documents", quote=True)
            + '">Manage Onesa administrators</a></p>'
            if isinstance(request.state.docs_roles, list)
            and any(role in ("admin", "administrator") for role in request.state.docs_roles)
            else ""
        )
        count = str(len(rows)) + (" document" if len(rows) == 1 else " documents")
        if entries and q:
            listing = (
                '<p class="meta" role="status">' + count + " match “" + html.escape(q)
                + '”. <a href="/">Clear search</a></p><ul class="documents">' + entries + "</ul>"
            )
        elif entries:
            listing = (
                '<p class="meta">' + count + ' shared with you</p><ul class="documents">' + entries + "</ul>"
            )
        elif q:
            listing = (
                '<p role="status">No matching documents for “' + html.escape(q) + "”.</p>"
                '<p>Try fewer or different words. Search looks at titles, collections, products '
                'and document text. <a href="/">Show all documents</a></p>'
            )
        else:
            listing = (
                "<p>No documents are shared with you yet. "
                "Ask a document owner to give your Onesa account access.</p>"
            )
        return page(
            "Internal Documents",
            '<h1>Internal Documents</h1>'
            + administrator_link
            + '<form role="search"><label>Search documents <input type="search" name="q" value="'
            + html.escape(q, quote=True)
            + '"></label><button>Search</button></form>'
            + listing,
            signed_in=True,
        )

    @app.get("/docs/{bookmark:path}")
    def preview(request: Request, bookmark: str, draft: str = "", start: str = ""):
        uid = web_identity(request)
        if isinstance(uid, Response):
            return uid
        rec = load_doc(request, uid, "/docs/" + bookmark, True)
        can_edit = rec["permission"] == "edit" and may_edit(request)
        own_draft = unsaved = None
        if can_edit:
            with catalog.connection(database) as db:
                own_draft = catalog.latest_draft(db, uid, rec["id"])
                unsaved = db.execute(
                    """SELECT created FROM pending_drafts WHERE principal=? AND document=?
                       AND challenge IS NULL AND expires>? ORDER BY created DESC LIMIT 1""",
                    (uid, rec["id"], clock()),
                ).fetchone()
        history = "".join(
            "<li>Revision " + html.escape(revision["id"])
            + (" (current)" if revision["id"] == rec["revision"] else "")
            + "<small>" + html.escape(when(revision["created"], with_time=True)) + " · by "
            + html.escape(person(revision["author"], uid)) + "</small></li>"
            for revision in rec["revisions"]
        )
        links = "".join(
            '<li><a download href="/api/attachments/'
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
        provenance = (
            (
                '<p><a rel="noreferrer" href="'
                + html.escape(rec["source"], quote=True)
                + '">View the approved source</a></p>'
            )
            if rec["source"]
            else ""
        )
        notices = ""
        if can_edit and draft == "saved" and own_draft:
            notices += (
                '<div class="notice success" role="status"><p><strong>Draft saved.</strong> '
                "Readers keep seeing the published version until your draft is approved.</p></div>"
            )
        if unsaved:
            notices += (
                '<div class="notice warning"><p>You have changes to this document that weren\'t saved. '
                '<a href="/drafts/recovered">Review your unsaved changes</a></p></div>'
            )
        editor = ""
        if can_edit:
            continuing = own_draft and start != "published"
            source = own_draft if continuing else rec
            draft_note = ""
            if continuing:
                draft_note = (
                    '<div class="notice"><p>You\'re continuing your draft saved '
                    + html.escape(when(own_draft["created"], with_time=True))
                    + '. <a href="?start=published#edit">Start again from the published version</a></p>'
                )
                saved_at, published_at = parse_time(own_draft["created"]), parse_time(rec["created"])
                if saved_at and published_at and saved_at < published_at:
                    draft_note += (
                        "<p>A newer version was published after you saved this draft. "
                        "Check the published text above before you save.</p>"
                    )
                draft_note += "</div>"
            editor = (
                '<section class="editor" aria-labelledby="edit"><h2 id="edit">Edit a draft</h2>'
                + draft_note
                + '<form method="post" action="/edit/'
                + quote(rec["id"], safe="")
                + '"><input type="hidden" name="base_revision" value="'
                + html.escape(rec["revision"], quote=True)
                + '">'
                + text_fields(source["title"], source["body"], editable=True)
                + '<p class="hint">Readers keep seeing the published version until your draft is approved.</p>'
                '<button class="primary">Save draft</button></form></section>'
            )
        return page(
            rec["title"],
            "<article><p class=\"meta\">"
            + html.escape(shelf(rec))
            + "</p><h1>"
            + html.escape(rec["title"])
            + "</h1><p class=\"meta\">Updated "
            + html.escape(when(rec["created"]))
            + " · Revision "
            + html.escape(rec["revision"])
            + "</p>"
            + notices
            + "<pre>"
            + html.escape(rec["body"])
            + "</pre>"
            + files
            + provenance
            + "<details><summary>Approved revision history ("
            + str(len(rec["revisions"]))
            + ")</summary><ol>"
            + history
            + "</ol></details></article>"
            + editor,
            signed_in=True,
        )

    return app
