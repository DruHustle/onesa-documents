"""Document ownership, exact revision lineage and object permissions."""

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS documents(
 id TEXT PRIMARY KEY, product TEXT NOT NULL, discipline TEXT NOT NULL, author TEXT NOT NULL,
 bookmark TEXT NOT NULL UNIQUE, current TEXT NOT NULL,
 FOREIGN KEY(id,current) REFERENCES revisions(document,id) DEFERRABLE INITIALLY DEFERRED);
CREATE TABLE IF NOT EXISTS revisions(
 document TEXT REFERENCES documents, id TEXT, author TEXT NOT NULL, created TEXT NOT NULL,
 title TEXT NOT NULL, body TEXT NOT NULL, source TEXT NOT NULL, approved INTEGER NOT NULL,
 PRIMARY KEY(document,id));
CREATE TABLE IF NOT EXISTS grants(
 document TEXT REFERENCES documents, principal TEXT, permission TEXT CHECK(permission IN ('read','edit')),
 PRIMARY KEY(document,principal));
CREATE TABLE IF NOT EXISTS objects(digest TEXT PRIMARY KEY, bytes BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS attachments(
 id TEXT PRIMARY KEY, document TEXT NOT NULL, revision TEXT NOT NULL, name TEXT NOT NULL,
 digest TEXT NOT NULL REFERENCES objects, FOREIGN KEY(document,revision) REFERENCES revisions);
CREATE TABLE IF NOT EXISTS imports(digest TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS people(
 id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL, admin INTEGER NOT NULL, seen TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS people_email ON people(email);
CREATE TABLE IF NOT EXISTS reviews(
 document TEXT NOT NULL, revision TEXT NOT NULL, reviewer TEXT NOT NULL,
 decision TEXT NOT NULL CHECK(decision IN ('published','returned')), note TEXT NOT NULL, decided TEXT NOT NULL,
 PRIMARY KEY(document,revision), FOREIGN KEY(document,revision) REFERENCES revisions);
"""

# Readiness must validate the schema used by every production query, not merely
# check that table names exist. SQLite accepts tables with the right names but
# missing columns; SELECT 1 would report those databases as ready before the
# first customer request failed with an unhandled OperationalError.
REQUIRED_COLUMNS = {
    "documents": {"id", "product", "discipline", "author", "bookmark", "current", "collection"},
    "revisions": {"document", "id", "author", "created", "title", "body", "source", "approved"},
    "grants": {"document", "principal", "permission"},
    "objects": {"digest", "bytes"},
    "attachments": {"id", "document", "revision", "name", "digest"},
    "imports": {"digest"},
    "people": {"id", "name", "email", "admin", "seen"},
    "reviews": {"document", "revision", "reviewer", "decision", "note", "decided"},
    "challenges": {"state", "binding", "verifier", "nonce", "destination", "expires"},
    "sessions": {"id", "access_token", "expires"},
    "registration_returns": {"binding", "destination", "expires"},
    "pending_drafts": {
        "id", "challenge", "principal", "document", "base_revision",
        "title", "body", "reason", "created", "expires",
    },
}


def verify_schema(db):
    """Raise DatabaseError unless every production table has its required columns."""
    for table, required in REQUIRED_COLUMNS.items():
        actual = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        if not required.issubset(actual):
            raise sqlite3.DatabaseError(f"Private Documents schema is invalid: {table}")



def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,255}", value
    ):
        raise ValueError("Invalid source ID")
    return value


@contextmanager
def connection(path, *, timeout=15):
    path = Path(path)
    if path.is_symlink():
        raise sqlite3.OperationalError("Private Documents database must not be a symlink")
    db = sqlite3.connect(path, timeout=timeout)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(path):
    with connection(path) as db:
        db.executescript(SCHEMA)
        # A pre-existing database was written by the engineering-only edition.
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "collection" not in {
                r["name"] for r in db.execute("PRAGMA table_info(documents)")
            }:
                db.execute(
                    "ALTER TABLE documents ADD COLUMN collection TEXT NOT NULL DEFAULT 'engineering'"
                )


def import_snapshot(path, manifest, digest):
    """Import one externally reconciled snapshot of new documents. A repeat is a no-op."""
    base = Path(manifest).resolve().parent
    data = Path(manifest).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Manifest checksum mismatch")
    batch = json.loads(data)
    if batch["schema"] != 1:
        raise ValueError("Unsupported document manifest")
    legacy_engineering = batch.get("legacy_engineering", False)
    if not isinstance(legacy_engineering, bool):
        raise ValueError("Invalid legacy engineering attestation")
    # Check even on replay: earlier importers accepted additional ACL fields
    # without storing their restrictions. An existing digest cannot certify them.
    for doc in batch["documents"]:
        for grant in doc["grants"]:
            if not isinstance(grant, dict) or grant.keys() != {"user_id", "permission"}:
                raise ValueError("Unsupported document grant fields; reconcile source permissions")
    totals = {"documents": 0, "revisions": 0, "attachments": 0, "grants": 0}
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM imports WHERE digest=?", (digest,)).fetchone():
            return {"already_imported": True}
        for doc in batch["documents"]:
            did, current = identifier(doc["id"]), identifier(doc["current"])
            bookmark = doc["bookmark"]
            if (
                not isinstance(bookmark, str)
                or len(bookmark) > 2048
                or not re.fullmatch(r"/docs/[A-Za-z0-9_~./-]+", bookmark)
                or any(part in (".", "..", "") for part in bookmark.split("/")[2:])
            ):
                raise ValueError("Unsupported legacy bookmark")
            if "collection" not in doc:
                if not legacy_engineering:
                    raise ValueError("Every new document requires an explicit collection")
                collection = "engineering"
            else:
                collection = doc["collection"]
                if legacy_engineering and collection != "engineering":
                    raise ValueError("Legacy engineering exports cannot contain other collections")
            if not isinstance(collection, str) or not re.fullmatch(
                r"[a-z][a-z0-9-]{0,63}", collection
            ):
                raise ValueError("Invalid internal collection")
            db.execute(
                "INSERT INTO documents (id,product,discipline,author,bookmark,current,collection) VALUES(?,?,?,?,?,?,?)",
                (
                    did,
                    doc["product"],
                    doc["discipline"],
                    doc["author"],
                    bookmark,
                    current,
                    collection,
                ),
            )
            totals["documents"] += 1
            for rev in doc["revisions"]:
                rid = identifier(rev["id"])
                if not isinstance(rev["approved"], bool) or (
                    rid == current and not rev["approved"]
                ):
                    raise ValueError(
                        "Current published revision must have approval evidence"
                    )
                if rev["source_url"]:
                    u = urlsplit(rev["source_url"])
                    if (
                        u.scheme != "https"
                        or not u.hostname
                        or u.username
                        or u.password
                    ):
                        raise ValueError("Invalid provenance URL")
                    if u.hostname.rstrip(".") in ("github.com", "www.github.com") and not re.search(
                        "/(?:blob|tree|commit)/[a-f0-9]{40}(?:/|$)", u.path
                    ):
                        raise ValueError("Git provenance must name an immutable commit")
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?)",
                    (
                        did,
                        rid,
                        rev["author"],
                        rev["created"],
                        rev["title"],
                        rev["body"],
                        rev["source_url"],
                        rev["approved"],
                    ),
                )
                totals["revisions"] += 1
                for attachment in rev["attachments"]:
                    sha = attachment["sha256"]
                    if not re.fullmatch("[a-f0-9]{64}", sha):
                        raise ValueError("Invalid attachment hash")
                    obj = base / "objects" / sha
                    if obj.resolve() != obj or not obj.is_file():
                        raise ValueError("Invalid attachment location")
                    content = obj.read_bytes()
                    if hashlib.sha256(content).hexdigest() != sha:
                        raise ValueError("Attachment checksum mismatch")
                    existing = db.execute(
                        "SELECT bytes FROM objects WHERE digest=?", (sha,)
                    ).fetchone()
                    if existing is not None:
                        if existing["bytes"] != content:
                            raise ValueError("Existing attachment object checksum mismatch")
                    else:
                        db.execute(
                            "INSERT INTO objects VALUES(?,?)", (sha, content)
                        )
                    db.execute(
                        "INSERT INTO attachments VALUES(?,?,?,?,?)",
                        (
                            identifier(attachment["id"]),
                            did,
                            rid,
                            attachment["name"],
                            sha,
                        ),
                    )
                    totals["attachments"] += 1
            for grant in doc["grants"]:
                # SQLite CHECK permits NULL unless explicitly NOT NULL.
                # Reject an absent permission before importing any ACL row.
                permission = grant["permission"]
                if permission not in ("read", "edit"):
                    raise ValueError("Invalid document permission")
                db.execute(
                    "INSERT INTO grants VALUES(?,?,?)",
                    (did, str(UUID(grant["user_id"])), permission),
                )
                totals["grants"] += 1
        if totals != batch["expected_counts"]:
            raise ValueError("Inventory totals differ from the source reconciliation")
        db.execute("INSERT INTO imports VALUES(?)", (digest,))
    return totals


JOIN = """ FROM documents d JOIN grants g ON g.document=d.id AND g.permission IN ('read','edit')
JOIN revisions r ON r.document=d.id AND r.id=d.current AND r.approved=1 """
FIELDS = "d.id,d.collection,d.product,d.discipline,d.bookmark,d.author,r.title,r.id AS revision,g.permission"


HAYSTACK = (
    "lower(d.collection || char(10) || r.title || char(10) || d.product"
    # Preserve searches for the original label as well as the current product name.
    " || CASE WHEN d.product='AI Platform' THEN char(10) || 'Onesa AI' ELSE '' END"
    " || char(10) || d.discipline || char(10) || r.body)"
)
# Enough words for any realistic query; a 256-character query stays bounded.
MAX_TERMS = 12


def terms(query):
    """Split a search into words. Every word must match, in any order."""
    return query.split()[:MAX_TERMS]


def search(db, uid, query, engineering_only=False):
    words = terms(query)
    # Each word must appear in the title, metadata or published text.
    # Documents whose title holds more of the words come first.
    matches = "".join(" AND instr(" + HAYSTACK + ",lower(?))>0" for _ in words)
    in_title = " + ".join(["(instr(lower(r.title),lower(?))>0)" for _ in words])
    rank = "(" + in_title + ") DESC," if words else ""
    return [
        dict(row)
        for row in db.execute(
            "SELECT "
            + FIELDS
            + ",r.created"
            + JOIN
            + "WHERE g.principal=? AND (?=0 OR d.collection='engineering')"
            + matches
            + " ORDER BY "
            + rank
            + "d.product,r.title,d.id",
            (uid, engineering_only, *words, *words),
        )
    ]


def latest_draft(db, uid, document_id):
    """This person's newest draft of one document, unless it was published.

    A returned draft stays theirs to continue, with the reviewer's note.
    """
    row = db.execute(
        """SELECT r.id,r.title,r.body,r.created,r.approved,v.decision,v.note,v.reviewer,v.decided
           FROM revisions r LEFT JOIN reviews v ON v.document=r.document AND v.revision=r.id
           WHERE r.document=? AND r.author=?
           ORDER BY julianday(r.created) DESC, r.rowid DESC LIMIT 1""",
        (document_id, uid),
    ).fetchone()
    if not row or row["approved"]:
        return None
    return dict(row)


def document(db, uid, key, bookmark=False, engineering_only=False):
    field = "d.bookmark" if bookmark else "d.id"
    row = db.execute(
        "SELECT "
        + FIELDS
        + ",r.body,r.created,r.source,r.author AS revision_author"
        + JOIN
        + "WHERE g.principal=? AND (?=0 OR d.collection='engineering') AND "
        + field
        + "=?",
        (uid, engineering_only, key),
    ).fetchone()
    if not row:
        return None
    result = dict(row)
    result["revisions"] = [
        dict(revision)
        for revision in db.execute(
            """SELECT id,author,created FROM revisions WHERE document=? AND approved=1
               ORDER BY (id=?) DESC, julianday(created) DESC, id DESC""",
            (result["id"], result["revision"]),
        )
    ]
    result["attachments"] = [
        dict(row)
        for row in db.execute(
            """SELECT a.id,a.name,a.digest,length(o.bytes) AS size FROM attachments a
               JOIN objects o ON o.digest=a.digest
               WHERE a.document=? AND a.revision=? ORDER BY a.id""",
            (result["id"], result["revision"]),
        )
    ]
    return result


def attachment(db, uid, key, engineering_only=False):
    # The file must still be part of the current published revision. An
    # address from an earlier revision keeps working while the file is unchanged.
    return db.execute(
        """SELECT a.name,o.bytes FROM attachments a JOIN objects o ON a.digest=o.digest
        JOIN documents d ON d.id=a.document
        JOIN revisions r ON r.document=d.id AND r.id=d.current AND r.approved=1
        JOIN attachments c ON c.document=d.id AND c.revision=d.current AND c.digest=a.digest AND c.name=a.name
        JOIN grants g ON g.document=a.document AND g.permission IN ('read','edit')
        WHERE g.principal=? AND (?=0 OR d.collection='engineering') AND a.id=? LIMIT 1""",
        (uid, engineering_only, key),
    ).fetchone()


def remember_person(db, uid, name, email, admin):
    """Record who signed in, so colleagues can share with them by email.

    A sign-in without a name or verified email keeps the ones already known.
    """
    db.execute(
        """INSERT INTO people VALUES(?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))
           ON CONFLICT(id) DO UPDATE SET
           name=coalesce(nullif(excluded.name,''),people.name),
           email=coalesce(nullif(excluded.email,''),people.email),
           admin=excluded.admin,seen=excluded.seen""",
        (uid, name, email, 1 if admin else 0),
    )


def names(db, ids):
    ids = sorted({i for i in ids if isinstance(i, str)})
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {
        row["id"]: row["name"] or row["email"]
        for row in db.execute(f"SELECT id,name,email FROM people WHERE id IN ({marks})", ids)
        if row["name"] or row["email"]
    }


def people_with_email(db, email):
    return [
        dict(row)
        for row in db.execute(
            "SELECT id,name,email FROM people WHERE email<>'' AND lower(email)=lower(?)", (email,)
        )
    ]


def administrators(db):
    return [
        dict(row)
        for row in db.execute(
            "SELECT id,name,email FROM people WHERE admin=1 AND email<>'' ORDER BY name,email"
        )
    ]


def access_list(db, document_id):
    return [
        dict(row)
        for row in db.execute(
            """SELECT g.principal,g.permission,p.name,p.email FROM grants g
               LEFT JOIN people p ON p.id=g.principal WHERE g.document=?
               ORDER BY g.permission='edit' DESC, coalesce(nullif(p.name,''),p.email,g.principal)""",
            (document_id,),
        )
    ]


def permission_of(db, document_id, principal):
    row = db.execute(
        "SELECT permission FROM grants WHERE document=? AND principal=?", (document_id, principal)
    ).fetchone()
    return row["permission"] if row else None


def set_grant(db, document_id, principal, permission):
    db.execute(
        """INSERT INTO grants VALUES(?,?,?) ON CONFLICT(document,principal)
           DO UPDATE SET permission=excluded.permission""",
        (document_id, str(UUID(principal)), permission),
    )


def remove_grant(db, document_id, principal):
    db.execute("DELETE FROM grants WHERE document=? AND principal=?", (document_id, principal))


# Each author's newest draft that nobody has reviewed yet. A later revision by
# the same author (draft or published) supersedes it.
QUEUE = """ FROM revisions r JOIN documents d ON d.id=r.document
JOIN grants g ON g.document=d.id AND g.principal=? AND g.permission IN ('read','edit')
JOIN revisions cur ON cur.document=d.id AND cur.id=d.current
WHERE r.approved=0 AND (?=0 OR d.collection='engineering')
AND NOT EXISTS (SELECT 1 FROM reviews v WHERE v.document=r.document AND v.revision=r.id)
AND NOT EXISTS (SELECT 1 FROM revisions n WHERE n.document=r.document AND n.author=r.author
  AND n.rowid<>r.rowid AND (julianday(n.created)>julianday(r.created)
  OR (n.created=r.created AND n.rowid>r.rowid))) """


def review_queue(db, uid, engineering_only=False, document_id=None):
    """Drafts waiting for review, on documents this reviewer can already open."""
    only = "AND r.document=? " if document_id else ""
    return [
        dict(row)
        for row in db.execute(
            "SELECT r.document,r.id,r.author,r.created,r.title,d.bookmark,d.collection,d.product,"
            "cur.title AS current_title,cur.created AS current_created"
            + QUEUE + only + "ORDER BY julianday(r.created),r.rowid",
            (uid, engineering_only, *((document_id,) if document_id else ())),
        )
    ]


def queued_draft(db, uid, document_id, revision, engineering_only=False):
    row = db.execute(
        "SELECT r.document,r.id,r.author,r.created,r.title,r.body,d.bookmark,d.current,"
        "cur.title AS current_title,cur.body AS current_body,cur.created AS current_created,cur.source"
        + QUEUE + "AND r.document=? AND r.id=?",
        (uid, engineering_only, document_id, revision),
    ).fetchone()
    return dict(row) if row else None


def publish(db, document_id, revision, reviewer, current):
    """Make a reviewed draft the published revision; files carry over."""
    db.execute(
        "UPDATE revisions SET approved=1 WHERE document=? AND id=? AND approved=0",
        (document_id, revision),
    )
    db.execute("UPDATE documents SET current=? WHERE id=? AND current=?", (revision, document_id, current))
    if db.execute("SELECT changes()").fetchone()[0] != 1:
        raise ValueError("Published revision changed")
    for row in db.execute(
        "SELECT name,digest FROM attachments WHERE document=? AND revision=? ORDER BY id",
        (document_id, current),
    ).fetchall():
        db.execute(
            "INSERT INTO attachments VALUES(?,?,?,?,?)",
            (str(uuid4()), document_id, revision, row["name"], row["digest"]),
        )
    record_review(db, document_id, revision, reviewer, "published", "")


def record_review(db, document_id, revision, reviewer, decision, note):
    db.execute(
        "INSERT INTO reviews VALUES(?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
        (document_id, revision, reviewer, decision, note),
    )
