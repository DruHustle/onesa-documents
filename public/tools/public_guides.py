"""Apply the seven approved public routes to the checksum-verified edition."""
import hashlib
import html
import json
import re

CHUNKS = {
    "assistant": "assets/js/e234a955.89938b97.js",
    "tutorials": "assets/js/51b6dafe.51ab407e.js",
}


def apply(root, data):
    changed = {}

    def write(path, text):
        raw = text.encode("utf-8")
        path.write_bytes(raw)
        changed[path.relative_to(root).as_posix()] = hashlib.sha256(raw).hexdigest()

    for slug, summary in data["summaries"].items():
        if not re.fullmatch("[a-z-]+", slug) or not 120 <= len(summary) <= 160:
            raise ValueError("Unexpected guide summary")
        path = root / "docs/public" / (slug + ".html")
        source = path.read_text()
        text, n = re.subn(r'((?:name="description"|property="og:description") content=")[^"]*"',
                          lambda m: m[1] + html.escape(summary) + '"', source)
        if n != 2:
            raise ValueError("Expected two description tags for " + slug)
        write(path, text)

    counts = dict.fromkeys(data["summaries"], 0)

    def update(match):
        prefix, slug = match[1], match[2]
        if slug not in counts:
            return match[0]
        counts[slug] += 1
        return prefix + json.dumps(data["summaries"][slug])

    for path in (root / "assets/js").glob("*.js"):
        source = path.read_text()
        text = re.sub(r'("id":"public/([a-z-]+)"[^{}]*?"description":)"(?:[^"\\]|\\.)*"', update, source)
        if text != source:
            write(path, text)
    if len(counts) != 5 or set(counts.values()) != {2}:
        raise ValueError("Expected a route and a sidebar record for each guide")

    for route, chunk in CHUNKS.items():
        page = data["pages"][route]
        path = root / (route + ".html")
        source = path.read_text()
        title = html.escape(page["title"]) + " | Onesa Developer Docs"
        old_title = re.search(r'<title data-rh="true">([^<]+)</title>', source)[1]
        if source.count(old_title) != 2 or source.count('<main ') != 1:
            raise ValueError("Unexpected public page template")
        desc = html.escape(page["description"])
        meta = (f'<meta data-rh="true" name="description" content="{desc}">'
                f'<meta data-rh="true" property="og:description" content="{desc}">')
        text = source.replace(old_title, title).replace("</title>", "</title>" + meta, 1)
        text = re.sub(r'<main .*?</main>', lambda _: page["markup"], text, count=1, flags=re.S)
        write(path, text)
        script = root / chunk
        if not script.is_file():
            raise ValueError("Unknown public chunk")
        write(script, page["script"])
    return changed


def publish(stage, public):
    expected = json.loads((public / "discovery_hashes.json").read_text())
    raw = (public / "discovery.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected["input"]:
        raise ValueError("Unreviewed public guide input")
    if apply(stage, json.loads(raw)) != expected["files"]:
        raise ValueError("Public guide output differs from reviewed edition")
    return expected["files"]
