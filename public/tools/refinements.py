"""Improve the presentation of the approved edition without a new upstream build.

This runs last, on the files that already passed their checksums. It adds legal
links, dark code colours, page descriptions, a helpful "not found" page and a few
styles. Every change is made in the static HTML and in the matching script, so a
page looks the same before and after it becomes interactive. Changed scripts and
styles get a new file name, so browsers may keep every asset for a year.
"""
import hashlib
import html
import json
import re

INPUTS = ("refinements.json", "refinements.css")
COPYRIGHT = "Onesa UG · Engineering Intelligent Possibilities · Documentation v0.3.0"
COPYRIGHT_JS = 'copyright:"' + COPYRIGHT.replace("·", "\\xb7") + '"'
NOT_FOUND = "We could not find what you were looking for."
NOT_FOUND_HELP = ("Please contact the owner of the site that linked you to the original URL "
                  "and let them know their link is broken.")
NAMED = re.compile(r"(.+)\.([0-9a-f]{8})\.(js|css)")


def swap(text, old, new, count, what):
    if text.count(old) != count:
        raise ValueError("Unexpected public page: " + what)
    return text.replace(old, new)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def one(root, pattern):
    path, = root.glob(pattern)
    return path


def described(text, description, what):
    """Set the two description tags of a page, adding them when there are none."""
    value = html.escape(description)
    text, found = re.subn(r'((?:name="description"|property="og:description") content=")[^"]*"',
                          lambda m: m[1] + value + '"', text)
    if found == 0:
        text = swap(text, "</title>", '</title><meta data-rh="true" name="description" content="' + value + '">'
                    '<meta data-rh="true" property="og:description" content="' + value + '">', 1, what)
    elif found != 2:
        raise ValueError("Unexpected public page: " + what)
    return text


def apply(root, data, css):
    before = {path: digest(path) for path in root.rglob("*") if path.is_file()}
    scripts = root / "assets/js"
    pages = sorted(root.rglob("*.html"))

    def edit(path, *changes):
        text = path.read_bytes().decode("utf-8")
        for old, new, count in changes:
            text = swap(text, old, new, count, path.name)
        path.write_bytes(text.encode("utf-8"))

    # Legal links. The footer's text is one HTML string in the site settings.
    footer = COPYRIGHT + "".join(
        ' · <a href="' + html.escape(link["href"]) + '">' + html.escape(link["label"]) + "</a>" for link in data["footer"]
    )
    for path in pages:
        if path.parent.name == "publications":
            continue
        edit(path, (">" + COPYRIGHT + "<", ">" + footer + "<", 1))
    main = one(scripts, "main.*.js")
    settings = "]},additionalLanguages:["
    edit(main, (COPYRIGHT_JS, "copyright:" + json.dumps(footer), 1),
         (settings, "]},darkTheme:" + json.dumps(data["dark_code"], separators=(",", ":")) + ",additionalLanguages:[", 1))

    # Page not found.
    links = data["not_found"]["links"]
    markup = '<p class="not-found-links">' + "".join(
        '<a href="' + html.escape(link["href"]) + '">' + html.escape(link["label"]) + "</a>" for link in links
    ) + "</p>"
    edit(root / "404.html", (NOT_FOUND, html.escape(data["not_found"]["message"], quote=False), 1),
         ("<p>" + NOT_FOUND_HELP + "</p>", markup, 1))
    element = re.compile(r'\((0,\w\.jsx)\)\("p",\{children:\(0,\w\.jsx\)\(\w\.\w,\{id:"theme\.NotFound\.p2",'
                         r'description:"[^"]*",children:"' + re.escape(NOT_FOUND_HELP) + r'"\}\)\}\)')
    chunks = [path for path in sorted(scripts.glob("*.js")) if NOT_FOUND in path.read_text(encoding="utf-8")]
    if len(chunks) != 2:
        raise ValueError("Expected the page-not-found text for guides and for other pages")
    for chunk in chunks:
        edit(chunk, (json.dumps(NOT_FOUND), json.dumps(data["not_found"]["message"]), 1))
        text, found = element.subn(
            lambda m: "(" + m[1] + 's)("p",{className:"not-found-links",children:[' + ",".join(
                "(" + m[1] + ')("a",{href:' + json.dumps(link["href"]) + ",children:" + json.dumps(link["label"]) + "})"
                for link in links
            ) + "]})", chunk.read_bytes().decode("utf-8"))
        if found != 1:
            raise ValueError("Unexpected public page: " + chunk.name)
        chunk.write_bytes(text.encode("utf-8"))

    # Descriptions for search results and shared links.
    for slug, page in data["pages"].items():
        path = root / (slug + ".html")
        path.write_bytes(described(path.read_bytes().decode("utf-8"), page["description"], slug).encode("utf-8"))
        title = '{title:' + json.dumps(page["title"]) + ",children:"
        owner, = [script for script in scripts.glob("*.js") if title in script.read_text(encoding="utf-8")]
        edit(owner, (title, "{title:" + json.dumps(page["title"]) + ",description:" + json.dumps(page["description"]) + ",children:", 1))
    counts = dict.fromkeys(data["guides"], 0)

    def guide(match):
        if match[2] not in counts:
            return match[0]
        counts[match[2]] += 1
        return match[1] + json.dumps(data["guides"][match[2]])

    for script in scripts.glob("*.js"):
        text = script.read_bytes().decode("utf-8")
        changed = re.sub(r'("id":"public/([a-z-]+)"[^{}]*?"description":)"(?:[^"\\]|\\.)*"', guide, text)
        if changed != text:
            script.write_bytes(changed.encode("utf-8"))
    if set(counts.values()) != {2}:
        raise ValueError("Expected a route and a sidebar record for each guide")
    for slug, description in data["guides"].items():
        path = root / "docs/public" / (slug + ".html")
        path.write_bytes(described(path.read_bytes().decode("utf-8"), description, slug).encode("utf-8"))

    # Styles. The API reference already has dark colours under another switch.
    sheet = one(root / "assets/css", "styles.*.css")
    text = sheet.read_bytes().decode("utf-8")
    dark = "html.dark-mode .swagger-ui"
    if dark not in text:
        raise ValueError("Unexpected public stylesheet")
    sheet.write_bytes((text.replace(dark, "html:is(.dark-mode,[data-theme=dark]) .swagger-ui") + css).encode("utf-8"))
    return before


def finish(root, before, earlier):
    """Give every changed script and style a name made from its new content.

    `earlier` lists the files an earlier build step changed under their old names.
    """
    changed = {path for path, value in before.items() if digest(path) != value}
    changed |= {root / name for name in earlier}
    runtime = one(root / "assets/js", "runtime~main.*.js")
    renamed = {}

    def move(path):
        stem, _, suffix = NAMED.fullmatch(path.name).groups()
        target = path.with_name(stem + "." + digest(path)[:8] + "." + suffix)
        if target.exists():
            raise ValueError("Public asset name collision")
        path.rename(target)
        renamed[path.relative_to(root).as_posix()] = target.relative_to(root).as_posix()
        return target

    # The runtime finds each script by its hash, so it changes with them.
    text = runtime.read_text(encoding="utf-8")
    for path in sorted(changed):
        if path.suffix != ".js" or path.name.startswith(("main.", "runtime~main.")):
            continue
        old = NAMED.fullmatch(path.name)[2]
        text = swap(text, '"' + old + '"', '"' + NAMED.fullmatch(move(path).name)[2] + '"', 1, "script map")
    runtime.write_bytes(text.encode("utf-8"))
    for path in (runtime, one(root / "assets/js", "main.*.js"), one(root / "assets/css", "styles.*.css")):
        move(path)
    for page in sorted(root.rglob("*.html")):
        text = page.read_bytes().decode("utf-8")
        for old, new in renamed.items():
            text = text.replace('"/' + old + '"', '"/' + new + '"')
        page.write_bytes(text.encode("utf-8"))
    return renamed


def pages_rules(stage, public):
    """Write vercel.json's redirects and headers as Cloudflare Pages rules, so both hosts behave the same."""
    config = json.loads((public / "vercel.json").read_text(encoding="utf-8"))
    redirects = [
        rule["source"] + " " + rule["destination"] + " " + ("308" if rule["permanent"] else "307")
        for rule in config["redirects"]
    ]
    headers = []
    for rule in config["headers"]:
        path = rule["source"].replace("(.*)", "*")
        if not re.fullmatch(r"/[a-z/]*\*", path):
            raise ValueError("Unsupported header path for Cloudflare Pages")
        headers += [path] + ["  " + item["key"] + ": " + item["value"] for item in rule["headers"]]
    for name, lines in (("_redirects", redirects), ("_headers", headers)):
        with (stage / name).open("x", encoding="utf-8") as target:
            target.write("\n".join(lines) + "\n")


def build(stage, public, earlier=()):
    data = json.loads((public / "refinements.json").read_text(encoding="utf-8"))
    before = apply(stage, data, (public / "refinements.css").read_text(encoding="utf-8"))
    renamed = finish(stage, before, earlier)
    pages_rules(stage, public)
    originals = {path.relative_to(stage).as_posix(): value for path, value in before.items()}
    now = {path.relative_to(stage).as_posix(): digest(path) for path in stage.rglob("*") if path.is_file()}
    return {"renamed": renamed, "files": {name: value for name, value in sorted(now.items()) if originals.get(name) != value}}


def publish(stage, public, earlier=()):
    pins = json.loads((public / "refinements_hashes.json").read_text())
    for name in INPUTS:
        if hashlib.sha256((public / name).read_bytes()).hexdigest() != pins["inputs"].get(name):
            raise ValueError("Unreviewed public refinement")
    if build(stage, public, earlier) != {key: pins[key] for key in ("renamed", "files")}:
        raise ValueError("Refined public edition differs from the reviewed one")
