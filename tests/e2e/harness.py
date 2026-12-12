"""Run Internal Documents locally with synthetic records and a stand-in sign-in.

This is a test fixture only. It never contacts Onesa Identity, uses no real
records and refuses production settings. Start it from the repository root:

    python tests/e2e/harness.py

Internal Documents: https://localhost:8443 (self-signed certificate)
Stand-in identity and account service: https://localhost:8444

HARNESS_TOKEN_SECONDS sets the default access-token lifetime (300, as in
production). A browser cookie ``idp-ttl`` overrides it per sign-in, so a test
can let a session expire in seconds.
"""

import asyncio
import datetime
import hashlib
import html
import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode

import jwt
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from internal_documents import catalog  # noqa: E402
from internal_documents.app import create  # noqa: E402
from internal_documents.oidc import PRODUCT, PRODUCTS, UID, Keys  # noqa: E402

PORT = int(os.environ.get("HARNESS_PORT", "8443"))
IDP_PORT = int(os.environ.get("HARNESS_IDP_PORT", "8444"))
TOKEN_SECONDS = int(os.environ.get("HARNESS_TOKEN_SECONDS", "300"))
ORIGIN = f"https://localhost:{PORT}"
IDP = f"https://localhost:{IDP_PORT}"
AUDIENCE = "https://api.docs.onesa.eu"
CLIENT = "docs-local-fixture"
ROLES = "https://onesa.eu/claims/roles"

# Synthetic people. None of these identifiers exist in Onesa Identity.
USERS = {
    "reader": ("11111111-1111-4111-8111-111111111111", ["viewer"], [PRODUCT], "Reader with access to most documents"),
    "editor": ("22222222-2222-4222-8222-222222222222", ["editor"], [PRODUCT], "Editor of engineering and IT documents"),
    "admin": ("33333333-3333-4333-8333-333333333333", ["administrator"], [PRODUCT], "Documents administrator"),
    "newcomer": ("44444444-4444-4444-8444-444444444444", ["viewer"], [PRODUCT], "Approved, nothing shared yet"),
    "pending": ("55555555-5555-4555-8555-555555555555", ["viewer"], [], "Waiting for Internal Documents approval"),
}
READER, EDITOR, ADMIN = (USERS[name][0] for name in ("reader", "editor", "admin"))
# Synthetic display names; the addresses use the reserved example.test domain.
NAMES = {"reader": "Rita Reader", "editor": "Eddie Editor", "admin": "Ada Admin",
         "newcomer": "Nico Newcomer", "pending": "Pat Pending"}

OVERVIEW = """# Smart Farmer system overview

Smart Farmer helps cooperatives record **field visits**, plan inputs and share
advice with farmers who work offline for days at a time.

## Components

| Component | Runs on | Owner |
| --- | --- | --- |
| Field app | Android 10 and later | Mobile team |
| Sync service | Oracle VM, Docker Compose | Platform team |
| Advice library | Internal Documents | Agronomy |

## Data flow

1. The field app stores each visit locally.
2. When a connection returns, the app sends visits to the sync service.
3. The sync service confirms each record with a receipt number.

> Visits are never deleted on the phone until the receipt arrives.

### Configuration

```yaml
sync:
  batch_size: 50
  retry_after_seconds: 30
```

See the [release checklist](/docs/operations/it/laptop-setup) before a field
pilot, and keep the `sync.batch_size` below 100.
"""

RUNBOOK = """# Production line restart

Use this runbook after a planned stop or a power cut on line 2.

## Before you start

- Confirm the line supervisor has cleared the area.
- Check that the emergency stop is released.
- Have the shift log open.

## Steps

1. Switch the main isolator to **On**.
2. Start the conveyor controller and wait for the green status light.
3. Run the dry cycle for two minutes.
4. Record the restart time in the shift log.

## If the controller shows a fault

Write down the fault code, stop the restart and call the maintenance lead.
"""

VERIFICATION = json.dumps(
    {"checked": "2026-12-01", "result": "passed", "documents_without_classification": 0}, indent=2
)

API = json.dumps(
    {
        "openapi": "3.1.0",
        "info": {"title": "AI Platform inference API", "version": "2026.12"},
        "paths": {
            "/v1/generate": {"post": {"summary": "Generate a completion", "responses": {"200": {"description": "Generated text"}}}},
            "/v1/health": {"get": {"summary": "Service health", "responses": {"200": {"description": "Healthy"}}}},
        },
    },
    indent=2,
)

FLIGHT = """sequenceDiagram
    participant Pilot
    participant GroundStation
    participant Drone
    Pilot->>GroundStation: Upload mission
    GroundStation->>Drone: Send waypoints
    Drone-->>GroundStation: Acknowledge
    Drone-->>Pilot: Telemetry every second
"""

REMOTE = """# Remote work policy

Onesa staff may work remotely up to three days a week, agreed with their manager.

## Equipment

Use your Onesa laptop and a private network. Public Wi-Fi needs the company VPN.

## Working hours

Core hours are 10:00 to 15:00 CET. Outside core hours, plan your day with your team.
"""

FIRST_WEEK = """# Your first week at Onesa

Welcome! This page lists what happens in your first five days.

- **Day 1:** meet your manager and collect your laptop.
- **Day 2:** set up your Onesa account and authenticator.
- **Day 3:** read the security and privacy guides.
- **Day 4:** shadow a colleague on your team.
- **Day 5:** agree your first goals.
"""

LAPTOP = """# Laptop setup checklist

- [ ] Turn on disk encryption.
- [ ] Sign in to your Onesa account and add an authenticator.
- [ ] Install the approved browser and password manager.
- [ ] Join the company VPN.

Ask IT in the staff channel if a step fails.
"""

LOGISTICS = "# Smart Logistics data model\n\n" + "\n\n".join(
    f"## {name}\n\n"
    + (
        f"The {name.lower()} record links shipments, vehicles and depots. "
        "Each record keeps the identifiers it was created with, so drivers and "
        "dispatchers can match paper notes to the system after a network outage. "
        "Updates are append-only and every change carries the person and time. "
    )
    * 3
    for name in ("Shipment", "Vehicle", "Depot", "Route", "Proof of delivery", "Exception")
)


def revision(rid, title, body, created, author=EDITOR, attachments=()):
    return {
        "id": rid,
        "title": title,
        "body": body,
        "source_url": "https://git.example.test/onesa/" + hashlib.sha1(rid.encode() + title.encode()).hexdigest(),
        "created": created,
        "author": author,
        "approved": True,
        "attachments": list(attachments),
    }


def documents(objects):
    def attachment(aid, name, content):
        digest = hashlib.sha256(content).hexdigest()
        objects[digest] = content
        return {"id": aid, "sha256": digest, "name": name}

    def grants(read=(), edit=()):
        return [{"user_id": uid, "permission": "read"} for uid in read] + [
            {"user_id": uid, "permission": "edit"} for uid in edit
        ]

    return [
        {
            "id": "farmer-overview",
            "collection": "engineering",
            "product": "Smart Farmer",
            "discipline": "architecture",
            "author": EDITOR,
            "bookmark": "/docs/smart-farmer/architecture/SYSTEM_OVERVIEW",
            "current": "02",
            "revisions": [
                revision("01", "Smart Farmer overview", "# Smart Farmer overview\n\nFirst approved outline.", "2026-09-02T09:15:00Z"),
                revision(
                    "02", "Smart Farmer system overview", OVERVIEW, "2026-11-18T14:40:00Z", author=ADMIN,
                    attachments=[
                        attachment("farmer-context", "Smart Farmer context diagram.pdf", b"%PDF-1.4\n% synthetic fixture\n" + b"0" * 48_000),
                        attachment("farmer-sizing", "sync-sizing.xlsx", b"PK synthetic workbook" + b"1" * 1_200),
                    ],
                ),
            ],
            "grants": grants(read=[READER], edit=[EDITOR, ADMIN]),
        },
        {
            "id": "factory-restart",
            "collection": "engineering",
            "product": "Smart Factory",
            "discipline": "operations",
            "author": EDITOR,
            "bookmark": "/docs/smart-factory/runbooks/LINE_RESTART",
            "current": "r3",
            "revisions": [revision("r3", "Production line restart runbook", RUNBOOK, "2026-12-01T07:05:00Z")],
            "grants": grants(read=[READER], edit=[EDITOR, ADMIN]),
        },
        {
            "id": "ai-api",
            "collection": "engineering",
            "product": "Onesa AI Platform",
            "discipline": "interfaces",
            "author": ADMIN,
            "bookmark": "/docs/ai-platform/api/openapi.json",
            "current": "v7",
            "revisions": [revision("v7", "AI Platform API description", API, "2026-11-30T16:00:00Z", author=ADMIN)],
            "grants": grants(read=[READER, EDITOR], edit=[ADMIN]),
        },
        {
            "id": "drone-flight",
            "collection": "engineering",
            "product": "Onesa Drone",
            "discipline": "architecture",
            "author": ADMIN,
            "bookmark": "/docs/drone/architecture/flight-control.mmd",
            "current": "1",
            "revisions": [revision("1", "Flight control sequence", FLIGHT, "2026-10-21T11:30:00Z", author=ADMIN)],
            "grants": grants(read=[READER], edit=[ADMIN]),
        },
        {
            "id": "logistics-model",
            "collection": "engineering",
            "product": "Smart Logistics",
            "discipline": "architecture",
            "author": ADMIN,
            "bookmark": "/docs/smart-logistics/architecture/DATA_MODEL",
            "current": "4",
            "revisions": [revision("4", "Smart Logistics data model", LOGISTICS, "2026-11-05T10:00:00Z", author=ADMIN)],
            "grants": grants(read=[READER], edit=[ADMIN]),
        },
        {
            "id": "hr-remote",
            "collection": "hr",
            "product": "Company",
            "discipline": "policies",
            "author": ADMIN,
            "bookmark": "/docs/hr/handbook/remote-work",
            "current": "2026-1",
            "revisions": [revision("2026-1", "Remote work policy", REMOTE, "2026-07-01T08:00:00Z", author=ADMIN)],
            "grants": grants(read=[READER], edit=[ADMIN]),
        },
        {
            "id": "hr-first-week",
            "collection": "hr",
            "product": "Company",
            "discipline": "onboarding",
            "author": ADMIN,
            "bookmark": "/docs/hr/onboarding/first-week",
            "current": "3",
            "revisions": [revision("3", "Your first week at Onesa", FIRST_WEEK, "2026-10-01T08:00:00Z", author=ADMIN)],
            "grants": grants(read=[READER, EDITOR], edit=[ADMIN]),
        },
        {
            "id": "it-laptop",
            "collection": "operations",
            "product": "Company",
            "discipline": "IT",
            "author": EDITOR,
            "bookmark": "/docs/operations/it/laptop-setup",
            "current": "5",
            "revisions": [revision("5", "Laptop setup checklist", LAPTOP, "2026-11-25T13:20:00Z")],
            "grants": grants(read=[READER], edit=[EDITOR, ADMIN]),
        },
        {
            # A real-length file name with no spaces, as many imported documents have.
            "id": "it-verification",
            "collection": "operations",
            "product": "Company",
            "discipline": "IT",
            "author": ADMIN,
            "bookmark": "/docs/operations/it/DOCUMENTATION_SECURITY_VERIFICATION.json",
            "current": "1",
            "revisions": [
                revision("1", "DOCUMENTATION_SECURITY_VERIFICATION.json", VERIFICATION, "2026-12-01T09:00:00Z", author=ADMIN)
            ],
            "grants": grants(read=[READER], edit=[ADMIN]),
        },
    ]


def seed(directory):
    objects = {}
    docs = documents(objects)
    (directory / "objects").mkdir(exist_ok=True)
    for digest, content in objects.items():
        (directory / "objects" / digest).write_bytes(content)
    manifest = {
        "schema": 1,
        "expected_counts": {
            "documents": len(docs),
            "revisions": sum(len(d["revisions"]) for d in docs),
            "attachments": sum(len(r["attachments"]) for d in docs for r in d["revisions"]),
            "grants": sum(len(d["grants"]) for d in docs),
        },
        "documents": docs,
    }
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest))
    catalog.initialize(directory / "documents.sqlite")
    catalog.import_snapshot(
        directory / "documents.sqlite", path, hashlib.sha256(path.read_bytes()).hexdigest()
    )


def certificate(directory):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_file, cert_file = directory / "tls-key.pem", directory / "tls-cert.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(key_file), str(cert_file)


def build(directory):
    signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signer.public_key()))
    jwk.update(kid="local-fixture", alg="RS256", use="sig")
    codes = {}

    def sign(claims):
        return jwt.encode(claims, signer, algorithm="RS256", headers={"kid": "local-fixture"})

    def exchange(code, verifier):
        grant = codes.pop(code, None)
        if not grant:
            raise ValueError("Unknown fixture code")
        name, nonce, ttl = grant
        uid, roles, products, _ = USERS[name]
        now = int(time.time())
        base = {"iss": IDP + "/", "sub": "fixture|" + name, "iat": now, "exp": now + ttl}
        return {
            "access_token": sign({**base, "aud": AUDIENCE, UID: uid, ROLES: roles, PRODUCTS: products}),
            "id_token": sign({
                **base, "aud": CLIENT, "nonce": nonce,
                "name": NAMES[name], "email": name + "@example.test", "email_verified": True,
            }),
        }

    docs = create(
        {
            "DOCS_ENVIRONMENT": "staging",
            "DOCS_ORIGIN": ORIGIN,
            "DOCS_ISSUER": IDP,
            "DOCS_ACCOUNT_ORIGIN": IDP,
            "DOCS_AUDIENCE": AUDIENCE,
            "DOCS_CLIENT_ID": CLIENT,
            "DOCS_CLIENT_SECRET": "local-fixture-only",
            "DOCS_DATA": str(directory),
            "DOCS_AUTH0_LOGOUT_ENABLED": os.environ.get("HARNESS_PROVIDER_LOGOUT", "false"),
        },
        keys=Keys(IDP + "/", directory, fetch=lambda: {"keys": [jwk]}),
        exchange=exchange,
    )

    idp = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def shell(title, body):
        return HTMLResponse(
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>'
            + html.escape(title)
            + "</title><style>body{font:1rem/1.5 system-ui;max-width:32rem;margin:3rem auto;padding:0 1rem}"
            "a,button{display:block;margin:.5rem 0;padding:.75rem 1rem;border:1px solid #888;border-radius:.5rem;"
            "background:none;font:inherit;text-align:left;width:100%;color:inherit;text-decoration:none}"
            "small{display:block;color:#555}</style><main><p><strong>Local test sign-in.</strong> "
            "This stand-in is not Onesa Identity and holds only synthetic people.</p>" + body + "</main></html>"
        )

    def finish(redirect_uri, state, nonce, name, ttl):
        code = secrets.token_urlsafe(16)
        codes[code] = (name, nonce, ttl)
        response = RedirectResponse(redirect_uri + "?" + urlencode({"code": code, "state": state}), 302)
        response.set_cookie("idp-user", name, secure=True, httponly=True, samesite="lax")
        return response

    @idp.get("/authorize")
    def authorize(request: Request, redirect_uri: str, state: str, nonce: str, prompt: str = ""):
        if redirect_uri != ORIGIN + "/callback":
            raise HTTPException(400, "Unregistered callback")
        ttl = int(request.cookies.get("idp-ttl", TOKEN_SECONDS))
        remembered = request.cookies.get("idp-user")
        if remembered in USERS and prompt != "login":
            return finish(redirect_uri, state, nonce, remembered, ttl)
        if prompt == "none":
            return RedirectResponse(redirect_uri + "?" + urlencode({"error": "login_required", "state": state}), 302)
        choices = "".join(
            '<a href="/authorize/choose?'
            + html.escape(urlencode({"user": name, "redirect_uri": redirect_uri, "state": state, "nonce": nonce}))
            + '">Continue as '
            + name
            + "<small>"
            + html.escape(description)
            + "</small></a>"
            for name, (_, _, _, description) in USERS.items()
        )
        return shell("Sign in", "<h1>Choose a test person</h1>" + choices)

    @idp.get("/authorize/choose")
    def choose(request: Request, user: str, redirect_uri: str, state: str, nonce: str):
        if user not in USERS or redirect_uri != ORIGIN + "/callback":
            raise HTTPException(400, "Unknown fixture")
        return finish(redirect_uri, state, nonce, user, int(request.cookies.get("idp-ttl", TOKEN_SECONDS)))

    @idp.get("/oidc/logout")
    def logout(post_logout_redirect_uri: str):
        if post_logout_redirect_uri != ORIGIN + "/signed-out":
            raise HTTPException(400, "Unregistered logout return")
        response = RedirectResponse(post_logout_redirect_uri, 302)
        response.delete_cookie("idp-user", secure=True, httponly=True, samesite="lax")
        return response

    @idp.get("/.well-known/jwks.json")
    def jwks():
        return {"keys": [jwk]}

    @idp.get("/register")
    def register(audience: str = "user"):
        return shell(
            "Create your Onesa account",
            "<h1>Create your Onesa account</h1><p>Stand-in registration for "
            + html.escape(audience)
            + ' access.</p><a href="' + ORIGIN + '/registration/return">Return to Internal Documents</a>',
        )

    @idp.get("/{path:path}")
    def account_page(path: str):
        return shell("Onesa account", "<h1>Onesa account</h1><p>Stand-in page for /" + html.escape(path) + ".</p>")

    return docs, idp


async def serve(directory):
    key_file, cert_file = certificate(directory)
    docs, idp = build(directory)
    servers = [
        uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                      ssl_keyfile=key_file, ssl_certfile=cert_file))
        for app, port in ((docs, PORT), (idp, IDP_PORT))
    ]
    print(f"Internal Documents fixture: {ORIGIN}", flush=True)
    await asyncio.gather(*(server.serve() for server in servers))


def main():
    with tempfile.TemporaryDirectory(prefix="docs-fixture-") as name:
        directory = Path(name)
        os.chmod(directory, 0o700)
        seed(directory)
        asyncio.run(serve(directory))


if __name__ == "__main__":
    main()
