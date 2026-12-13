# Onesa Documents

This public source repository owns two independently released editions. Internal document bytes, users, access-control lists, session records, databases and secrets must remain in private storage, never in this public repository or public artifact. Public material includes Developer Docs and other approved external publications. Internal collections include Engineering, HR, operations and other company records. Both editions use the user's original document URLs where supported.

| Edition | Canonical origin | Release and access |
| --- | --- | --- |
| Public Documents | https://docs.onesa.eu | Standalone static files. Every published guide and download is available without sign-in. |
| Internal Documents | https://docs.internal.onesa.eu | Authenticated web application, document API, private metadata and attachment storage. A document-specific permission is required on every access. |

Use the same document path under the internal origin when updating an internal bookmark. The public build reads only approved public inputs. The internal service owns its private database and attachments.

## Public build

The imported public release reproduces the existing site's approved developer guides, search index, diagrams, PDF downloads, images, and front-end assets. `public/release.json` binds the source deployment and every public file to a digest. The Onesa AI display name is applied only to the listed public text assets after their original hashes pass. The builder verifies the resulting bytes against `display_name_files`. Existing URLs, approved archive parts, PDF filenames and downloads stay intact.

`python public/tools/build.py /tmp/onesa-public-dist` produces a fresh static root with no need for Portal, Identity, the internal service or the original hosting provider. Use the `public` project root and its `vercel.json` for preview/production. No catch-all should turn a missing internal URL into a successful public response. Additional approved external publications use explicit title, slug, source checksum and format entries in `public/publications.json`; publish only reviewed external sources. Store limited or private documents solely in the internal store.

Before approving a replacement public edition for the five guide summaries and assistant page, run `python public/tools/check_discovery.py /path/to/built-candidate`. This offline check expects the current Docusaurus output layout. It compares the five rendered descriptions with their social tags and compiled guide and sidebar metadata. The 120–160 character range is an editorial check for these guides. It also checks that the public assistant offers four questions and links to the guides in the initial HTML and includes the help title and links in compiled JavaScript.

The publisher verifies the original archive and display-name changes before applying the public guide update. The approved input in `public/discovery.json` contains five summaries and two public page components. It excludes authenticated assistant code. To reproduce the input, run `node public/tools/compile_guides.cjs /path/to/reviewed/onesa-ai-platform` with the versions listed in that tool. It reads only the pinned source revision. Run this offline release step only against reviewed source. The standard Python build does not run Node or fetch remote code.

Review the changes to seven HTML files and eight matching Docusaurus chunks, verify hydration and in-app navigation on mobile and desktop, then independently compare the output to `public/discovery_hashes.json`. Input and output digests are pinned in the public release test. A new upstream edition or a changed module map requires review before the update can be used again.

## Internal pilot

Install `python -m pip install -r requirements.txt` with Python 3.12 and run `python -m unittest discover -s tests -v`. Start using `uvicorn internal_documents.app:create --factory --host 127.0.0.1 --port 8000 --no-access-log` behind TLS, or build the repository Dockerfile. Mount a private encrypted persistent volume at `/srv/docs`. `/healthz` is process liveness only; `/readyz` checks the private SQLite schema and write-lock availability and returns 503 if the persistent store is missing or unavailable. The Docker image uses `/readyz` for its container health check. It contains server-side sessions, ACLs, drafts and attachments. Keep it and its backups outside source control and the public deployment. Configure access logs to omit callback query strings.

| Configuration | Staging / production settings |
| --- | --- |
| DOCS_ISSUER | Exact HTTPS Auth0 custom domain. Production issuer is `https://auth.onesa.eu/`. |
| DOCS_AUDIENCE | Dedicated resource identifier `https://api.docs.onesa.eu`. This identifier does not act as a content origin. |
| DOCS_CLIENT_ID, DOCS_CLIENT_SECRET | Confidential web client registered for the internal product and its exact environment-specific callback. Set the secret directly or supply its file path in `DOCS_CLIENT_SECRET_FILE`. |
| DOCS_ORIGIN | Production is `https://docs.internal.onesa.eu`. Use a protected separate hostname for staging. |
| DOCS_ENVIRONMENT | The Docker image defaults to `production` and enforces the two canonical production origins. Explicitly override to `staging` only on isolated nonproduction deployments with their own OIDC client, hostname, and private data. |
| DOCS_DATA | Private writable directory for document data and the issuer-specific public signing-key cache. The service enforces directory mode `0700` and SQLite database mode `0600`; startup fails if those restrictions cannot be applied. |

Signed-out visitors to the internal homepage see how to sign in or register. Internal Documents offers user registration at `/register` and administrator applications at `/register?audience=admin`. Both start enrollment on the fixed HTTPS `DOCS_ACCOUNT_ORIGIN` (defaults to `https://account.onesa.eu` for the production Auth0 issuer, otherwise to the configured issuer). Configure Identity’s registration return for `internal-documents` on the web as `https://docs.internal.onesa.eu/registration/return`. A valid browser-bound, one-use return tries the existing provider session through the Docs client’s authorization flow. If approval or interaction is required, the visitor stays in Internal Documents and can sign in to the original bookmark. Document access continues to require a product grant and the document’s ACL.

The sign-in flow uses Authorization Code with S256 PKCE, nonce and one-use browser-bound state. Signed access tokens must match the configured issuer and resource. The Onesa UUID and scoped products/roles are namespaced claims. The canonical grant is `internal-documents`. Previously approved `engineering-documents` identities remain eligible **only for the engineering collection** and still require per-document ACLs. Search, metadata, preview, drafts and attachment downloads apply the same restriction. HR access requires an explicit ACL plus canonical Internal Documents access. Portal and Identity administrators inherit no document grants.

Internal Documents always ends its local session when a user signs out. Enable `DOCS_AUTH0_LOGOUT_ENABLED=true` after the dedicated Docs client allows the exact `DOCS_ORIGIN` plus `/signed-out` as a logout return URL and the reviewed Cloudflare Worker supports the handoff. The pages' Content Security Policy lets a form continue only to Internal Documents itself, the configured issuer and the Account origin; the provider sign-out redirect needs the issuer entry. The browser then continues to Auth0 to end the shared SSO session. Until then, the signed-out page says other Onesa apps may still be signed in, and its **Sign in again** link asks the provider for credentials (`prompt=login`), so a shared browser never silently resumes the previous person's session.

Document pages show each stored revision in a reading view without changing it. The format comes from the extension of the revision's source file and otherwise from the text itself. Markdown is rendered with markdown-it-py with raw HTML turned off, so HTML inside a document appears as text. Tables scroll inside their own region. Images become links, because the CSP blocks remote images. JSON is pretty-printed, and Mermaid, YAML and similar sources appear as labelled monospace text. **View plain text** shows the stored Markdown. The API keeps returning the stored text unchanged. The home page groups documents by collection and product and filters by collection. Editors open `/edit/<document ID>` from the document's **Edit** button; that page posts to the same draft endpoint. `/help` explains access, sign-in, search and editing without sign-in.

Sign-in asks for `openid profile email`. Each sign-in records the person's Onesa UUID, name, **verified** email and administrator role in the private `people` table; an unverified address is never stored. A document's editors share it with colleagues by work email from its **Sharing** section (read access only); Onesa administrators may grant read or edit and remove any grant except their own. An email must name exactly one person who has signed in, so accounts are never matched or merged by email. Saved drafts wait in **Review drafts** (`/review`) for administrators, who see only drafts of documents they can already open: administrators still inherit no document grants. Publishing makes the draft the current revision, records the decision in `reviews`, and carries the previous revision's attachments forward; an earlier attachment address keeps working while its file is unchanged. Returning a draft records an optional note that the editor sees on the document and the Edit page. Revision history names colleagues who have signed in and shows imported authors' names as imported. Signed-in staff see the administrators who use Internal Documents as contacts on `/help` and on an empty home page; the public `/help` shows no addresses.

Browser visitors get an HTML explanation and a next step for errors such as an unknown page, an expired sign-in, an unavailable document or missing product approval. `/api/*`, `/healthz`, `/readyz` and non-browser clients keep JSON error bodies. Responses carry HSTS and `X-Robots-Tag: noindex, nofollow`.

## Test locally

`python -m unittest discover -s tests -v` covers the service, and `node --test tests/internal-documents-worker.test.mjs` covers the edge Worker. `python tests/e2e/harness.py` runs the real service over HTTPS on `https://localhost:8443` with a stand-in sign-in on port 8444 and synthetic documents and people only; it accepts no production settings and contacts no Onesa service. The browser suite in `tests/e2e` drives that fixture at 1440 px and 375 px and checks every page against WCAG 2.2 AA with axe: run `npm ci`, `npx playwright install chromium` and `npx playwright test` there. Set `HARNESS_PYTHON` if `python3` lacks the requirements.

## Deploy Internal Documents on the Oracle host

Use the existing host's Docker Engine, Compose v2 and host-network Cloudflare Tunnel. Set these deployment values on the Oracle host:

| Variable | Value |
| --- | --- |
| `DOCS_HOST_PORT` | Port reserved for Documents on host loopback. Check existing listeners and container port mappings before assigning it. |
| `DOCS_VOLUME` | Absolute path on the encrypted private volume containing the restored catalog or reviewed import described below. The directory and database must be writable by container UID 10001. Compose requires an existing directory. |
| `DOCS_CLIENT_ID` | Production Onesa Auth0 confidential Docs client ID, registered with callback `https://docs.internal.onesa.eu/callback` and the Docs API audience. |
| `DOCS_CLIENT_SECRET_PATH` | Absolute path to that client's secret file, outside the checkout. Standalone Compose bind-mounts file-backed secrets. Restrict the file to UID 10001 with mode 0400, or use the equivalent host-mapped UID with a remapped Docker engine. |

From the checked-out release revision, build the image on the Oracle host. The Dockerfile, dependencies and application source come from the same commit.

```sh
set -eu
revision=$(git rev-parse HEAD)
export DOCS_IMAGE="onesa-internal-documents:${revision}"
git archive "$revision" Dockerfile requirements.txt internal_documents |
  docker build --label "org.opencontainers.image.revision=$revision" -t "$DOCS_IMAGE" -
```

For a first import, run the private migration procedure below on the Oracle volume. Once the volume contains the catalog, start the service in the same shell. The image uses the database readiness probe on port 8000.

```sh
docker compose -f deploy/compose.oracle.yaml up -d --wait
curl -fsS "http://127.0.0.1:$DOCS_HOST_PORT/readyz"
```

### Cloudflare edge for the internal hostname

Deploy `deploy/cloudflare/internal-documents.mjs` as a module Worker in the Onesa account. Under **Settings → Domains & Routes**, attach the exact Custom Domain `docs.internal.onesa.eu`. Cloudflare creates the DNS record and certificate for this nested hostname. Disable the `workers.dev` and preview URLs. Keep request URLs and callback query strings out of Worker logs and traces.

Until the Oracle service is ready, leave `DOCUMENTS_SERVICE` unbound. The Worker returns 503 on the canonical hostname without reading document data. This allows verification of DNS and the edge certificate before cutover.

After confirming the private host's readiness, register a single HTTP VPC Service against the existing host-network Oracle production tunnel. Select its loopback IPv4 address `127.0.0.1` and the reserved HTTP port `DOCS_HOST_PORT` from the running Compose service. Under the Worker's **Bindings**, bind that VPC Service with the exact name `DOCUMENTS_SERVICE`. This hostname's DNS belongs to the Worker Custom Domain. The VPC binding reaches Oracle without a separate public tunnel hostname. See [Cloudflare Custom Domains](https://developers.cloudflare.com/workers/configuration/routing/custom-domains/) and [VPC Services](https://developers.cloudflare.com/workers-vpc/get-started/).

Verify anonymous `/api/documents` returns 401, a protected bookmark redirects through Onesa sign-in, and a controlled reader sees only authorized documents after returning. Recheck downloaded bytes and retained bookmark paths against the private source. Removing the binding returns the edge to the 503 maintenance response while preserving the domain, certificate and stored documents. Retain the previous image and private backup for rollback.

### Isolated Oracle staging

Use `deploy/compose.oracle.staging.yaml` on its own with the exact candidate image, a free loopback port, and a private staging environment file. Set the `DOCS_STAGE_*` values for the protected Docs hostname, separate Identity issuer and Account origins, Docs audience and confidential client, mounted client secret, and separate writable staging volume. The app rejects the production Docs and Identity hostnames in staging.

Allow exactly the staged Docs origin plus `/callback` on the staged confidential client. Set the staged Account registration return for `internal-documents` web to that same Docs origin plus `/registration/return`. Start with `docker compose --env-file "$DOCS_STAGE_ENV_FILE" -f deploy/compose.oracle.staging.yaml up -d --wait`. Verify `/readyz` on the staging loopback port before connecting the protected staged route. Use synthetic records and controlled reader, editor, and administrator accounts to qualify staging workflows.

## Inventory, import and recovery

`inventory/engineering-material.csv` identifies 553 Git-tracked document candidates from nine Onesa repositories by full commit, path and blob hash. It grants neither editorial approval nor reader access. Reconcile protected engineering material, HR, operations, other departmental sources, effective ACLs, cloud storage, aliases and approved versions separately with their owners. Preserve source authorship, stable document/revision/attachment IDs, bookmarks and tenant ACLs. Do not put any private content into this repository, including the HR index at record level.

Import an owner-reviewed manifest and objects with `python -m internal_documents DATABASE MANIFEST --sha256 EXPECTED_HASH`. Supply original IDs, document `collection`, product and discipline, original author, bookmark, revisions, approvals, original attachment IDs and digests and reviewed user ACLs. Store attachment bytes alongside the manifest as `objects/<sha256>`. The importer operates transactionally, checks independent counts and file hashes, and rejects conflicting existing records. Keep the manifest and `objects/` directory inside the private `DOCS_DATA` volume and outside the public source repository; the CLI rejects manifests outside that volume and secures its directory and SQLite file. The root `.gitignore` and `.dockerignore` exclude common import-data paths. Legacy schema-1 engineering exports without a collection must include the explicit top-level `legacy_engineering: true` attestation and may contain only engineering records. Every new import must set an explicit `collection` on every document; HR and other non-engineering records cannot use the legacy fallback. Replaying the same manifest leaves subsequent local drafts intact. Git provenance links identify immutable source revisions. Each grant supports exactly `user_id` and `permission` (`read` or `edit`). Preserve the source owner’s conditions, including expiration, before importing any unsupported grant. If a previous importer recorded the same manifest, reconcile its existing grants against the source. Other unsupported record types also require explicit preservation.

Access tokens expire as issued. Cache recognized issuer signing keys for up to 24 hours since a successful fetch, with normal refresh every five minutes. An API restart can use those keys. A missing key or expired access token denies access. A browser session lasts exactly as long as its access token, but the browser keeps the session handle for 8 hours. A page opened after the token expired therefore renews through the provider and restores the original bookmark instead of looking signed out. An editor's unsaved text is never discarded. If a draft is saved after the session lapsed, the service keeps the submitted text for up to 10 minutes, bound to that browser's new sign-in attempt and to the Onesa ID of the lapsed session (identified from its signed but expired token, which never authorizes anything). It saves the draft automatically when the same person returns from sign-in and discards it if someone else signs in. If saving still fails because the document changed or access was removed, the author can review the text at `/drafts/recovered` for one hour (at most three texts per person). Without a recently lapsed session, an outage or a removed permission, the response shows the text back so it can be copied or saved again. A saved draft redirects to its document, where the author can continue it; reloading never saves a second copy. Removing an object ACL affects the next request. Identity changes affect future issuance and any existing self-contained access at its bounded expiry.

Before cutover, restore the private volume to a separate environment and reconcile original and post-backup records, revisions, drafts, ACLs, and attachment hashes. Qualify current-reader/editor/admin workflows, restricted search/downloads, public unsigned bookmarks, and migrated bookmark paths on the internal hostname with real controlled accounts in staging, then repeat applicable production checks. Container smoke tests and local synthetic fixtures establish implementation behavior only.
