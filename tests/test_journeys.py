import base64
import hashlib
import json
import re
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from internal_documents import catalog
from internal_documents.app import create
from internal_documents.__main__ import run as import_cli
from internal_documents.oidc import PRODUCT, PRODUCTS, UID, Keys

ISS = "https://identity.example.test/"
AUD = "https://api.docs.onesa.eu"
WEB = "https://docs.example.test"
EDITOR = "12345678-0000-4000-b000-000000000001"
PORTAL = "12345678-0000-4000-b000-000000000002"
MEMBER = "12345678-0000-4000-b000-000000000003"
ADMIN = "12345678-0000-4000-b000-000000000004"
REVIEWER = "12345678-0000-4000-b000-000000000005"
BOOKMARK = "/docs/architecture/ONESA_DESIGN_SYSTEM"


class Journeys(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwk = json.loads(
            jwt.algorithms.RSAAlgorithm.to_jwk(self.signer.public_key())
        )
        self.jwk.update(kid="fixture", alg="RS256", use="sig")
        self.online = True
        # The person the stand-in provider signs in at the next callback.
        self.signer_uid = MEMBER
        # Extra ID token claims (name, email) per person.
        self.profiles = {}
        self.cfg = {
            "DOCS_ISSUER": ISS,
            "DOCS_ORIGIN": WEB,
            "DOCS_AUDIENCE": AUD,
            "DOCS_CLIENT_ID": "docs-web",
            "DOCS_CLIENT_SECRET": "in-memory-fixture",
            "DOCS_DATA": self.tmp.name,
            "DOCS_ENVIRONMENT": "staging",
        }
        self.client = self.start()
        self.database = self.root / "documents.sqlite"
        self.attachment = b"Drawing bytes"
        sha = hashlib.sha256(self.attachment).hexdigest()
        (self.root / "objects").mkdir()
        (self.root / "objects" / sha).write_bytes(self.attachment)
        rev = {
            "id": "02",
            "title": "Test pump drawing",
            "body": "Approved content",
            "source_url": "https://github.com/DruHustle/example/blob/"
            + "a" * 40
            + "/drawing",
            "created": "2026-10-15T08:00:00Z",
            "author": EDITOR,
            "approved": True,
            "attachments": [{"id": "drawing42", "sha256": sha, "name": "drawing.pdf"}],
        }
        self.batch = {
            "schema": 1,
            # This fixture represents a legacy engineering-only export. New
            # imports must classify every document explicitly.
            "legacy_engineering": True,
            "expected_counts": {
                "documents": 1,
                "revisions": 1,
                "grants": 2,
                "attachments": 1,
            },
            "documents": [
                {
                    "id": "old-42",
                    "product": "farmer",
                    "discipline": "drawings",
                    "author": EDITOR,
                    "bookmark": BOOKMARK,
                    "current": "02",
                    "revisions": [rev],
                    "grants": [
                        {"user_id": EDITOR, "permission": "edit"},
                        {"user_id": MEMBER, "permission": "read"},
                    ],
                }
            ],
        }
        self.upload()

    def upload(self):
        return self.upload_batch(self.batch)

    def upload_batch(self, batch):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps(batch))
        return catalog.import_snapshot(
            self.database, manifest, hashlib.sha256(manifest.read_bytes()).hexdigest()
        )

    def remote(self):
        if not self.online:
            raise httpx.ConnectError("fixture offline")
        return {"keys": [self.jwk]}

    def token(
        self, uid=MEMBER, aud=AUD, sub="provider|member", products=None, **overrides
    ):
        now = int(time.time())
        claims = {
            "iss": ISS,
            "sub": sub,
            "iat": now,
            "exp": now + 300,
            "aud": aud,
            UID: uid,
            "https://onesa.eu/claims/roles": {EDITOR: ["editor"], REVIEWER: ["administrator"]}.get(uid, ["viewer"]),
            PRODUCTS: [PRODUCT] if products is None else products,
        }
        claims.update(overrides)
        return jwt.encode(
            claims, self.signer, algorithm="RS256", headers={"kid": "fixture"}
        )

    def exchange(self, code, verifier):
        if not self.online:
            raise httpx.ConnectError("fixture offline")
        got = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        self.assertEqual(got, self.auth["code_challenge"][0])
        self.assertEqual(code, "fixture-code")
        return {
            "access_token": self.token(self.signer_uid),
            "id_token": self.token(
                self.signer_uid, aud="docs-web", nonce=self.auth["nonce"][0],
                **self.profiles.get(self.signer_uid, {}),
            ),
        }

    def start(self):
        self.keys = Keys(ISS, self.root, fetch=self.remote)
        client = TestClient(
            create(self.cfg, keys=self.keys, exchange=self.exchange),
            base_url=WEB,
            follow_redirects=False,
        )
        self.addCleanup(client.close)
        return client

    def bearer(self, uid=MEMBER, **kwargs):
        return {"Authorization": "Bearer " + self.token(uid, **kwargs)}

    def initiate(self, destination):
        entry = self.client.get(destination)
        self.assertEqual(entry.status_code, 303)
        start = self.client.get(entry.headers["location"])
        self.assertEqual(
            urlsplit(start.headers["location"]).netloc, "identity.example.test"
        )
        self.auth = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertEqual(self.auth["code_challenge_method"], ["S256"])
        return "/callback?code=fixture-code&state=" + self.auth["state"][0]

    def test_signed_out_home_shows_only_the_internal_documents_overview(self):
        with patch("internal_documents.app.catalog.connection", side_effect=AssertionError):
            guest = self.client.get("/")
        self.assertEqual(guest.status_code, 200)
        self.assertEqual(guest.headers["cache-control"], "private, no-store, no-transform")
        self.assertNotIn("set-cookie", guest.headers)
        self.assertIn('<h1>Your team’s <span class="nw">know-how</span>, on hand</h1>', guest.text)
        self.assertIn("Designs, runbooks and policies for Onesa staff.", guest.text)
        self.assertIn("<h2>Find what you need</h2><p>Search every document shared with you.</p>", guest.text)
        self.assertEqual(guest.text.count('<svg aria-hidden="true" focusable="false"'), 3)
        self.assertIn("<title>Internal Documents</title>", guest.text)
        self.assertIn("a code from your authenticator app", guest.text)
        self.assertIn('href="/help">How access works</a>', guest.text)
        self.assertIn('href="/sign-in">Sign in</a>', guest.text)
        self.assertIn('href="/register">Sign up</a>', guest.text)
        self.assertNotIn("https://portal.onesa.eu/admin", guest.text)
        for private_value in (BOOKMARK, "Test pump drawing", "drawing.pdf", "Manage Onesa administrators"):
            self.assertNotIn(private_value, guest.text)
        self.assertEqual(self.client.get("/api/documents").status_code, 401)
        self.assertEqual(self.client.get(BOOKMARK).status_code, 303)

    def test_registration_returns_user_or_admin_to_original_private_bookmark(self):
        bookmark = "/docs/engineering/qualification"
        for audience in ("user", "admin"):
            self.client.cookies.clear()
            start = self.client.get("/register", params={"audience": audience, "next": bookmark})
            self.assertEqual(start.status_code, 303)
            address = urlsplit(start.headers["location"])
            self.assertEqual(address.path, "/register")
            self.assertEqual(parse_qs(address.query), {
                "product": ["internal-documents"], "platform": ["web"], "audience": [audience],
            })
            self.assertNotIn(bookmark, start.headers["location"])
            unbound = self.start().get("/registration/return")
            self.assertEqual(parse_qs(urlsplit(unbound.headers["location"]).query)["next"], ["/"])
            resume = self.client.get("/registration/return")
            self.assertEqual(resume.status_code, 303)
            authorization = urlsplit(resume.headers["location"])
            self.assertEqual(authorization.netloc, "identity.example.test")
            self.assertEqual(authorization.path, "/authorize")
            self.auth = parse_qs(authorization.query)
            self.assertEqual(self.auth["prompt"], ["none"])
            self.assertEqual(self.auth["code_challenge_method"], ["S256"])
            self.assertEqual(self.client.get("/api/documents").status_code, 401)
            approved = self.client.get("/callback", params={
                "code": "fixture-code", "state": self.auth["state"][0],
            })
            self.assertEqual(approved.status_code, 303)
            self.assertEqual(approved.headers["location"], bookmark)
            self.assertEqual(self.client.get("/api/documents").status_code, 200)
            replay = self.client.get("/registration/return")
            self.assertEqual(parse_qs(urlsplit(replay.headers["location"]).query)["next"], ["/"])
            interactive = self.client.get("/sign-in", params={"registration": "complete"})
            self.assertNotIn("prompt", parse_qs(urlsplit(interactive.headers["location"]).query))
        self.assertEqual(self.client.get("/register", params={"next": "https://other.example/"}).status_code, 400)

    def test_interrupted_signup_keeps_a_local_interactive_retry_to_the_bookmark(self):
        for error, description, status, heading in (
            ("access_denied", "Onesa access is unavailable for this application.",
             403, "Internal Documents access requires approval"),
            ("login_required", "<script>fixture message</script>", 200, "Sign in to Internal Documents"),
        ):
            with self.subTest(error=error):
                self.client.get("/register", params={"next": BOOKMARK})
                resume = self.client.get("/registration/return")
                auth = parse_qs(urlsplit(resume.headers["location"]).query)
                self.assertEqual(auth["prompt"], ["none"])
                callback = self.client.get("/callback", params={
                    "state": auth["state"][0], "error": error, "error_description": description,
                })
                self.assertEqual(callback.status_code, status)
                self.assertIn(heading, callback.text)
                self.assertNotIn(description, callback.text)
                self.assertEqual(self.client.get("/api/documents").status_code, 401)
                retry_path = "/sign-in?next=%2Fdocs%2Farchitecture%2FONESA_DESIGN_SYSTEM"
                self.assertIn(f'href="{retry_path}"', callback.text)
                bookmark_parameter = urlencode({"next": BOOKMARK})
                self.assertIn(f'href="/register?{bookmark_parameter}">Sign up</a>', callback.text)
                self.assertIn(
                    f'href="/register?audience=admin&amp;{bookmark_parameter}">Request administrator access</a>',
                    callback.text,
                )
                self.assertEqual(self.client.get("/callback", params={"state": auth["state"][0]}).status_code, 400)
                interactive = self.client.get(retry_path)
                self.assertNotIn("prompt", parse_qs(urlsplit(interactive.headers["location"]).query))

    def test_file_mounted_client_secret_is_used_at_token_exchange(self):
        secret_file = self.root / "client-secret"
        secret_file.write_text("mounted-test-credential\n")
        config = dict(self.cfg, DOCS_CLIENT_SECRET_FILE=str(secret_file))
        with self.assertRaisesRegex(ValueError, "exactly one"):
            create(config)
        del config["DOCS_CLIENT_SECRET"]
        with TestClient(
            create(config, keys=self.keys), base_url=WEB, follow_redirects=False
        ) as client:
            start = client.get("/sign-in", params={"next": "/"})
            state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
            with patch(
                "internal_documents.app.httpx.post", side_effect=httpx.ConnectError("fixture")
            ) as post:
                client.get("/callback", params={"code": "fixture", "state": state})
            self.assertEqual(
                post.call_args.kwargs["data"]["client_secret"], "mounted-test-credential"
            )
        secret_file.write_text("\n")
        with self.assertRaisesRegex(ValueError, "confidential web client"):
            create(config)

    def test_production_cannot_bootstrap_missing_or_empty_document_store(self):
        # A missing volume after a restart is an outage, not a new empty
        # organization. Startup must refuse to create a replacement catalog.
        root = self.root / "missing-production-volume"
        root.mkdir()
        database = root / "documents.sqlite"
        config = dict(
            self.cfg, DOCS_ENVIRONMENT="production",
            DOCS_ORIGIN="https://docs.internal.onesa.eu",
            DOCS_ISSUER="https://auth.onesa.eu",
            DOCS_DATA=str(root),
        )
        with self.assertRaisesRegex(RuntimeError, "store missing"):
            create(config)
        self.assertFalse(database.exists())
        database.touch()
        with self.assertRaisesRegex(RuntimeError, "store missing"):
            create(config)
        self.assertEqual(database.stat().st_size, 0)

        # An unrelated SQLite DB is also not a valid restored private catalog.
        with catalog.connection(database) as db:
            db.execute("CREATE TABLE unrelated(value TEXT)")
        with self.assertRaisesRegex(RuntimeError, "schema missing"):
            create(config)
        with catalog.connection(database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0], 1)

        # Explicit provisioning of the real catalog permits production startup.
        catalog.initialize(database)
        app = create(config)
        production = TestClient(app, base_url="https://docs.internal.onesa.eu")
        self.addCleanup(production.close)
        self.assertEqual(production.get("/readyz").status_code, 200)

    def test_application_refuses_symlinked_private_database(self):
        # The import CLI already rejected a symlinked DB, but the web entry
        # point followed it and could initialize/modify a database outside
        # DOCS_DATA. Keep the external target completely untouched.
        external = self.root / "external.sqlite"
        with catalog.connection(external) as db:
            db.execute("CREATE TABLE sentinel(value TEXT)")
        directory = self.root / "symlinked-private-volume"
        directory.mkdir()
        (directory / "documents.sqlite").symlink_to(external)
        with self.assertRaisesRegex(RuntimeError, "must not be a symlink"):
            create(dict(self.cfg, DOCS_DATA=str(directory)))
        with catalog.connection(external) as db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
        self.assertEqual(tables, {"sentinel"})

    def test_readiness_fails_fast_when_private_database_write_lock_is_busy(self):
        # The container healthcheck has a 3-second deadline. Readiness must
        # not inherit the normal 15-second request lock timeout or a routine
        # writer can make the container appear dead while health probes hang.
        lock = sqlite3.connect(self.database, timeout=0.1)
        try:
            lock.execute("BEGIN IMMEDIATE")
            started = time.monotonic()
            response = self.client.get("/readyz")
            elapsed = time.monotonic() - started
            self.assertEqual(response.status_code, 503)
            self.assertLess(elapsed, 2.5)
        finally:
            lock.rollback()
            lock.close()

    def test_readiness_rejects_private_database_symlink_replacement(self):
        self.database.unlink()
        external = self.root / "replacement.sqlite"
        catalog.initialize(external)
        self.database.symlink_to(external)
        self.assertEqual(self.client.get("/readyz").status_code, 503)

    def test_readiness_rejects_database_with_missing_required_columns(self):
        # SELECT 1 FROM <table> succeeds even when production queries need
        # columns that are absent. Readiness must validate the actual schema.
        with catalog.connection(self.database) as db:
            db.execute("DROP TABLE grants")
            db.execute("CREATE TABLE grants(id TEXT)")
        self.assertEqual(self.client.get("/readyz").status_code, 503)

    def test_production_startup_rejects_tables_with_incomplete_columns(self):
        # A restored database can contain every expected table name but an
        # incompatible schema. Do not start and serve requests that will fail.
        root = self.root / "malformed-production-volume"
        root.mkdir()
        database = root / "documents.sqlite"
        with catalog.connection(database) as db:
            for table in ("documents", "revisions", "grants", "objects", "attachments", "imports"):
                db.execute(f"CREATE TABLE {table}(id TEXT)")
        config = dict(
            self.cfg,
            DOCS_ENVIRONMENT="production",
            DOCS_ORIGIN="https://docs.internal.onesa.eu",
            DOCS_ISSUER="https://auth.onesa.eu",
            DOCS_DATA=str(root),
        )
        with self.assertRaisesRegex(RuntimeError, "schema invalid"):
            create(config)

    def test_import_cli_secures_existing_private_volume_and_database(self):
        directory = self.root / "cli-private-volume"
        directory.mkdir()
        directory.chmod(0o755)
        database = directory / "documents.sqlite"
        import_dir = directory / "import"
        objects = import_dir / "objects"
        objects.mkdir(parents=True)
        digest_object = hashlib.sha256(self.attachment).hexdigest()
        (objects / digest_object).write_bytes(self.attachment)
        manifest = import_dir / "manifest.json"
        manifest.write_text(json.dumps(self.batch))
        digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        with patch("sys.argv", [
            "onesa-documents", str(database), str(manifest), "--sha256", digest
        ]):
            import_cli()
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)

    def test_import_cli_rejects_manifest_outside_private_volume(self):
        directory = self.root / "cli-private-volume-outside-manifest"
        directory.mkdir()
        manifest = self.root / "outside-manifest.json"
        manifest.write_text(json.dumps(self.batch))
        database = directory / "documents.sqlite"
        digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        with patch("sys.argv", [
            "onesa-documents", str(database), str(manifest), "--sha256", digest
        ]):
            with self.assertRaisesRegex(RuntimeError, "inside DOCS_DATA"):
                import_cli()
        self.assertFalse(database.exists())

    def test_readiness_fails_closed_when_private_database_volume_disappears(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/readyz").status_code, 200)
        self.database.unlink()
        # Liveness is a process check; readiness must not create a blank
        # SQLite database if the persistent volume has disappeared.
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        response = self.client.get("/readyz")
        self.assertEqual(response.status_code, 503)
        self.assertFalse(self.database.exists())

    def test_search_bounds_query_length_on_api_and_html_surfaces(self):
        headers = self.bearer(MEMBER)
        query = "x" * 257
        api = self.client.get("/api/documents", params={"q": query}, headers=headers)
        self.assertEqual(api.status_code, 422)
        self.assertEqual(api.json()["detail"], "Search query too long")
        page = self.client.get("/", params={"q": query}, headers=headers)
        self.assertEqual(page.status_code, 422)

    def test_portal_offline_bookmark_and_session(self):
        target = BOOKMARK + "?view=spec"
        cb = self.initiate(target)
        other = self.start()
        self.assertEqual(other.get(cb).status_code, 400)
        result = self.client.get(cb)
        self.assertEqual(
            (result.status_code, result.headers["location"]), (303, target)
        )
        self.assertIn("Approved content", self.client.get(target).text)
        self.assertEqual(self.client.get(cb).status_code, 400)
        self.assertEqual(
            self.client.get("/api/attachments/drawing42").content, self.attachment
        )
        self.assertIn('<form method="post" action="/logout">', self.client.get("/").text)
        logout = self.client.post("/logout", headers={"origin": WEB})
        self.assertEqual((logout.status_code, logout.headers["location"]), (303, "/signed-out"))
        self.assertIn("Max-Age=0", logout.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/documents").status_code, 401)
        self.assertIn("Signed out of Internal Documents", self.client.get("/signed-out").text)

    def test_auth0_logout_removes_the_local_session_before_the_provider_handoff(self):
        self.cfg["DOCS_AUTH0_LOGOUT_ENABLED"] = "true"
        self.client = self.start()
        self.assertEqual(self.client.get(self.initiate(BOOKMARK)).status_code, 303)
        session = self.client.cookies.get("__Host-docs-session")
        cookie = "__Host-docs-session=" + session
        self.assertEqual(self.client.post("/logout", headers={"Origin": "https://external.test"}).status_code, 403)
        self.assertEqual(self.client.get(BOOKMARK).status_code, 200)
        logout = self.client.post("/logout", headers={"Origin": WEB})
        self.assertEqual(logout.status_code, 303)
        self.assertIn("Max-Age=0", logout.headers["set-cookie"])
        destination = urlsplit(logout.headers["location"])
        self.assertEqual(destination.scheme + "://" + destination.netloc + destination.path, ISS + "oidc/logout")
        self.assertEqual(parse_qs(destination.query), {"client_id": ["docs-web"], "post_logout_redirect_uri": [WEB + "/signed-out"]})
        self.assertIn("Signed out of Internal Documents", self.client.get("/signed-out").text)
        self.assertEqual(self.client.get("/api/documents", headers={"Cookie": cookie}).status_code, 401)
        # A stale cookie has no provider session to end; stay on Docs.
        stale = self.client.post("/logout", headers={"Origin": WEB, "Cookie": cookie})
        self.assertEqual((stale.status_code, stale.headers["location"]), (303, "/signed-out"))

    def test_acl_consistent_on_all_surfaces(self):
        for uid in [PORTAL, ADMIN]:
            headers = self.bearer(uid)
            self.assertEqual(
                self.client.get("/api/documents?q=pump", headers=headers).json(), []
            )
            for route in [
                BOOKMARK,
                "/api/documents/old-42",
                "/api/attachments/drawing42",
            ]:
                self.assertEqual(
                    self.client.get(route, headers=headers).status_code, 404
                )
        row = self.client.get("/api/documents/old-42", headers=self.bearer()).json()
        self.assertEqual(
            (row["id"], row["revision"], row["author"], row["revision_author"]),
            ("old-42", "02", EDITOR, EDITOR),
        )
        self.assertEqual(
            self.client.get(
                "/api/documents", headers=self.bearer(products=[])
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                "/api/documents", headers=self.bearer(aud="farmer-api")
            ).status_code,
            401,
        )

    def test_readers_can_review_approved_revision_history_with_current_permissions(self):
        with catalog.connection(self.database) as db:
            db.executemany(
                "INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                [
                    ("old-42", "01", EDITOR, "2026-09-01", "Former title", "Retired text", "", 1),
                    ("old-42", "draft-secret", EDITOR, "2026-11-01", "Draft", "Private draft", "", 0),
                ],
            )
        url = "/api/documents/old-42/revisions"
        expected = [
            {"id": "02", "author": EDITOR, "created": "2026-10-15T08:00:00Z"},
            {"id": "01", "author": EDITOR, "created": "2026-09-01"},
        ]
        response = self.client.get(url, headers=self.bearer())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        preview = self.client.get(BOOKMARK, headers=self.bearer()).text
        self.assertIn("Approved revision history", preview)
        self.assertIn("1 Sep 2026", preview)
        self.assertNotIn("draft-secret", preview)
        self.assertNotIn("Retired text", preview)
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=self.bearer(PORTAL)).status_code, 404)
        with catalog.connection(self.database) as db:
            db.execute("UPDATE documents SET collection='hr' WHERE id='old-42'")
        self.assertEqual(self.client.get(url, headers=self.bearer(products=["engineering-documents"])).status_code, 404)
        self.assertEqual(self.client.get(url, headers=self.bearer()).json(), expected)
        with catalog.connection(self.database) as db:
            db.execute("DELETE FROM grants WHERE principal=?", (MEMBER,))
        self.assertEqual(self.client.get(url, headers=self.bearer()).status_code, 404)

    def test_superseded_revision_attachment_is_not_downloadable(self):
        # The current document's readers must not gain access to objects
        # withdrawn from an earlier approved revision. Preserve the object
        # and provenance for audit; deny the public download route.
        with catalog.connection(self.database) as db:
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                (
                    "old-42",
                    "03",
                    EDITOR,
                    "2026-11-15T00:00:00Z",
                    "Redacted drawing",
                    "Current approved content without the old attachment",
                    "",
                    1,
                ),
            )
            db.execute(
                "UPDATE documents SET current='03' WHERE id='old-42'"
            )
        for uid in (MEMBER, EDITOR):
            headers = self.bearer(uid)
            metadata = self.client.get("/api/documents/old-42", headers=headers)
            self.assertEqual(metadata.status_code, 200)
            self.assertEqual(metadata.json()["revision"], "03")
            self.assertEqual(metadata.json()["attachments"], [])
            old = self.client.get("/api/attachments/drawing42", headers=headers)
            self.assertEqual(old.status_code, 404)
            self.assertNotIn(self.attachment, old.content)
        with catalog.connection(self.database) as db:
            # Historical bytes and revision attribution remain in private storage.
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM attachments WHERE id='drawing42'"
                ).fetchone()[0],
                1,
            )

    def test_null_permission_grant_never_authorizes_and_import_rolls_back(self):
        from copy import deepcopy

        # Older SQLite schema accepted NULL through CHECK(permission IN ...).
        # Merely joining on principal previously granted read access.
        with catalog.connection(self.database) as db:
            db.execute("UPDATE grants SET permission=NULL WHERE principal=?", (MEMBER,))
        reader = self.bearer(MEMBER)
        self.assertEqual(self.client.get("/api/documents", headers=reader).json(), [])
        self.assertEqual(self.client.get("/api/documents/old-42", headers=reader).status_code, 404)
        self.assertEqual(self.client.get(BOOKMARK, headers=reader).status_code, 404)
        self.assertEqual(self.client.get("/api/attachments/drawing42", headers=reader).status_code, 404)
        self.assertEqual(self.client.get("/api/documents/old-42", headers=self.bearer(EDITOR)).status_code, 200)

        # An owner-approved import must reject invalid permissions atomically,
        # rather than trusting SQLite's CHECK constraint with NULL.
        new = deepcopy(self.batch["documents"][0])
        new["id"] = "bad-grant-copy"
        new["bookmark"] = "/docs/permissions/check"
        new["revisions"][0]["attachments"][0]["id"] = "grant-check-attachment"
        new["grants"][1]["permission"] = None
        self.batch["documents"] = [new]
        with self.assertRaisesRegex(ValueError, "Invalid document permission"):
            self.upload()
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM imports").fetchone()[0], 1)

    def test_import_rejects_unsupported_grant_fields_on_first_import_and_replay(self):
        doc = self.batch["documents"][0]
        doc["id"] = "restricted-grant"
        doc["bookmark"] = "/docs/restricted-grant"
        doc["revisions"][0]["attachments"][0]["id"] = "restricted-drawing"
        doc["grants"][1]["expires_at"] = "2026-12-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "Unsupported document grant fields"):
            self.upload()
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM grants").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM imports").fetchone()[0], 1)

            # A digest recorded by an older importer must also surface the mismatch.
            digest = hashlib.sha256((self.root / "manifest.json").read_bytes()).hexdigest()
            db.execute("INSERT INTO imports VALUES(?)", (digest,))
        with self.assertRaisesRegex(ValueError, "Unsupported document grant fields"):
            self.upload()

    def test_editor_draft_vs_reader(self):
        payload = {
            "base_revision": "02",
            "body": "Pending changes",
            "title": "New drawing",
        }
        for uid, expect in [(MEMBER, 403), (EDITOR, 201)]:
            res = self.client.post(
                "/api/documents/old-42/drafts", json=payload, headers=self.bearer(uid)
            )
            self.assertEqual(res.status_code, expect)
        self.assertEqual(
            self.client.get("/api/documents/old-42", headers=self.bearer()).json()[
                "body"
            ],
            "Approved content",
        )
        payload["base_revision"] = "01"
        self.assertEqual(
            self.client.post(
                "/api/documents/old-42/drafts",
                json=payload,
                headers=self.bearer(EDITOR),
            ).status_code,
            409,
        )

    def test_draft_json_authentication_and_body_limit_precede_parse(self):
        route = "/api/documents/old-42/drafts"
        large = b" " * 12_100_001
        anonymous = self.client.post(
            route,
            content=large,
            headers={"Content-Type": "application/json", "Origin": WEB},
        )
        self.assertEqual(anonymous.status_code, 401)
        signed = self.client.post(
            route,
            content=large,
            headers={**self.bearer(EDITOR), "Content-Type": "application/json"},
        )
        self.assertEqual(signed.status_code, 413)
        malformed = self.client.post(
            route,
            content=b"{not valid json}",
            headers={**self.bearer(EDITOR), "Content-Type": "application/json"},
        )
        self.assertEqual(malformed.status_code, 422)
        unsupported = self.client.post(
            route,
            content=b"plain",
            headers={**self.bearer(EDITOR), "Content-Type": "text/plain"},
        )
        self.assertEqual(unsupported.status_code, 415)

    def test_issuer_outage_restart_expiry_return(self):
        headers = self.bearer()
        self.assertEqual(
            self.client.get("/api/documents", headers=headers).status_code, 200
        )
        self.online = False
        new = self.start()
        self.assertEqual(new.get("/api/documents", headers=headers).status_code, 200)
        self.assertEqual(
            new.get(
                "/api/documents", headers=self.bearer(exp=int(time.time()) - 1)
            ).status_code,
            401,
        )
        cb = self.initiate(BOOKMARK)
        fail = self.client.get(cb)
        self.assertEqual(fail.status_code, 503)
        self.assertIn("Try again</a>", fail.text)
        self.online = True
        result = self.client.get(self.initiate(BOOKMARK))
        self.assertEqual(result.headers["location"], BOOKMARK)
        self.online = False
        self.keys.file.unlink()
        self.assertEqual(
            self.start().get("/api/documents", headers=headers).status_code, 503
        )

    def test_malformed_oidc_token_exchange_response_is_a_controlled_outage(self):
        # A 200 response containing a JSON array/string/null is not a token
        # response. It previously raised TypeError in callback and returned
        # an unhandled 500 instead of the normal retryable 503.
        for malformed in (None, [], "not-a-token-object"):
            with self.subTest(response=malformed):
                self.exchange = lambda code, verifier, value=malformed: value
                client = self.start()
                self.client = client
                callback = self.initiate(BOOKMARK)
                response = client.get(callback)
                self.assertEqual(response.status_code, 503)
                self.assertIn("Try again</a>", response.text)

    def test_corrupt_jwks_cache_and_invalid_provider_reply_fail_closed(self):
        # Corrupt but valid JSON on disk must never yield a 500 error or
        # authorize a token, even when the identity provider is unavailable.
        self.online = False
        self.keys.file.write_text('{"time":"not-a-number","keys":[]}')
        response = self.client.get("/api/documents", headers=self.bearer())
        self.assertEqual(response.status_code, 503)

        # A malformed JWKS provider response is also an unavailable-key
        # condition, not an unhandled exception or an accepted signature.
        self.keys.last_attempt = -1e20
        self.keys.fetch = lambda: {"keys": None}
        response = self.client.get("/api/documents", headers=self.bearer())
        self.assertEqual(response.status_code, 503)

    def test_malformed_matching_cached_jwk_fails_closed_and_recovers(self):
        # A matching kid with an invalid value previously raised unhandled
        # AttributeError/TypeError instead of treating a damaged cache as an
        # upstream key outage. An available issuer must repair the cache.
        headers = self.bearer()
        for invalid in (None, {"kty": "RSA", "n": None, "e": "AQAB"}):
            with self.subTest(key=invalid):
                self.keys.file.write_text(json.dumps({
                    "time": time.time(), "keys": {"fixture": invalid}
                }))
                self.keys.last_attempt = -1e20
                self.online = False
                self.assertEqual(
                    self.client.get("/api/documents", headers=headers).status_code, 503
                )
                self.keys.last_attempt = -1e20
                self.online = True
                self.assertEqual(
                    self.client.get("/api/documents", headers=headers).status_code, 200
                )
                repaired = json.loads(self.keys.file.read_text())
                self.assertEqual(repaired["keys"]["fixture"]["kty"], "RSA")

    def test_import_replay_and_atomic_conflict(self):
        self.assertEqual(self.upload(), {"already_imported": True})
        self.batch["documents"][0]["id"] = "another"
        self.batch["documents"][0]["bookmark"] = "/docs/new/page"
        self.batch["documents"][0]["revisions"][0]["attachments"][0]["sha256"] = (
            "1" * 64
        )
        with self.assertRaises(ValueError):
            self.upload()
        with catalog.connection(self.database) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM documents").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM imports").fetchone()[0], 1
            )

    def test_provenance_rejects_mutable_github_fqdn_and_www_urls(self):
        from copy import deepcopy

        # DNS resolves github.com. to the same host as github.com;
        # www.github.com redirects there. Neither may bypass the
        # immutable-commit rule for approved source attribution.
        second = deepcopy(self.batch["documents"][0])
        second["id"] = "github-provenance-check"
        second["bookmark"] = "/docs/source/check"
        second["revisions"][0]["attachments"][0]["id"] = "source-check-attachment"
        self.batch["documents"] = [second]
        for url in (
            "https://github.com./DruHustle/example/blob/main/drawing",
            "https://www.github.com/DruHustle/example/blob/main/drawing",
        ):
            with self.subTest(url=url):
                second["revisions"][0]["source_url"] = url
                with self.assertRaisesRegex(ValueError, "Git provenance must name an immutable commit"):
                    self.upload()
                with catalog.connection(self.database) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)
        second["revisions"][0]["source_url"] = (
            "https://github.com./DruHustle/example/blob/" + "a" * 40 + "/drawing"
        )
        self.assertEqual(self.upload()["documents"], 1)

    def test_snapshot_import_rejects_corrupt_existing_attachment_object(self):
        from copy import deepcopy

        # A second reconciled document may reference bytes already stored.
        # A matching digest key is insufficient if stored object bytes differ.
        second = deepcopy(self.batch["documents"][0])
        second["id"] = "second-doc"
        second["bookmark"] = "/docs/new/copy"
        second["revisions"][0]["attachments"][0]["id"] = "drawing-copy"
        self.batch["documents"] = [second]
        with catalog.connection(self.database) as db:
            db.execute("UPDATE objects SET bytes=?", (b"corrupted bytes",))
        with self.assertRaisesRegex(ValueError, "Existing attachment object checksum mismatch"):
            self.upload()
        with catalog.connection(self.database) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM documents").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM imports").fetchone()[0], 1
            )

    def test_draft_form_rejects_invalid_encoding_and_ambiguous_fields(self):
        headers = {
            **self.bearer(EDITOR),
            "Origin": WEB,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        fields = b"base_revision=02&title=Drawing&body="
        for body in [fields + b"draft&extra=value", fields + b"draft&body=other",
                     fields + b"\xff", fields + b"%FF"]:
            with self.subTest(body=body):
                response = self.client.post("/edit/old-42", content=body, headers=headers)
                self.assertEqual(response.status_code, 422)
        valid = self.client.post("/edit/old-42", content=fields + b"na%C3%AFve",
                                 headers=headers)
        self.assertEqual((valid.status_code, valid.headers["location"]), (303, BOOKMARK + "?draft=saved"))
        with catalog.connection(self.database) as db:
            drafts = db.execute("SELECT body FROM revisions WHERE approved=0").fetchall()
        self.assertEqual([row["body"] for row in drafts], ["naïve"])

    def test_expired_editor_preserves_unsaved_form_and_role_downgrade(self):
        payload = {
            "base_revision": "02",
            "title": "Draft <edit>",
            "body": "Customer changes",
        }
        response = self.client.post(
            "/edit/old-42", data=payload, headers={"Origin": WEB}
        )
        self.assertEqual(response.status_code, 401)
        self.assertIn("Customer changes", response.text)
        self.assertIn("Draft &lt;edit&gt;", response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.headers["referrer-policy"], "same-origin")
        headers = self.bearer(EDITOR, **{"https://onesa.eu/claims/roles": ["viewer"]})
        self.assertEqual(
            self.client.post(
                "/api/documents/old-42/drafts", json=payload, headers=headers
            ).status_code,
            403,
        )

    def test_environment_guard_fails_closed_for_unknown_or_missing_values(self):
        # Without an explicit staging opt-in, a forgotten/mistyped deployment
        # flag must never relax the canonical production hostname restriction.
        for env in (None, "", "Production", "prod", "development"):
            config = dict(self.cfg)
            if env is None:
                config.pop("DOCS_ENVIRONMENT")
            else:
                config["DOCS_ENVIRONMENT"] = env
            with self.subTest(environment=env):
                with self.assertRaisesRegex(ValueError, "DOCS_ENVIRONMENT|dedicated internal origin"):
                    create(config)

        # The guard also applies when an unknown mode carries apparently valid
        # production hostnames, to avoid silent policy bypass via typos.
        canonical = dict(
            self.cfg, DOCS_ORIGIN="https://docs.internal.onesa.eu",
            DOCS_ISSUER="https://auth.onesa.eu", DOCS_ENVIRONMENT="prod"
        )
        with self.assertRaisesRegex(ValueError, "DOCS_ENVIRONMENT"):
            create(canonical)

        # An explicit staging flag must not allow a staging issuer/client to
        # occupy the canonical production hostname and intercept real users.
        staging_on_production = dict(
            self.cfg,
            DOCS_ORIGIN="https://docs.internal.onesa.eu",
            DOCS_ISSUER="https://auth.onesa.eu",
            DOCS_ENVIRONMENT="staging",
        )
        with self.assertRaisesRegex(ValueError, "separate nonproduction hostname"):
            create(staging_on_production)

        # A staging issuer must never take the production hostname using a
        # DNS-equivalent trailing dot, case, or explicit default HTTPS port.
        for equivalent in (
            "https://docs.internal.onesa.eu.",
            "https://DOCS.INTERNAL.ONESA.EU.:443",
            "https://docs.internal.onesa.eu:443",
        ):
            with self.subTest(production_alias=equivalent):
                with self.assertRaisesRegex(ValueError, "separate nonproduction hostname"):
                    create(dict(self.cfg, DOCS_ORIGIN=equivalent))

    def test_staging_rejects_production_identity_hosts(self):
        for field in ("DOCS_ISSUER", "DOCS_ACCOUNT_ORIGIN"):
            for origin in (
                "https://auth.onesa.eu",
                "https://AUTH.ONESA.EU.:443",
                "https://account.onesa.eu",
                "https://ACCOUNT.ONESA.EU.:443",
                "https://onesa.eu.auth0.com",
                "https://ONESA.EU.AUTH0.COM.:8443",
            ):
                with self.subTest(field=field, origin=origin):
                    with self.assertRaisesRegex(ValueError, "nonproduction Identity hosts"):
                        create(dict(self.cfg, **{field: origin}))

    def test_isolated_staging_accepts_its_own_auth0_tenant_and_account(self):
        issuer = "https://stage-fixture.eu.auth0.com"
        account = "https://account-stage.example.test"
        config = dict(self.cfg, DOCS_ISSUER=issuer, DOCS_ACCOUNT_ORIGIN=account)
        with TestClient(create(config, keys=self.keys), base_url=WEB, follow_redirects=False) as client:
            sign_in = client.get("/sign-in")
            registration = client.get("/register")
        self.assertEqual(sign_in.status_code, 303)
        self.assertEqual(registration.status_code, 303)
        self.assertEqual(urlsplit(sign_in.headers["location"]).hostname, urlsplit(issuer).hostname)
        self.assertEqual(urlsplit(registration.headers["location"]).hostname, urlsplit(account).hostname)

    def test_production_signup_uses_account_host_not_auth0_issuer(self):
        config = dict(
            self.cfg,
            DOCS_ORIGIN="https://docs.internal.onesa.eu",
            DOCS_ISSUER="https://auth.onesa.eu",
            DOCS_ENVIRONMENT="production",
        )
        with TestClient(create(config, keys=self.keys, exchange=self.exchange),
                        base_url="https://docs.internal.onesa.eu",
                        follow_redirects=False) as client:
            for audience in ("user", "admin"):
                with self.subTest(audience=audience):
                    response = client.get("/register", params={"audience": audience})
                    self.assertIn(response.status_code, (302, 303, 307))
                    url = urlsplit(response.headers["location"])
                    self.assertEqual(url.scheme, "https")
                    self.assertEqual(url.netloc, "account.onesa.eu")
                    self.assertEqual(url.path, "/register")
                    self.assertEqual(parse_qs(url.query)["audience"], [audience])

    def test_existing_private_volume_permissions_are_tightened(self):
        # mkdir(mode=0700) does not change an existing mount's permissions.
        # The data directory contains sessions, ACLs, drafts and signing keys.
        directory = self.root / "loose-private-volume"
        directory.mkdir()
        directory.chmod(0o755)
        create(dict(self.cfg, DOCS_DATA=str(directory)))
        database = directory / "documents.sqlite"
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(database.stat().st_mode & 0o777, 0o600)

    def test_permanent_public_and_internal_origins(self):
        for public in (
            "https://docs.onesa.eu",
            "https://DOCS.ONESA.EU.",
            "https://docs.onesa.eu:443",
        ):
            with self.assertRaisesRegex(ValueError, "public documents"):
                create(dict(self.cfg, DOCS_ORIGIN=public))
        with self.assertRaisesRegex(ValueError, "dedicated internal origin"):
            create(dict(self.cfg, DOCS_ENVIRONMENT="production"))
        production = create(
            dict(
                self.cfg,
                DOCS_ORIGIN="https://docs.internal.onesa.eu",
                DOCS_ISSUER="https://auth.onesa.eu",
                DOCS_ENVIRONMENT="production",
            )
        )
        with TestClient(production, base_url="https://docs.internal.onesa.eu") as client:
            guest = client.get("/")
        self.assertEqual(guest.status_code, 200)
        # Portal administration is offered to Docs administrators only.
        self.assertNotIn("Portal Admin", guest.text)
        self.assertIn('<a href="/help">Help</a>', guest.text)
        self.assertIn(
            '<a class="brand" href="/" aria-label="Onesa Documents"><img src="/brand/onesa-docs.svg" alt=""',
            guest.text,
        )
        self.assertIn('<span class="wordmark" aria-hidden="true">onesa <small>documents</small></span>', guest.text)
        self.assertNotIn(BOOKMARK, guest.text)

    def test_import_rejects_missing_collection_without_legacy_attestation(self):
        from copy import deepcopy

        batch = deepcopy(self.batch)
        batch.pop("legacy_engineering")
        batch["documents"][0]["id"] = "unclassified-document"
        batch["documents"][0]["bookmark"] = "/docs/unclassified/document"
        with self.assertRaisesRegex(ValueError, "explicit collection"):
            self.upload_batch(batch)
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)

    def test_legacy_engineering_attestation_cannot_classify_hr_as_engineering(self):
        from copy import deepcopy

        batch = deepcopy(self.batch)
        batch["documents"][0]["id"] = "misclassified-hr"
        batch["documents"][0]["bookmark"] = "/docs/hr/unsafe-default"
        batch["documents"][0]["collection"] = "hr"
        with self.assertRaisesRegex(ValueError, "cannot contain other collections"):
            self.upload_batch(batch)
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)

    def test_legacy_engineering_grant_never_reads_hr_even_with_document_acl(self):
        from copy import deepcopy

        hr = deepcopy(self.batch["documents"][0])
        hr.update(
            id="hr-manual",
            collection="hr",
            product="company",
            bookmark="/docs/hr/handbook",
        )
        hr["revisions"][0]["attachments"][0]["id"] = "hr-attachment"
        self.batch["documents"] = [hr]
        self.batch.pop("legacy_engineering")
        self.upload()
        legacy = self.bearer(EDITOR, products=["engineering-documents"])
        self.assertEqual(
            len(self.client.get("/api/documents", headers=legacy).json()), 1
        )
        for route in [
            "/docs/hr/handbook",
            "/api/documents/hr-manual",
            "/api/attachments/hr-attachment",
        ]:
            self.assertEqual(self.client.get(route, headers=legacy).status_code, 404)
            self.assertEqual(
                self.client.get(route, headers=self.bearer(EDITOR)).status_code, 200
            )
        self.assertEqual(
            self.client.post(
                "/api/documents/hr-manual/drafts",
                headers=legacy,
                json={"base_revision": "02", "title": "Test", "body": "Draft"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(
                "/docs/hr/handbook", headers=self.bearer(PORTAL)
            ).status_code,
            404,
        )
        with self.assertRaisesRegex(ValueError, "hostname is retired"):
            create(dict(self.cfg, DOCS_ORIGIN="https://docs.engineering.onesa.eu"))

    def test_bearer_authentication_scheme_is_case_insensitive(self):
        # HTTP authentication scheme names are case-insensitive. Mobile and
        # third-party HTTP clients may legitimately send lowercase "bearer".
        token = self.token(MEMBER)
        for scheme in ("Bearer", "bearer", "BEARER"):
            with self.subTest(scheme=scheme):
                response = self.client.get(
                    "/api/documents", headers={"Authorization": f"{scheme} {token}"}
                )
                self.assertEqual(response.status_code, 200)

    def test_form_content_type_is_case_insensitive_and_rejects_malformed_fields(self):
        headers = {
            **self.bearer(EDITOR),
            "Origin": WEB,
            "Content-Type": "Application/X-WWW-Form-Urlencoded ; charset=UTF-8",
        }
        valid = b"base_revision=02&title=Drawing&body=accepted"
        response = self.client.post("/edit/old-42", content=valid, headers=headers)
        self.assertEqual(response.status_code, 303)
        malformed = self.client.post(
            "/edit/old-42", content=valid + b"&unexpected", headers=headers
        )
        self.assertEqual(malformed.status_code, 422)

    def test_unsafe_return_and_unsigned_input(self):
        for val in [
            "https://other.test/a",
            "https://[",
            "//other.test/a",
            "/docs/%2f%2fexternal",
            "/docs/a\\b",
            "/admin",
        ]:
            self.assertEqual(
                self.client.get("/sign-in", params={"next": val}).status_code, 400
            )
        self.assertEqual(
            self.client.get(
                "/api/documents", headers={"Authorization": "Bearer broken"}
            ).status_code,
            401,
        )

    def test_browser_errors_are_explained_while_api_and_probes_keep_json(self):
        browser = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
        missing = self.client.get("/no-such-page", headers=browser)
        self.assertEqual(missing.status_code, 404)
        self.assertTrue(missing.headers["content-type"].startswith("text/html"))
        self.assertIn("<h1>Page not found</h1>", missing.text)
        self.assertIn('href="/">Go to Internal Documents</a>', missing.text)
        self.assertEqual(missing.headers["cache-control"], "private, no-store, no-transform")
        # API clients, health probes and non-browser callers are unchanged.
        self.assertEqual(self.client.get("/no-such-page").json(), {"detail": "Not Found"})
        api = self.client.get("/api/documents/unknown", headers={**browser, **self.bearer()})
        self.assertEqual((api.status_code, api.json()), (404, {"detail": "Document unavailable"}))
        self.database.unlink()
        probe = self.client.get("/readyz", headers=browser)
        self.assertEqual((probe.status_code, probe.json()), (503, {"detail": "Document store unavailable"}))

    def test_expired_or_replayed_sign_in_offers_a_fresh_start(self):
        browser = {"Accept": "text/html"}
        callback = self.initiate(BOOKMARK)
        stale = self.start().get(callback, headers=browser)
        self.assertEqual(stale.status_code, 400)
        self.assertIn("<h1>Sign-in expired</h1>", stale.text)
        self.assertIn('href="/sign-in">Sign in again</a>', stale.text)
        self.assertEqual(self.client.get(callback).status_code, 303)
        # A signed-in visitor pressing Back needs no second sign-in.
        replay = self.client.get(callback, headers=browser)
        self.assertEqual(replay.status_code, 400)
        self.assertIn("<h1>Sign-in expired</h1>", replay.text)
        self.assertNotIn("Sign in again", replay.text)
        self.assertIn('href="/">Go to Internal Documents</a>', replay.text)
        incomplete = self.client.get("/callback", headers=browser)
        self.assertEqual(incomplete.status_code, 422)
        self.assertIn("<h1>Request not accepted</h1>", incomplete.text)
        self.assertNotIn("query", incomplete.text)
        unsafe = self.client.get("/sign-in", params={"next": "https://other.test/"}, headers=browser)
        self.assertEqual(unsafe.status_code, 400)
        self.assertIn("Invalid document return address.", unsafe.text)

    def test_browser_access_problems_name_the_next_step_without_leaking_documents(self):
        browser = {"Accept": "text/html"}
        unavailable = self.client.get(BOOKMARK, headers={**browser, **self.bearer(PORTAL)})
        self.assertEqual(unavailable.status_code, 404)
        self.assertIn("<h1>Document unavailable</h1>", unavailable.text)
        self.assertNotIn("Test pump drawing", unavailable.text)
        unapproved = self.client.get("/", headers={**browser, **self.bearer(products=[])})
        self.assertEqual(unapproved.status_code, 403)
        self.assertIn("Internal Documents access requires approval", unapproved.text)
        self.assertNotIn("Test pump drawing", unapproved.text)
        self.client.get(self.initiate(BOOKMARK))
        session_missing = self.client.get("/docs/engineering/absent", headers=browser)
        self.assertEqual(session_missing.status_code, 404)
        self.assertIn("Signed in with a different Onesa account?", session_missing.text)
        self.assertIn('<form method="post" action="/logout">', session_missing.text)

    def test_security_headers_keep_the_intranet_on_https_and_out_of_search(self):
        for path in ("/", "/signed-out", "/no-such-page", "/api/documents"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(
                    response.headers["strict-transport-security"],
                    "max-age=31536000; includeSubDomains",
                )
                self.assertEqual(response.headers["x-robots-tag"], "noindex, nofollow")

    def test_signing_in_again_after_sign_out_asks_for_credentials(self):
        signed_out = self.client.get("/signed-out")
        self.assertIn('href="/sign-in?prompt=login">Sign in again</a>', signed_out.text)
        self.assertIn("Other Onesa apps in this browser may still be signed in.", signed_out.text)
        again = self.client.get("/sign-in", params={"prompt": "login"})
        self.assertEqual(again.status_code, 303)
        self.assertEqual(parse_qs(urlsplit(again.headers["location"]).query)["prompt"], ["login"])
        self.assertNotIn("prompt", parse_qs(urlsplit(self.client.get("/sign-in").headers["location"]).query))
        for unsupported in ("none", "consent", "select_account"):
            with self.subTest(prompt=unsupported):
                self.assertEqual(self.client.get("/sign-in", params={"prompt": unsupported}).status_code, 400)
        self.cfg["DOCS_AUTH0_LOGOUT_ENABLED"] = "true"
        self.assertNotIn("may still be signed in", self.start().get("/signed-out").text)

    def test_form_draft_conflict_returns_the_editors_text(self):
        with catalog.connection(self.database) as db:
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                ("old-42", "03", EDITOR, "2026-11-20T00:00:00Z", "Newer", "Published meanwhile", "", 1),
            )
            db.execute("UPDATE documents SET current='03' WHERE id='old-42'")
        response = self.client.post(
            "/edit/old-42",
            data={"base_revision": "02", "title": "Mine <v2>", "body": "Careful edits & notes"},
            headers={**self.bearer(EDITOR), "Origin": WEB},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("This document changed while you were editing", response.text)
        self.assertIn("Mine &lt;v2&gt;", response.text)
        self.assertIn("Careful edits &amp; notes", response.text)
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM revisions WHERE approved=0").fetchone()[0], 0)

    def test_home_distinguishes_no_shared_documents_from_no_search_matches(self):
        empty = self.client.get("/", headers=self.bearer(PORTAL))
        self.assertIn("No documents are shared with you yet.", empty.text)
        self.assertIn('<form method="post" action="/logout">', empty.text)
        nothing = self.client.get("/", params={"q": "absent"}, headers=self.bearer())
        self.assertIn("No matching documents for “absent”.", nothing.text)
        listed = self.client.get("/", headers=self.bearer())
        self.assertIn('href="/docs/architecture/ONESA_DESIGN_SYSTEM">Test pump drawing</a>', listed.text)
        document = self.client.get(BOOKMARK, headers=self.bearer())
        self.assertIn('<form method="post" action="/logout">', document.text)
        self.assertIn("<title>Test pump drawing · Internal Documents</title>", document.text)

    # --- Editing survives short sessions, conflicts and outages -------------

    def sign_in_as(self, uid, destination=BOOKMARK):
        self.signer_uid = uid
        result = self.client.get(self.initiate(destination))
        self.assertEqual(result.status_code, 303)
        return result

    def lapse_session(self):
        with catalog.connection(self.database) as db:
            db.execute("UPDATE sessions SET expires=expires-1000")

    def drafts(self):
        with catalog.connection(self.database) as db:
            return [dict(row) for row in db.execute(
                "SELECT author,title,body FROM revisions WHERE approved=0 ORDER BY created"
            )]

    def pending(self):
        with catalog.connection(self.database) as db:
            return [dict(row) for row in db.execute("SELECT * FROM pending_drafts")]

    def save_form(self, title, body, base="02", **headers):
        return self.client.post(
            "/edit/old-42",
            data={"base_revision": base, "title": title, "body": body},
            headers={"Origin": WEB, **headers},
        )

    def finish_sign_in(self, started, uid):
        """Complete a sign-in that the app started with a redirect to the provider."""
        self.assertEqual(urlsplit(started.headers["location"]).netloc, "identity.example.test")
        self.auth = parse_qs(urlsplit(started.headers["location"]).query)
        self.signer_uid = uid
        return self.client.get("/callback?code=fixture-code&state=" + self.auth["state"][0])

    def test_save_after_session_lapses_renews_and_saves_for_the_same_editor(self):
        self.sign_in_as(EDITOR)
        cookie = self.client.cookies.get("__Host-docs-session")
        # The browser keeps the handle for the working day, not just the token's 5 minutes.
        self.lapse_session()
        started = self.save_form("Pump drawing v3", "Long edit that outlived the session")
        self.assertEqual(started.status_code, 303)
        self.assertNotIn("prompt", self.auth_query(started))
        self.assertEqual(self.drafts(), [])
        [waiting] = self.pending()
        self.assertEqual((waiting["principal"], waiting["reason"]), (EDITOR, "sign-in"))
        saved = self.finish_sign_in(started, EDITOR)
        self.assertEqual((saved.status_code, saved.headers["location"]), (303, BOOKMARK + "?draft=saved"))
        self.assertNotEqual(self.client.cookies.get("__Host-docs-session"), cookie)
        self.assertEqual(self.drafts(), [{
            "author": EDITOR, "title": "Pump drawing v3", "body": "Long edit that outlived the session",
        }])
        self.assertEqual(self.pending(), [])
        confirmation = self.client.get(BOOKMARK + "?draft=saved").text
        self.assertIn("Draft saved.", confirmation)
        self.assertIn('href="/edit/old-42">Continue editing</a>', confirmation)
        editor = self.client.get("/edit/old-42").text
        self.assertIn("Long edit that outlived the session</textarea>", editor)
        self.assertIn("continuing your draft saved", editor)

    def auth_query(self, response):
        return parse_qs(urlsplit(response.headers["location"]).query)

    def test_text_from_a_lapsed_session_is_only_ever_saved_for_its_author(self):
        self.sign_in_as(EDITOR)
        self.lapse_session()
        started = self.save_form("Editor's private notes", "Not for the next person")
        # Someone else signs in on the same browser.
        result = self.finish_sign_in(started, MEMBER)
        self.assertEqual((result.status_code, result.headers["location"]), (303, BOOKMARK))
        self.assertEqual(self.drafts(), [])
        self.assertEqual(self.pending(), [])
        self.assertNotIn("Not for the next person", self.client.get(BOOKMARK).text)
        self.assertEqual(self.client.get("/drafts/recovered").status_code, 303)

    def test_truly_expired_token_still_identifies_the_author_but_never_authorizes(self):
        handle = "lapsed-session-handle"
        expired = self.token(EDITOR, exp=int(time.time()) - 120, iat=int(time.time()) - 420)
        with catalog.connection(self.database) as db:
            db.execute("INSERT INTO sessions VALUES(?,?,?)",
                       (hashlib.sha256(handle.encode()).hexdigest(), expired, int(time.time()) - 120))
        self.client.cookies.set("__Host-docs-session", handle, domain="docs.example.test")
        self.assertEqual(self.client.get("/api/documents").status_code, 401)
        self.assertEqual(self.client.get(BOOKMARK).status_code, 303)
        started = self.save_form("Title", "Written before the token expired")
        self.assertEqual(started.status_code, 303)
        self.assertEqual(self.drafts(), [])
        self.assertEqual(self.finish_sign_in(started, EDITOR).headers["location"], BOOKMARK + "?draft=saved")
        self.assertEqual(self.drafts()[0]["body"], "Written before the token expired")

    def test_lapsed_session_after_sign_out_or_without_edit_rights_keeps_text_on_the_page(self):
        self.sign_in_as(MEMBER)
        self.lapse_session()
        reader = self.save_form("Reader", "Reader text")
        self.assertEqual(reader.status_code, 401)
        self.assertIn("Sign in again to save your draft", reader.text)
        self.assertIn("Reader text</textarea>", reader.text)
        self.assertEqual(self.pending(), [])
        self.client.cookies.clear()
        self.sign_in_as(EDITOR)
        self.client.post("/logout", headers={"Origin": WEB})
        after = self.save_form("Signed out", "Kept in the page only")
        self.assertEqual(after.status_code, 401)
        self.assertIn("Kept in the page only</textarea>", after.text)
        self.assertEqual(self.pending(), [])

    def test_conflict_after_renewal_keeps_text_for_review_and_saves_against_latest(self):
        self.sign_in_as(EDITOR)
        self.lapse_session()
        started = self.save_form("Mine", "Edits based on 02")
        with catalog.connection(self.database) as db:
            db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                       ("old-42", "03", ADMIN, "2026-12-01T00:00:00Z", "Newer", "Published meanwhile", "", 1))
            db.execute("UPDATE documents SET current='03' WHERE id='old-42'")
        result = self.finish_sign_in(started, EDITOR)
        self.assertEqual(result.headers["location"], "/drafts/recovered")
        self.assertEqual(self.drafts(), [])
        review = self.client.get("/drafts/recovered")
        self.assertEqual(review.status_code, 200)
        self.assertIn("This document changed while you were editing", review.text)
        self.assertIn("Edits based on 02</textarea>", review.text)
        self.assertIn('name="base_revision" value="03"', review.text)
        self.assertIn("Published meanwhile", review.text)
        document = self.client.get(BOOKMARK).text
        self.assertIn("Review your unsaved changes", document)
        # The text waits longer than a session lasts: coming back renews sign-in.
        self.lapse_session()
        later = self.client.get("/drafts/recovered")
        self.assertEqual(
            (later.status_code, later.headers["location"]), (303, "/sign-in?next=%2Fdrafts%2Frecovered")
        )
        renewed = self.finish_sign_in(self.client.get(later.headers["location"]), EDITOR)
        self.assertEqual(renewed.headers["location"], "/drafts/recovered")
        self.assertIn("Edits based on 02</textarea>", self.client.get("/drafts/recovered").text)
        # Other people never see it.
        self.assertEqual(self.client.get("/drafts/recovered", headers=self.bearer(MEMBER)).status_code, 303)
        saved = self.save_form("Mine", "Edits based on 02", base="03")
        self.assertEqual(saved.headers["location"], BOOKMARK + "?draft=saved")
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.client.get("/drafts/recovered").status_code, 303)

    def test_lost_edit_rights_or_access_after_renewal_returns_text_read_only(self):
        for change, heading in (
            ("UPDATE grants SET permission='read' WHERE principal=?", "You can no longer edit this document"),
            ("DELETE FROM grants WHERE principal=?", "This document is no longer available to you"),
        ):
            with self.subTest(heading=heading):
                self.client.cookies.clear()
                with catalog.connection(self.database) as db:
                    db.execute("DELETE FROM grants WHERE principal=?", (EDITOR,))
                    db.execute("INSERT INTO grants VALUES('old-42',?,'edit')", (EDITOR,))
                self.sign_in_as(EDITOR)
                self.lapse_session()
                started = self.save_form("Kept", "Text to copy " + heading)
                with catalog.connection(self.database) as db:
                    db.execute(change, (EDITOR,))
                self.assertEqual(self.finish_sign_in(started, EDITOR).headers["location"], "/drafts/recovered")
                review = self.client.get("/drafts/recovered").text
                self.assertIn(heading, review)
                self.assertIn("readonly>Text to copy " + heading + "</textarea>", review)
                self.assertNotIn("Approved content", review)

    def test_role_downgrade_or_removed_access_while_editing_shows_text_back(self):
        downgraded = self.save_form(
            "Draft", "Still mine", **self.bearer(EDITOR, **{"https://onesa.eu/claims/roles": ["viewer"]})
        )
        self.assertEqual(downgraded.status_code, 403)
        self.assertIn("You can no longer edit this document", downgraded.text)
        self.assertIn("Still mine</textarea>", downgraded.text)
        removed = self.save_form("Draft", "Copy me", **self.bearer(PORTAL))
        self.assertEqual(removed.status_code, 404)
        self.assertIn("Copy me</textarea>", removed.text)

    def test_signing_key_outage_while_saving_explains_and_keeps_text(self):
        headers = self.bearer(EDITOR)
        for cache in self.root.glob("jwks-*.json"):
            cache.unlink()
        self.online = False
        self.client = self.start()
        response = self.save_form("Title", "Outage text", **headers)
        self.assertEqual(response.status_code, 503)
        self.assertIn("Your draft hasn't been saved yet", response.text)
        self.assertIn("Outage text</textarea>", response.text)

    def test_unsaved_texts_are_bounded_per_person(self):
        self.sign_in_as(EDITOR)
        for attempt in range(6):
            self.lapse_session()
            self.save_form("Attempt", "Attempt %d" % attempt)
        kept = self.pending()
        self.assertEqual(len(kept), 3)
        self.assertEqual({row["principal"] for row in kept}, {EDITOR})

    def test_saved_draft_redirects_and_editor_can_continue_or_restart(self):
        saved = self.save_form("Pump v3", "My saved draft", **self.bearer(EDITOR))
        self.assertEqual((saved.status_code, saved.headers["location"]), (303, BOOKMARK + "?draft=saved"))
        page = self.client.get(BOOKMARK + "?draft=saved", headers=self.bearer(EDITOR)).text
        self.assertIn('class="notice success" role="status"', page)
        self.assertNotIn("<textarea", page)
        self.assertIn('href="/edit/old-42">Continue editing</a>', page)
        editor = self.client.get("/edit/old-42", headers=self.bearer(EDITOR)).text
        self.assertIn("My saved draft</textarea>", editor)
        self.assertIn('value="Pump v3"', editor)
        self.assertIn('href="/edit/old-42?start=published"', editor)
        fresh = self.client.get("/edit/old-42?start=published", headers=self.bearer(EDITOR)).text
        self.assertIn("Approved content</textarea>", fresh)
        # Links from before the Edit page existed still restart the draft.
        legacy = self.client.get(BOOKMARK + "?start=published", headers=self.bearer(EDITOR))
        self.assertEqual((legacy.status_code, legacy.headers["location"]), (303, "/edit/old-42?start=published"))
        # Back on the document, the draft is waiting for approval.
        self.assertIn("is waiting for approval", self.client.get(BOOKMARK, headers=self.bearer(EDITOR)).text)
        # Readers and other editors never see someone else's draft.
        for uid in (MEMBER, ADMIN):
            self.assertNotIn("My saved draft", self.client.get(BOOKMARK, headers=self.bearer(uid)).text)
        self.assertNotIn("Draft saved", self.client.get(BOOKMARK + "?draft=saved", headers=self.bearer()).text)
        self.assertEqual(self.client.get("/api/documents/old-42", headers=self.bearer()).json()["body"], "Approved content")

    def test_draft_saved_before_a_newer_publication_is_flagged(self):
        self.save_form("Old", "Draft on 02", **self.bearer(EDITOR))
        with catalog.connection(self.database) as db:
            db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                       ("old-42", "03", ADMIN, "2099-01-01T00:00:00Z", "Newer", "Newest text", "", 1))
            db.execute("UPDATE documents SET current='03' WHERE id='old-42'")
        page = self.client.get("/edit/old-42", headers=self.bearer(EDITOR)).text
        self.assertIn("A newer version was published after you saved this draft.", page)
        self.assertIn('name="base_revision" value="03"', page)

    def test_lapsed_session_on_home_renews_instead_of_looking_signed_out(self):
        result = self.sign_in_as(MEMBER)
        self.assertIn("Max-Age=28800", result.headers["set-cookie"])
        self.assertIn("Search documents", self.client.get("/").text)
        self.lapse_session()
        home = self.client.get("/")
        self.assertEqual(home.status_code, 303)
        self.assertTrue(home.headers["location"].startswith("/sign-in?"))

    def test_search_matches_every_word_in_any_order_including_document_text(self):
        reader = self.bearer()
        for query, found in (
            ("pump drawing", True), ("drawing PUMP", True), ("approved content", True),
            ("farmer drawings", True), ("pump absent", False), ("  ", True),
        ):
            with self.subTest(query=query):
                rows = self.client.get("/api/documents", params={"q": query}, headers=reader).json()
                self.assertEqual(bool(rows), found)
        listed = self.client.get("/", params={"q": "content pump"}, headers=reader).text
        self.assertIn("1 document matches “content pump”.", listed)
        self.assertIn('href="/">Clear search</a>', listed)
        self.assertIn("1 document shared with you", self.client.get("/", headers=reader).text)

    def test_ai_label_changes_do_not_rewrite_legacy_documents(self):
        reader = self.bearer()
        for source in ("AI Platform", "Onesa AI Platform", "Onesa AI"):
            with self.subTest(source=source):
                with catalog.connection(self.database) as db:
                    db.execute("UPDATE documents SET product=? WHERE id='old-42'", (source,))
                self.assertIn("<h3>Onesa AI</h3>", self.client.get("/", headers=reader).text)
                self.assertIn("<li>Onesa AI</li>", self.client.get(BOOKMARK, headers=reader).text)
                found = self.client.get("/", params={"q": "Onesa AI"}, headers=reader).text
                self.assertIn("Engineering · Onesa AI · Drawings", found)
                self.assertNotIn("AI Platform", found)
                raw = self.client.get("/api/documents/old-42", headers=reader).json()
                self.assertEqual(raw["product"], source)
                self.assertEqual(raw["bookmark"], BOOKMARK)

    def test_document_page_reads_in_plain_words(self):
        page = self.client.get(BOOKMARK, headers=self.bearer(EDITOR)).text
        self.assertIn(
            '<li><a href="/">Documents</a></li><li><a href="/?collection=engineering">Engineering</a></li>'
            "<li>farmer</li>", page,
        )
        self.assertIn("Drawings · Updated 15 Oct 2026 · Revision 02", page)
        self.assertIn("15 Oct 2026, 10:00 CEST · by you", page)
        self.assertIn('<h2 id="files">Attachments</h2>', page)
        self.assertIn('<a href="/files/drawing42">drawing.pdf</a><small>PDF · 13 bytes</small>', page)
        self.assertEqual(
            self.client.get("/api/documents/old-42", headers=self.bearer()).json()["attachments"][0]["size"], 13
        )

    def add_document(self, key, collection, title, body, bookmark, grantee=MEMBER, permission="read"):
        with catalog.connection(self.database) as db:
            db.execute(
                "INSERT INTO documents(id,product,discipline,author,bookmark,current,collection) VALUES(?,?,?,?,?,?,?)",
                (key, "Company", "policies", ADMIN, bookmark, "1", collection),
            )
            db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                       (key, "1", ADMIN, "2026-11-01T09:00:00Z", title, body, "", 1))
            db.execute("INSERT INTO grants VALUES(?,?,?)", (key, grantee, permission))

    def test_home_groups_documents_and_filters_by_collection(self):
        self.add_document("hr-remote", "hr", "Remote work policy", "Work from home twice a week.", "/docs/hr/remote")
        reader = self.bearer()
        home = self.client.get("/", headers=reader).text
        self.assertIn('<nav aria-label="Collections">', home)
        self.assertIn('<a href="/" aria-current="page">All <span>2</span></a>', home)
        self.assertIn('<a href="/?collection=hr">HR <span>1</span></a>', home)
        self.assertIn("<section><h2>Engineering</h2><h3>farmer</h3>", home)
        self.assertIn("Drawings · Updated 15 Oct 2026", home)
        hr = self.client.get("/", params={"collection": "hr"}, headers=reader).text
        self.assertIn('aria-current="page">HR <span>1</span>', hr)
        self.assertIn("1 document in HR shared with you", hr)
        self.assertIn("Remote work policy", hr)
        self.assertNotIn("Test pump drawing", hr)
        found = self.client.get("/", params={"collection": "hr", "q": "home"}, headers=reader).text
        self.assertIn("1 document in HR matches “home”.", found)
        self.assertIn('name="collection" value="hr"', found)
        self.assertIn('href="/?collection=hr">Clear search</a>', found)
        # Searching inside a collection never silently widens to every collection.
        elsewhere = self.client.get("/", params={"collection": "hr", "q": "pump"}, headers=reader).text
        self.assertIn("No matching documents for “pump” in HR.", elsewhere)
        self.assertIn('href="/?q=pump">Search all collections</a>', elsewhere)
        self.assertNotIn("Test pump drawing", elsewhere)
        # An unknown collection while browsing shows everything.
        self.assertIn(
            "2 documents shared with you", self.client.get("/", params={"collection": "nope"}, headers=reader).text
        )
        # Someone with one collection sees no filter buttons.
        self.assertNotIn('aria-label="Collections"', self.client.get("/", headers=self.bearer(EDITOR)).text)

    def test_edit_page_is_for_editors_and_survives_a_lapsed_session(self):
        self.assertEqual(self.client.get("/edit/old-42", headers=self.bearer(EDITOR)).status_code, 200)
        reader = self.client.get("/edit/old-42", headers={**self.bearer(), "Accept": "text/html"})
        self.assertEqual(reader.status_code, 403)
        self.assertIn("Editing not available", reader.text)
        self.assertEqual(self.client.get("/edit/missing", headers=self.bearer(EDITOR)).status_code, 404)
        self.assertNotIn(">Edit</a>", self.client.get(BOOKMARK, headers=self.bearer()).text)
        self.assertIn('<a class="button" href="/edit/old-42">Edit</a>', self.client.get(BOOKMARK, headers=self.bearer(EDITOR)).text)
        guest = self.client.get("/edit/old-42")
        self.assertEqual((guest.status_code, guest.headers["location"]), (303, "/sign-in?next=%2Fedit%2Fold-42"))
        renewed = self.finish_sign_in(self.client.get(guest.headers["location"]), EDITOR)
        self.assertEqual(renewed.headers["location"], "/edit/old-42")
        page = self.client.get("/edit/old-42").text
        self.assertIn("<h1>Edit “Test pump drawing”</h1>", page)
        self.assertIn('<form class="edit" method="post" action="/edit/old-42">', page)
        self.assertIn('aria-describedby="body-hint"', page)
        self.assertIn('<a class="button" href="' + BOOKMARK + '">Cancel</a>', page)
        self.assertIn('<li><a href="' + BOOKMARK + '">Test pump drawing</a></li>', page)

    def test_help_is_public_and_markdown_reads_as_a_document(self):
        guest = self.client.get("/help")
        self.assertEqual(guest.status_code, 200)
        self.assertIn("<h2>Getting access</h2>", guest.text)
        self.assertNotIn('action="/logout"', guest.text)
        self.assertNotIn("Your account", guest.text)
        with catalog.connection(self.database) as db:
            db.execute(
                "UPDATE revisions SET body=? WHERE document='old-42' AND id='02'",
                ("# Test pump drawing\n\n## Wiring\n\n| Pin | Use |\n|---|---|\n| 1 | Power |\n\n<b>raw</b>",),
            )
        page = self.client.get(BOOKMARK, headers=self.bearer()).text
        self.assertIn('<h2 id="wiring">Wiring</h2>', page)
        self.assertIn("<td>Power</td>", page)
        self.assertIn("&lt;b&gt;raw&lt;/b&gt;", page)
        self.assertEqual(page.count("<h1"), 1)
        self.assertIn('href="' + BOOKMARK + '?view=text">View plain text</a>', page)
        plain = self.client.get(BOOKMARK + "?view=text", headers=self.bearer()).text
        self.assertIn("## Wiring", plain)
        self.assertIn(">View formatted</a>", plain)
        # Stored text and the API are unchanged.
        body = self.client.get("/api/documents/old-42", headers=self.bearer()).json()["body"]
        self.assertTrue(body.startswith("# Test pump drawing\n\n## Wiring"))

    def test_office_time_and_sizes_are_readable(self):
        from internal_documents.app import file_size, when

        for value, expected in (
            ("2026-03-29T00:59:00Z", "29 Mar 2026, 01:59 CET"),
            ("2026-03-29T01:00:00Z", "29 Mar 2026, 03:00 CEST"),
            ("2026-10-25T00:59:00Z", "25 Oct 2026, 02:59 CEST"),
            ("2026-10-25T01:00:00Z", "25 Oct 2026, 02:00 CET"),
            ("2026-12-10T14:05:33.123Z", "10 Dec 2026, 15:05 CET"),
            ("2026-09-01", "1 Sep 2026"),
            ("not a date", "not a date"),
        ):
            with self.subTest(value=value):
                self.assertEqual(when(value, with_time=True), expected)
        self.assertEqual([file_size(n) for n in (0, 1023, 1536, 48_000, 5_500_000)],
                         ["0 bytes", "1023 bytes", "1.5 KB", "47 KB", "5.2 MB"])

    def test_forms_may_continue_to_onesa_sign_in_hosts_only(self):
        policy = self.client.get("/").headers["content-security-policy"]
        self.assertIn("form-action 'self' https://identity.example.test;", policy)
        account = dict(self.cfg, DOCS_ACCOUNT_ORIGIN="https://account-stage.example.test")
        with TestClient(create(account, keys=self.keys), base_url=WEB) as client:
            policy = client.get("/").headers["content-security-policy"]
        self.assertIn(
            "form-action 'self' https://identity.example.test https://account-stage.example.test;", policy
        )
        self.assertIn("default-src 'none'", policy)

    # Sharing, review and names (owner decisions, 2026-12-12).

    def switch_to(self, uid):
        # Sign out of the browser session, then sign in as someone else.
        self.client.cookies.clear()
        return self.sign_in_as(uid)

    def meet(self, uid, name, email, admin=False):
        with catalog.connection(self.database) as db:
            catalog.remember_person(db, uid, name, email, admin)

    def grant(self, uid, permission="read", document="old-42"):
        with catalog.connection(self.database) as db:
            catalog.set_grant(db, document, uid, permission)

    def grants(self, document="old-42"):
        with catalog.connection(self.database) as db:
            return {r["principal"]: r["permission"] for r in db.execute(
                "SELECT principal,permission FROM grants WHERE document=?", (document,))}

    def share(self, email, permission="", origin=WEB):
        data = {"email": email}
        if permission:
            data["permission"] = permission
        return self.client.post("/share/old-42", data=data, headers={"Origin": origin} if origin else {})

    def test_sign_in_remembers_names_and_only_verified_emails(self):
        self.profiles = {
            EDITOR: {"name": "Eda Editor", "email": "Eda@Example.test", "email_verified": True},
            MEMBER: {"name": "mo@example.test", "email": "mo@example.test", "email_verified": False},
        }
        self.switch_to(EDITOR)
        self.assertEqual(self.auth["scope"], ["openid profile email"])
        self.switch_to(MEMBER)
        with catalog.connection(self.database) as db:
            people = {r["id"]: dict(r) for r in db.execute("SELECT id,name,email,admin FROM people")}
        self.assertEqual(people[EDITOR]["name"], "Eda Editor")
        self.assertEqual(people[EDITOR]["email"], "eda@example.test")
        # An unverified address is never usable for sharing.
        self.assertEqual(people[MEMBER]["email"], "")
        page = self.client.get(BOOKMARK).text
        self.assertIn("by Eda Editor", page)
        self.assertNotIn("Onesa user 12345678", page)

    def test_imported_author_names_read_as_names(self):
        from internal_documents.app import person

        self.assertEqual(person("Ada Lovelace", MEMBER), "Ada Lovelace")
        self.assertEqual(person(EDITOR, MEMBER), "Onesa user 12345678")
        self.assertEqual(person(EDITOR, MEMBER, {EDITOR: "Eda Editor"}), "Eda Editor")
        self.assertEqual(person(MEMBER, MEMBER), "you")

    def test_editors_share_by_email_and_only_administrators_grant_edit(self):
        self.meet(PORTAL, "Pat Portal", "pat@example.test")
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        self.switch_to(EDITOR)
        page = self.client.get(BOOKMARK).text
        self.assertIn('<h2 id="sharing">Sharing</h2>', page)
        self.assertNotIn('name="permission"', page)
        # Cross-site posts are refused.
        self.assertEqual(self.share("pat@example.test", origin="https://evil.example.test").status_code, 403)
        self.assertEqual(self.share("pat@example.test", origin="").status_code, 403)
        shared = self.share("PAT@example.test", permission="edit")
        self.assertEqual(shared.status_code, 303)
        self.assertEqual(shared.headers["location"], BOOKMARK + "?share=added#sharing")
        # An editor can only share read access, whatever the form says.
        self.assertEqual(self.grants()[PORTAL], "read")
        self.assertEqual(self.client.get("/api/documents/old-42", headers=self.bearer(PORTAL)).status_code, 200)
        self.assertIn("Shared. They can now find it", self.client.get(BOOKMARK + "?share=added").text)
        self.assertEqual(self.share("nobody@example.test").headers["location"], BOOKMARK + "?share=unknown#sharing")
        self.meet("12345678-0000-4000-b000-000000000009", "Twin", "pat@example.test")
        self.assertEqual(self.share("pat@example.test").headers["location"], BOOKMARK + "?share=ambiguous#sharing")
        # Editors remove read access but never another editor's.
        self.grant(REVIEWER, "edit")
        refused = self.client.post("/share/old-42/remove", data={"principal": REVIEWER}, headers={"Origin": WEB})
        self.assertEqual(refused.headers["location"], BOOKMARK + "?share=forbidden#sharing")
        self.assertEqual(self.grants()[REVIEWER], "edit")
        removed = self.client.post("/share/old-42/remove", data={"principal": PORTAL}, headers={"Origin": WEB})
        self.assertEqual(removed.headers["location"], BOOKMARK + "?share=removed#sharing")
        self.assertNotIn(PORTAL, self.grants())
        # Readers can't share.
        self.switch_to(MEMBER)
        self.assertNotIn('id="sharing"', self.client.get(BOOKMARK).text)
        self.assertEqual(self.share("pat@example.test").status_code, 403)
        # Administrators choose read or edit.
        self.switch_to(REVIEWER)
        self.assertIn('name="permission"', self.client.get(BOOKMARK).text)
        self.meet("12345678-0000-4000-b000-000000000009", "Twin", "twin@example.test")
        self.share("twin@example.test", permission="edit")
        self.assertEqual(self.grants()["12345678-0000-4000-b000-000000000009"], "edit")

    def review_setup(self):
        self.meet(EDITOR, "Eda Editor", "eda@example.test")
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        self.grant(REVIEWER, "read")
        self.switch_to(EDITOR)
        self.assertEqual(self.save_form("Pump drawing v3", "Approved content\nNew wiring table").status_code, 303)
        with catalog.connection(self.database) as db:
            return db.execute("SELECT id FROM revisions WHERE approved=0").fetchone()["id"]

    def decide(self, rid, decision, note="", **fields):
        """Post the review form with the published version its page was compared with."""
        detail = self.client.get("/review/old-42/" + rid).text
        shown = re.search(r'name="current" value="([^"]+)"', detail)
        fields = {"current": shown[1] if shown else "", **fields}
        return self.client.post(
            "/review/old-42/" + rid, data={"decision": decision, "note": note, **fields}, headers={"Origin": WEB}
        )

    def test_administrators_review_and_publish_drafts_with_their_files(self):
        rid = self.review_setup()
        self.assertIn("is waiting for approval", self.client.get(BOOKMARK).text)
        self.assertEqual(self.client.get("/review").status_code, 403)
        self.switch_to(REVIEWER)
        home = self.client.get("/").text
        self.assertIn('<a href="/review">Review drafts</a>', home)
        queue = self.client.get("/review").text
        self.assertIn("Pump drawing v3", queue)
        self.assertIn("By Eda Editor", queue)
        self.assertIn("1 draft of this document is waiting for review", self.client.get(BOOKMARK).text)
        detail = self.client.get("/review/old-42/" + rid).text
        self.assertIn('<span class="add">+ New wiring table</span>', detail)
        self.assertIn("Title: Test pump drawing → Pump drawing v3", detail)
        self.assertEqual(
            self.client.post("/review/old-42/" + rid, data={"decision": "publish", "note": ""}).status_code, 403
        )
        done = self.decide(rid, "publish")
        self.assertEqual(done.headers["location"], "/review?done=published")
        self.assertIn("No drafts are waiting for review.", self.client.get("/review?done=published").text)
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT current FROM documents WHERE id='old-42'").fetchone()[0], rid)
            review = db.execute("SELECT reviewer,decision FROM reviews").fetchone()
            files = db.execute("SELECT count(*) FROM attachments WHERE revision=?", (rid,)).fetchone()[0]
            history = db.execute("SELECT count(*) FROM revisions WHERE approved=1").fetchone()[0]
        self.assertEqual(tuple(review), (REVIEWER, "published"))
        self.assertEqual(files, 1)
        self.assertEqual(history, 2)
        # Readers see the new text; the old file address keeps working.
        reader = self.client.get("/api/documents/old-42", headers=self.bearer()).json()
        self.assertEqual(reader["title"], "Pump drawing v3")
        self.assertEqual(self.client.get("/api/attachments/drawing42", headers=self.bearer()).content, self.attachment)
        # A second decision on the same draft is refused.
        again = self.client.post(
            "/review/old-42/" + rid, data={"decision": "return", "note": "late"}, headers={"Origin": WEB}
        )
        self.assertEqual(again.headers["location"], "/review?done=gone")
        self.switch_to(EDITOR)
        self.assertNotIn("waiting for approval", self.client.get(BOOKMARK).text)

    def test_returned_drafts_carry_the_reviewers_note(self):
        rid = self.review_setup()
        self.switch_to(REVIEWER)
        done = self.client.post(
            "/review/old-42/" + rid,
            data={"decision": "return", "note": "Please add the pump curve."},
            headers={"Origin": WEB},
        )
        self.assertEqual(done.headers["location"], "/review?done=returned")
        self.assertNotIn("Pump drawing v3", self.client.get("/review").text)
        self.switch_to(EDITOR)
        page = self.client.get(BOOKMARK).text
        self.assertIn("was returned by Rev Reviewer: “Please add the pump curve.”", page)
        self.assertIn("Reviewer's note: “Please add the pump curve.”", self.client.get("/edit/old-42").text)
        # Saving again puts the new draft back in the queue.
        self.save_form("Pump drawing v4", "Approved content\nPump curve")
        self.switch_to(REVIEWER)
        queue = self.client.get("/review").text
        self.assertIn("Pump drawing v4", queue)
        self.assertNotIn("Pump drawing v3", queue)

    def test_review_needs_an_administrator_with_access_to_the_document(self):
        self.review_setup()
        outsider = {"https://onesa.eu/claims/roles": ["administrator"]}
        listing = self.client.get("/review", headers=self.bearer(PORTAL, **outsider))
        self.assertEqual(listing.status_code, 200)
        self.assertIn("No drafts are waiting for review.", listing.text)
        refused = self.client.get("/review", headers={**self.bearer(MEMBER), "Accept": "text/html"})
        self.assertEqual(refused.status_code, 403)
        self.assertIn("Only Onesa administrators review drafts.", refused.text)

    def test_help_names_administrators_to_signed_in_staff_only(self):
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        self.assertNotIn("mailto:", self.client.get("/help").text)
        self.switch_to(MEMBER)
        self.assertIn('<a href="mailto:rev@example.test">Rev Reviewer</a>', self.client.get("/help").text)

    # Reviewing over a published version that moved on.

    def second_editor_draft(self):
        """Two drafts of the same published version, by two editors."""
        first = self.review_setup()
        with catalog.connection(self.database) as db:
            db.execute(
                "INSERT INTO revisions VALUES('old-42','other-draft',?,'2026-10-16T08:00:00Z','Other title','Other text','',0)",
                (PORTAL,),
            )
        self.switch_to(REVIEWER)
        return first, "other-draft"

    def test_publishing_never_replaces_a_version_the_reviewer_did_not_see(self):
        first, second = self.second_editor_draft()
        open_page = self.client.get("/review/old-42/" + second).text
        self.assertIn('name="current" value="02"', open_page)
        self.assertNotIn("published version changed after this draft", open_page)
        self.assertEqual(self.decide(first, "publish").headers["location"], "/review?done=published")
        # The page opened earlier compared this draft with revision 02.
        for stale in ("02", ""):
            late = self.decide(second, "publish", current=stale)
            self.assertEqual(late.headers["location"], "/review?done=changed")
        current = self.client.get("/api/documents/old-42", headers=self.bearer()).json()
        self.assertEqual(current["title"], "Pump drawing v3")
        # Opened again, the page warns: publication counts, not when a draft was written.
        with catalog.connection(self.database) as db:
            db.execute("UPDATE revisions SET created='2026-10-15T09:00:00Z' WHERE id=?", (first,))
        self.assertIn("published version changed after this draft", self.client.get("/review/old-42/" + second).text)
        self.assertEqual(self.decide(second, "publish").headers["location"], "/review?done=published")

    def test_updated_dates_and_edit_warning_use_the_time_of_publication(self):
        rid = self.review_setup()
        self.switch_to(REVIEWER)
        self.decide(rid, "publish")
        with catalog.connection(self.database) as db:
            db.execute("UPDATE revisions SET created='2026-10-20T08:00:00Z' WHERE id=?", (rid,))
            db.execute("UPDATE reviews SET decided='2026-11-18T09:00:00Z' WHERE revision=?", (rid,))
            db.execute(
                "INSERT INTO revisions VALUES('old-42','mine',?,'2026-11-01T08:00:00Z','Mine','Mine','',0)", (EDITOR,)
            )
        self.assertIn("Updated 18 Nov 2026", self.client.get("/").text)
        self.assertIn("Updated 18 Nov 2026", self.client.get(BOOKMARK).text)
        self.switch_to(EDITOR)
        self.assertIn("A newer version was published after you saved this draft", self.client.get("/edit/old-42").text)

    # Sessions that lapse on a form or a file.

    def test_sharing_after_the_session_lapses_returns_to_the_document(self):
        self.meet(PORTAL, "Pat Portal", "pat@example.test")
        self.switch_to(EDITOR)
        self.lapse_session()
        # The Origin check still comes first.
        self.assertEqual(self.share("pat@example.test", origin="https://evil.example.test").status_code, 403)
        remove = self.client.post("/share/old-42/remove", data={"principal": MEMBER}, headers={"Origin": WEB})
        for answer in (self.share("pat@example.test"), remove):
            self.assertEqual(answer.status_code, 303)
            self.assertEqual(
                parse_qs(urlsplit(answer.headers["location"]).query)["next"], [BOOKMARK + "?share=again"]
            )
        self.assertEqual(self.grants(), {EDITOR: "edit", MEMBER: "read"})
        self.switch_to(EDITOR)
        self.assertIn("wasn't changed", self.client.get(BOOKMARK + "?share=again").text)
        # A browser without a session learns nothing about the document.
        self.client.cookies.clear()
        self.assertEqual(self.share("pat@example.test").headers["location"], "/sign-in")
        # API callers keep their plain answer.
        denied = self.client.post(
            "/share/old-42", data={"email": "pat@example.test"},
            headers={"Origin": WEB, **self.bearer(EDITOR, exp=int(time.time()) - 1)},
        )
        self.assertEqual(denied.status_code, 401)

    def test_review_note_survives_a_lapsed_session_for_the_same_reviewer(self):
        rid = self.review_setup()
        self.switch_to(REVIEWER)
        self.lapse_session()
        answer = self.client.post(
            "/review/old-42/" + rid, data={"decision": "return", "note": "Add the pump curve"}, headers={"Origin": WEB}
        )
        self.assertEqual(answer.status_code, 303)
        self.assertEqual(
            parse_qs(urlsplit(answer.headers["location"]).query)["next"], ["/review/old-42/" + rid]
        )
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM reviews").fetchone()[0], 0)
        # Another reviewer never sees the note.
        self.meet(ADMIN, "Other Admin", "admin@example.test", admin=True)
        self.grant(ADMIN, "read")
        other = self.client.get(
            "/review/old-42/" + rid,
            headers=self.bearer(ADMIN, **{"https://onesa.eu/claims/roles": ["administrator"]}),
        )
        self.assertEqual(other.status_code, 200)
        self.assertNotIn("Add the pump curve", other.text)
        self.switch_to(REVIEWER)
        page = self.client.get("/review/old-42/" + rid).text
        self.assertIn("still waiting for your decision", page)
        self.assertIn(">Add the pump curve</textarea>", page)
        self.assertEqual(self.decide(rid, "return", "Add the pump curve").headers["location"], "/review?done=returned")
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM review_notes").fetchone()[0], 0)
        # Without any session to recognise, the note is given back on the page.
        self.client.cookies.clear()
        lost = self.client.post(
            "/review/old-42/" + rid, data={"decision": "return", "note": "Keep me"}, headers={"Origin": WEB}
        )
        self.assertEqual(lost.status_code, 401)
        self.assertIn("Keep me</textarea>", lost.text)

    def test_file_links_renew_a_lapsed_session_and_check_access(self):
        self.switch_to(MEMBER)
        self.assertIn('href="/files/drawing42"', self.client.get(BOOKMARK).text)
        file = self.client.get("/files/drawing42")
        self.assertEqual(file.content, self.attachment)
        self.assertTrue(file.headers["content-disposition"].startswith("attachment;"))
        self.lapse_session()
        answer = self.client.get("/files/drawing42")
        self.assertEqual(answer.status_code, 303)
        self.assertEqual(answer.headers["location"], "/sign-in?next=%2Ffiles%2Fdrawing42")
        self.assertEqual(self.client.get(self.initiate("/files/drawing42")).headers["location"], "/files/drawing42")
        outsider = self.client.get("/files/drawing42", headers={**self.bearer(PORTAL), "Accept": "text/html"})
        self.assertEqual(outsider.status_code, 404)
        self.assertIn("File unavailable", outsider.text)

    # Unsaved text.

    def test_text_from_an_interrupted_renewal_waits_for_its_author(self):
        self.switch_to(EDITOR)
        self.lapse_session()
        saving = self.save_form("Kept title", "Kept text")
        interrupted = parse_qs(urlsplit(saving.headers["location"]).query)["state"][0]
        # Someone else signs in on this browser first and sees nothing.
        self.switch_to(MEMBER)
        self.assertNotIn("changes that weren't saved", self.client.get("/").text)
        self.assertEqual(self.client.get("/drafts/recovered").headers["location"], "/")
        self.switch_to(EDITOR)
        self.assertIn("changes that weren't saved", self.client.get("/").text)
        self.assertIn("changes to this document that weren't saved", self.client.get(BOOKMARK).text)
        self.assertIn("Kept text</textarea>", self.client.get("/drafts/recovered").text)
        with catalog.connection(self.database) as db:
            expires = db.execute("SELECT expires FROM pending_drafts").fetchone()[0]
        self.assertGreater(expires, time.time() + 3000)
        self.assertTrue(interrupted)
        self.save_form("Kept title", "Kept text")
        self.assertEqual(self.client.get("/drafts/recovered").headers["location"], "/")

    def test_two_tabs_can_sign_in_at_the_same_time(self):
        self.switch_to(EDITOR)
        self.lapse_session()
        saving = self.save_form("Tab one", "Text from tab one")
        first = parse_qs(urlsplit(saving.headers["location"]).query)
        second = self.initiate("/review")
        # Tab two finishes first; tab one still saves its text afterwards.
        self.signer_uid = EDITOR
        self.assertEqual(self.client.get(second).headers["location"], "/review")
        self.auth = first
        done = self.client.get("/callback?code=fixture-code&state=" + first["state"][0])
        self.assertEqual(done.headers["location"], BOOKMARK + "?draft=saved")
        with catalog.connection(self.database) as db:
            self.assertEqual(db.execute("SELECT body FROM revisions WHERE approved=0").fetchone()[0], "Text from tab one")
        # Each attempt still works only once, and the shared binding is gone.
        self.assertEqual(self.client.get(second).status_code, 400)
        self.assertNotIn("__Host-docs-challenge", self.client.cookies)

    def test_another_browser_cannot_finish_a_sign_in(self):
        callback = self.initiate(BOOKMARK)
        other = self.start()
        other.get("/sign-in")
        self.assertEqual(other.get(callback).status_code, 400)
        self.assertEqual(self.client.get(callback).status_code, 303)

    def test_expired_sign_in_offers_the_original_destination(self):
        callback = self.initiate(BOOKMARK)
        with catalog.connection(self.database) as db:
            db.execute("UPDATE challenges SET expires=1")
        late = self.client.get(callback, headers={"Accept": "text/html"})
        self.assertEqual(late.status_code, 400)
        self.assertIn('href="/sign-in?next=' + BOOKMARK.replace("/", "%2F") + '">Sign in again</a>', late.text)

    def test_wrong_account_can_switch_to_another_one(self):
        callback = self.initiate(BOOKMARK) + "&error=access_denied&error_description=" + (
            "Onesa+access+is+unavailable+for+this+application."
        )
        page = self.client.get(callback.replace("code=fixture-code&", "")).text
        self.assertIn(
            'href="/sign-in?prompt=login&amp;next=' + BOOKMARK.replace("/", "%2F") + '">Use a different account</a>', page
        )
        start = self.client.get("/sign-in?prompt=login&next=" + BOOKMARK)
        self.assertEqual(parse_qs(urlsplit(start.headers["location"]).query)["prompt"], ["login"])
        blocked = self.client.get(
            BOOKMARK, headers={**self.bearer(products=[]), "Accept": "text/html"}
        )
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("Use a different account</a>", blocked.text)

    # Reading.

    def test_format_and_links_stay_the_same_after_an_edit_is_published(self):
        source = "https://github.com/DruHustle/example/blob/" + "a" * 40 + "/docs/guide/setup.md"
        with catalog.connection(self.database) as db:
            db.execute("UPDATE revisions SET source=?,body=? WHERE id='02'", (source, "[Next](../next.md)"))
        rid = self.review_setup()
        body = "graph TD is plain text here\n\n[Next](../next.md) [Top](#top) [Here](/docs/a/b) ![Plan](plan.png)"
        self.save_form("Pump drawing v3", body)
        with catalog.connection(self.database) as db:
            rid = db.execute("SELECT id FROM revisions WHERE approved=0 ORDER BY rowid DESC").fetchone()[0]
        self.switch_to(REVIEWER)
        base = "https://github.com/DruHustle/example/blob/" + "a" * 40 + "/docs/"
        for view in ("/review/old-42/" + rid, BOOKMARK):
            page = self.client.get(view).text
            if view == BOOKMARK:
                self.decide(rid, "publish")
                page = self.client.get(view).text
                self.assertNotIn("View the approved source", page)
            self.assertNotIn("Diagram source", page)
            self.assertIn('<a href="' + base + 'next.md">Next</a>', page)
            self.assertIn('<a href="#top">Top</a> <a href="/docs/a/b">Here</a>', page)
            self.assertIn('<a href="' + base + 'guide/plan.png">Image: Plan</a>', page)

    def test_relative_links_without_a_known_source_are_plain_text(self):
        from internal_documents import render

        shown, _ = render.markdown("[*Next* step](next.md) and ![Plan](plan.png) [Web](https://example.test/a)", "T")
        self.assertEqual(
            shown, '<p><em>Next</em> step and Image: Plan <a href="https://example.test/a">Web</a></p>\n'
        )

    def test_headings_never_take_the_page_s_own_ids(self):
        from internal_documents import render

        shown, outline = render.markdown("## Sharing\n\n## Changes\n\n## Share-hint", "T")
        self.assertEqual([slug for slug, _ in outline], ["sharing-2", "changes-2", "share-hint-2"])

    def test_checklists_show_boxes_without_bullets(self):
        from internal_documents import render

        shown, _ = render.markdown("- [ ] Pump\n- [x] Valve\n\nText\n\n- plain", "T")
        self.assertIn('<ul class="checklist">\n<li>☐ Pump</li>\n<li>☑ Valve</li>', shown)
        self.assertIn("<ul>\n<li>plain</li>", shown)

    def test_search_ignores_case_beyond_ascii(self):
        self.add_document("lager", "engineering", "Übersicht Lagerhöhe", "Maße der Straße", "/docs/lager/plan")
        for words in ("übersicht", "ÜBERSICHT", "lagerHÖHE", "maße", "MASSE", "strasse", "u\u0308bersicht"):
            with self.subTest(words):
                found = self.client.get("/api/documents", params={"q": words}, headers=self.bearer()).json()
                self.assertEqual([row["id"] for row in found], ["lager"])

    def test_published_edits_are_numbered_while_imported_names_stay(self):
        rid = self.review_setup()
        self.switch_to(REVIEWER)
        self.decide(rid, "publish")
        page = self.client.get(BOOKMARK).text
        self.assertIn(" · Version 2</p>", page)
        self.assertIn("<li>Version 2 (current)<small>", page)
        self.assertIn("<li>Revision 02<small>", page)
        self.assertNotIn("Revision " + rid, page)

    # Sharing and roles.

    def test_edit_access_without_the_editor_role_is_explained(self):
        self.meet(PORTAL, "Pat Portal", "pat@example.test")
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        self.grant(REVIEWER, "read")
        self.switch_to(REVIEWER)
        # The role is unknown for people last seen before it was recorded.
        with catalog.connection(self.database) as db:
            db.execute("DELETE FROM people_roles WHERE id=?", (PORTAL,))
        self.assertIn("share=added", self.share("pat@example.test", permission="edit").headers["location"])
        self.assertNotIn("until their account has the editor role", self.client.get(BOOKMARK).text)
        self.assertIn("share=read", self.share("pat@example.test", permission="read").headers["location"])
        self.assertIn("Access changed to Can read.", self.client.get(BOOKMARK + "?share=read").text)
        self.assertIn("share=same", self.share("pat@example.test", permission="read").headers["location"])
        with catalog.connection(self.database) as db:
            db.execute("INSERT INTO people_roles VALUES(?,0)", (PORTAL,))
        self.assertIn("share=no-role", self.share("pat@example.test", permission="edit").headers["location"])
        page = self.client.get(BOOKMARK + "?share=no-role").text
        self.assertIn("they can only read for now", page)
        self.assertIn("Can only read until their account has the editor role", page)

    def test_administrators_choose_between_accounts_with_the_same_email(self):
        twin = "12345678-0000-4000-b000-000000000009"
        self.meet(PORTAL, "Pat Portal", "pat@example.test")
        self.meet(twin, "Pat Twin", "pat@example.test")
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        self.grant(REVIEWER, "read")
        self.switch_to(REVIEWER)
        before = self.grants()
        page = self.share("pat@example.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Which account do you mean?", page.text)
        self.assertIn("Pat Twin", page.text)
        self.assertEqual(self.grants(), before)

        def choose(principal):
            return self.client.post(
                "/share/old-42", headers={"Origin": WEB},
                data={"email": "pat@example.test", "permission": "read", "principal": principal},
            )

        # Only an account that really uses the address can be chosen.
        self.assertIn("Which account do you mean?", choose(ADMIN).text)
        self.assertEqual(self.grants(), before)
        self.assertIn("share=added", choose(twin).headers["location"])
        self.assertEqual(self.grants(), {**before, twin: "read"})

    def test_editor_learns_when_no_administrator_can_review_a_draft(self):
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        self.switch_to(EDITOR)
        self.save_form("Pump drawing v3", "New")
        for address in (BOOKMARK, BOOKMARK + "?draft=saved"):
            self.assertIn("your draft may not be reviewed", self.client.get(address).text)
        self.share("rev@example.test")
        for address in (BOOKMARK, BOOKMARK + "?draft=saved"):
            self.assertNotIn("your draft may not be reviewed", self.client.get(address).text)

    def test_administrators_not_seen_for_months_are_not_offered(self):
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        with catalog.connection(self.database) as db:
            self.assertEqual([row["id"] for row in catalog.administrators(db)], [REVIEWER])
            db.execute("UPDATE people SET seen=strftime('%Y-%m-%dT%H:%M:%fZ','now','-91 days')")
            self.assertEqual(catalog.administrators(db), [])

    def test_existing_store_gains_the_new_tables_and_keeps_its_records(self):
        self.meet(REVIEWER, "Rev Reviewer", "rev@example.test", admin=True)
        with catalog.connection(self.database) as db:
            before = [tuple(row) for row in db.execute("SELECT * FROM people")]
            db.execute("DROP TABLE people_roles")
            db.execute("DROP TABLE review_notes")
        self.assertEqual(self.client.get("/readyz").status_code, 503)
        self.client = self.start()
        self.assertEqual(self.client.get("/readyz").status_code, 200)
        with catalog.connection(self.database) as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM people")], before)
            self.assertFalse(catalog.not_an_editor(db, REVIEWER))

    # Forms.

    def test_long_and_untitled_drafts_come_back_to_the_editor(self):
        self.switch_to(EDITOR)
        # Percent encoding makes this text far larger than its two million characters.
        saved = self.save_form("Long", "ä" * 1_000_000)
        self.assertEqual(saved.headers["location"], BOOKMARK + "?draft=saved")
        for title, body, message in (
            ("   ", "Text to keep", "A document needs a title."),
            ("t" * 513, "Text to keep", "A title can have up to 512 characters."),
            ("Fine", "Text to keep" + "x" * 2_000_000, "This text has 2,000,012."),
        ):
            answer = self.save_form(title, body)
            self.assertEqual(answer.status_code, 422)
            self.assertIn(message, answer.text)
            self.assertIn("Text to keep", answer.text)
        self.save_form("  Trimmed  ", "Text")
        with catalog.connection(self.database) as db:
            titles = [row[0] for row in db.execute("SELECT title FROM revisions WHERE approved=0 ORDER BY rowid")]
        self.assertEqual(titles, ["Long", "Trimmed"])
        # Someone who never signed in here can't make the service read that much.
        self.client.cookies.clear()
        self.assertEqual(self.save_form("Long", "ä" * 1_000_000).status_code, 413)

    def test_head_requests_answer_pages_but_never_use_up_sign_in_state(self):
        self.assertEqual(self.client.head("/").status_code, 200)
        self.assertEqual(self.client.head("/readyz").status_code, 200)
        page = self.client.head("/help")
        self.assertEqual((page.status_code, page.content), (200, b""))
        self.assertGreater(int(page.headers["content-length"]), 0)
        self.assertEqual(self.client.head(BOOKMARK).status_code, 303)
        callback = self.initiate(BOOKMARK)
        self.assertEqual(self.client.head(callback).status_code, 405)
        self.assertEqual(self.client.head("/sign-in").status_code, 405)
        self.assertEqual(self.client.get(callback).status_code, 303)

    def test_page_titles_name_searches_and_collections(self):
        self.assertIn("<title>Search: pump · Internal Documents</title>", self.client.get("/?q=pump", headers=self.bearer()).text)
        self.assertIn(
            "<title>Engineering documents · Internal Documents</title>",
            self.client.get("/?collection=engineering", headers=self.bearer()).text,
        )

if __name__ == "__main__":
    unittest.main()
