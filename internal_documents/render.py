"""Turn a document's stored text into readable, safe HTML.

Documents keep their original text. Rendering happens on every view, so the
stored revision, its digest and its history never change. Raw HTML in a
document is shown as text, never interpreted, and the page's Content Security
Policy still blocks scripts, styles from elsewhere and remote images.
"""

import html
import json
import re
from urllib.parse import urljoin, urlsplit

from markdown_it import MarkdownIt

# By the file extension of the revision's provenance, e.g. a GitHub blob URL.
FORMATS = {
    "md": "markdown", "markdown": "markdown",
    "mmd": "mermaid", "mermaid": "mermaid",
    "json": "json",
    "yaml": "code", "yml": "code", "svg": "code", "xml": "code",
    "txt": "text",
}
LABELS = {"mermaid": "Diagram source (Mermaid)", "json": "JSON data", "code": "Source text"}
MERMAID = re.compile(
    r"\s*(?:%%[^\n]*\n\s*)*(?:graph|flowchart|sequenceDiagram|classDiagram|stateDiagram(?:-v2)?|"
    r"erDiagram|gantt|pie|journey|mindmap|timeline|gitGraph|quadrantChart|requirementDiagram|"
    r"C4Context|sankey-beta|xychart-beta|block-beta|architecture-beta)\b"
)
CHECKBOX = re.compile(r"\[([ xX])\] ")
# IDs the page itself uses; headings inside a document never take them.
RESERVED = {
    "main", "title", "files", "about", "edit", "history", "toc", "body-hint", "sharing", "share-hint", "changes",
}


def kind(source, body):
    """markdown, mermaid, json, code or text."""
    name = urlsplit(source or "").path.rsplit("/", 1)[-1]
    if "." in name:
        found = FORMATS.get(name.rsplit(".", 1)[-1].lower())
        if found:
            return found
    if body.lstrip()[:1] in ("{", "["):
        try:
            json.loads(body)
            return "json"
        except ValueError:
            pass
    if MERMAID.match(body):
        return "mermaid"
    return "markdown"


def _address(value, source):
    """Where a link in a document leads, or None when that isn't known.

    Imported documents link to their neighbours by relative path. Those paths
    belong to the file's original location, not to its address here.
    """
    try:
        parts = urlsplit(value)
        if parts.scheme or parts.netloc or value.startswith("#"):
            return value
        # Links written here use this site's own addresses.
        if value == "/" or value.startswith("/docs/"):
            return value
        base = urlsplit(source or "")
        if base.scheme != "https" or not base.netloc or not value:
            return None
        return urljoin(source, value)
    except ValueError:
        return None


def _resolve_links(tokens, source):
    """Point relative links at the original files; without one, keep only the text."""
    for token in tokens:
        kept, dropped = [], []
        for child in token.children or []:
            if child.type == "link_open":
                address = _address(child.attrGet("href") or "", source)
                dropped.append(address is None)
                if address is None:
                    continue
                child.attrSet("href", address)
            elif child.type == "link_close" and dropped.pop():
                continue
            elif child.type == "image":
                child.attrSet("src", _address(child.attrGet("src") or "", source) or "")
            kept.append(child)
        if token.children:
            token.children = kept


def _image(self, tokens, idx, options, env):
    # Remote images are blocked by the CSP and relative ones aren't served, so
    # show a link with the image's description instead of a broken picture.
    token = tokens[idx]
    alt = self.renderInlineAsText(token.children or [], options, env).strip() or "image"
    if not token.attrGet("src"):
        return "Image: " + html.escape(alt)
    return '<a href="' + html.escape(token.attrGet("src"), quote=True) + '">Image: ' + html.escape(alt) + "</a>"


def _table_open(self, tokens, idx, options, env):
    # Wide tables scroll inside their own keyboard-reachable region.
    env["tables"] = env.get("tables", 0) + 1
    return (
        '<div class="table" role="region" tabindex="0" aria-label="Table ' + str(env["tables"]) + '">'
        + self.renderToken(tokens, idx, options, env)
    )


def _table_close(self, tokens, idx, options, env):
    return self.renderToken(tokens, idx, options, env) + "</div>"


MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable(
    ["table", "strikethrough"]
)
MARKDOWN.add_render_rule("image", _image)
MARKDOWN.add_render_rule("table_open", _table_open)
MARKDOWN.add_render_rule("table_close", _table_close)


def _plain(inline):
    return "".join(
        child.content for child in (inline.children or []) if child.type in ("text", "code_inline")
    ).strip()


def _slug(text, used):
    base = re.sub(r"[^\w\- ]", "", text.casefold()).strip().replace(" ", "-") or "section"
    slug, number = base, 1
    while slug in used:
        number += 1
        slug = base + "-" + str(number)
    used.add(slug)
    return slug


def markdown(body, title, source=""):
    """Return the HTML and the outline [(id, text)] of the top-level sections."""
    env = {}
    tokens = MARKDOWN.parse(body, env)
    _resolve_links(tokens, source)
    # The page already shows the title as its only h1.
    if (
        len(tokens) >= 3
        and tokens[0].type == "heading_open"
        and tokens[0].tag == "h1"
        and _plain(tokens[1]).casefold() == title.strip().casefold()
    ):
        tokens = tokens[3:]
    # Checklists ("- [ ] step") read as boxes rather than brackets.
    lists = []
    for index, token in enumerate(tokens):
        if token.type in ("bullet_list_open", "ordered_list_open"):
            lists.append(token)
        elif token.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        if (
            token.type == "inline" and index >= 2
            and tokens[index - 1].type == "paragraph_open" and tokens[index - 2].type == "list_item_open"
            and token.children and token.children[0].type == "text"
        ):
            first = token.children[0]
            box = CHECKBOX.match(first.content)
            if box:
                first.content = ("☑ " if box.group(1) in "xX" else "☐ ") + first.content[box.end():]
                # The box takes the place of the bullet.
                if lists[-1].type == "bullet_list_open":
                    lists[-1].attrSet("class", "checklist")
    levels = [int(token.tag[1]) for token in tokens if token.type == "heading_open"]
    shift = 2 - min(levels) if levels else 0
    used, outline = set(RESERVED), []
    for index, token in enumerate(tokens):
        if token.type in ("heading_open", "heading_close"):
            token.tag = "h" + str(min(6, max(2, int(token.tag[1]) + shift)))
            if token.type == "heading_open":
                text = _plain(tokens[index + 1])
                slug = _slug(text, used)
                token.attrSet("id", slug)
                if token.tag == "h2":
                    outline.append((slug, text))
    return MARKDOWN.renderer.render(tokens, MARKDOWN.options, env), outline


def document(source, body, title):
    """The reading view of a document: (html, outline, kind)."""
    found = kind(source, body)
    if found == "markdown":
        rendered, outline = markdown(body, title, source)
        return '<div class="prose">' + rendered + "</div>", outline, found
    if found == "text":
        return '<div class="prose"><pre class="text">' + html.escape(body) + "</pre></div>", [], found
    text = body
    if found == "json":
        try:
            text = json.dumps(json.loads(body), indent=2, ensure_ascii=False)
        except ValueError:
            pass
    return (
        '<figure class="source"><figcaption>' + LABELS[found] + "</figcaption>"
        "<pre><code>" + html.escape(text) + "</code></pre></figure>",
        [],
        found,
    )
