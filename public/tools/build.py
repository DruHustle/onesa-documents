"""Build a public-only static document root from the approved release and public sources."""

import hashlib
import html
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]


def display_name_bytes(name, data, originals, renamed):
    """Rebrand only the listed text assets of this pinned public release."""
    if name not in renamed:
        return data
    if PurePosixPath(name).suffix not in (".html", ".js", ".json", ".mmd", ".svg"):
        raise ValueError("Invalid public display name target")
    if name == "generated/manuals.json":
        # The existing PDF download name and its original bytes stay unchanged.
        data = data.replace(
            br'"name": "Onesa \u2014 AI Platform Technical Design"',
            b'"name": "Onesa AI Technical Design"',
        ).replace(b'"description": "AI Platform ', b'"description": "Onesa AI ')
    else:
        data = re.sub(rb"(?:[Tt]he )?(?:Onesa )?AI [Pp]latform", b"Onesa AI", data)
    if name == "generated/diagrams.json":
        for path, digest in renamed.items():
            if path.endswith(".mmd"):
                data = data.replace(originals[path].encode(), digest.encode())
    if hashlib.sha256(data).hexdigest() != renamed[name]:
        raise ValueError("Public display name checksum mismatch")
    return data


def build(output):
    release = json.loads((ROOT / "release.json").read_text())
    baseline = io.BytesIO()
    for checksum in release["chunks"]:
        if not re.fullmatch("[a-f0-9]{64}", checksum):
            raise ValueError("Invalid public edition part")
        content = (ROOT / "editions" / (checksum + ".part")).read_bytes()
        if hashlib.sha256(content).hexdigest() != checksum:
            raise ValueError("Public edition part checksum mismatch")
        baseline.write(content)
    baseline.seek(0)
    if hashlib.sha256(baseline.getbuffer()).hexdigest() != release["archive_sha256"]:
        raise ValueError("Public edition checksum mismatch")
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("Build destination already exists; choose a fresh directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory) / "built"
        stage.mkdir()
        with zipfile.ZipFile(baseline) as z:
            entries = z.namelist()
            expected = release["files"]
            renamed = release.get("display_name_files", {})
            if not isinstance(renamed, dict) or not renamed.keys() <= expected.keys():
                raise ValueError("Unlisted public display name target")
            if len(entries) != len(set(entries)) or set(entries) != set(expected):
                raise ValueError("Public file list changed")
            for name in entries:
                path = PurePosixPath(name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in name
                    or name.startswith(".")
                    or name.endswith("/")
                    or any(part in ("", ".") for part in name.split("/"))
                    or path.as_posix() != name
                ):
                    raise ValueError("Invalid public file path")
                data = z.read(name)
                if hashlib.sha256(data).hexdigest() != expected[name]:
                    raise ValueError("Public file checksum mismatch")
                dest = stage / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(display_name_bytes(name, data, expected, renamed))
        # Explicit reviewed publications only. Never scan internal source, ACLs,
        # private objects or the repository root to discover public material.
        catalog = json.loads((ROOT / "publications.json").read_text())
        if not isinstance(catalog, list):
            raise ValueError("Public publication catalog must be a list")
        links = []
        seen_slugs = set()
        for entry in catalog:
            if not isinstance(entry, dict):
                raise ValueError("Invalid public publication entry")
            if entry.get("slug") in seen_slugs:
                raise ValueError("Duplicate public publication slug")
            seen_slugs.add(entry.get("slug"))
            slug = entry["slug"]
            kind = entry["format"]
            if not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", slug) or kind not in (
                "txt",
                "pdf",
            ):
                raise ValueError("Invalid public publication")
            source_root = ROOT / "source"
            if source_root.is_symlink() or not source_root.is_dir():
                raise ValueError("Public source root must be a local directory")
            source = source_root / (slug + "." + kind)
            if (
                source.is_symlink()
                or not source.is_file()
                or source.resolve().parent != source_root.resolve()
            ):
                raise ValueError("Public sources must be local regular files")
            content = source.read_bytes()
            if hashlib.sha256(content).hexdigest() != entry["sha256"]:
                raise ValueError("Publication differs from approval")
            if kind == "pdf" and not content.startswith(b"%PDF-"):
                raise ValueError("Invalid public PDF")
            target = (
                stage / "publications" / (slug + (".pdf" if kind == "pdf" else ".html"))
            )
            target.parent.mkdir(exist_ok=True)
            if target.exists():
                raise ValueError("Duplicate publication")
            title = html.escape(entry["title"])
            if kind == "pdf":
                target.write_bytes(content)
            else:
                target.write_text(
                    '<!doctype html><html lang="en"><meta charset="utf-8"><title>'
                    + title
                    + "</title><main><h1>"
                    + title
                    + '</h1><pre style="white-space:pre-wrap">'
                    + html.escape(content.decode("utf-8"))
                    + "</pre></main></html>"
                )
            links.append((slug, title, target.suffix))
        if links:
            index = stage / "publications" / "index.html"
            if index.exists():
                raise ValueError("Approved publication index collides with baseline")
            index.write_text(
                '<!doctype html><html lang="en"><title>Public documents</title><h1>Public documents</h1><ul>'
                + "".join(
                    '<li><a href="/publications/'
                    + slug
                    + suffix
                    + '">'
                    + title
                    + "</a></li>"
                    for slug, title, suffix in links
                )
                + "</ul></html>"
            )
        # Validate archive and publication paths before processing the reviewed guide update.
        import public_guides
        import refinements
        refinements.publish(stage, ROOT, public_guides.publish(stage, ROOT))
        os.replace(stage, output)


if __name__ == "__main__":
    build(sys.argv[1])
