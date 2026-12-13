"""Check the next built public Docusaurus edition offline before approval."""

import argparse
import json
import re
from html.parser import HTMLParser
from pathlib import Path

GUIDES = ("company-portal", "quickstart", "release-notes", "roadmap", "troubleshooting")
HELP_TITLE = "Get help with Onesa AI"
HELP_LINKS = {"/docs/public/quickstart", "/docs/public/models", "/docs/public/examples",
              "/docs/public/troubleshooting"}


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.meta = {"description": [], "og:description": []}
        self.links = set()
        self.headings = 0
        self.main = False
        self.h1 = False
        self.title = ""
        if path.is_file():
            self.feed(path.read_text(encoding="utf-8"))
            self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = attrs.get("name") or attrs.get("property")
            if key in self.meta:
                self.meta[key].append((attrs.get("content") or "").strip())
        if tag == "main":
            self.main = True
        if self.main:
            if tag == "a":
                self.links.add(attrs.get("href"))
            if tag == "h1":
                self.h1 = True
            if tag == "h2":
                self.headings += 1

    def handle_endtag(self, tag):
        if tag == "main":
            self.main = False
        if tag == "h1":
            self.h1 = False

    def handle_data(self, data):
        if self.h1:
            self.title += data


def check(root):
    # Inspect compiled metadata as data only. Never run the candidate JavaScript.
    chunks = [path.read_text(encoding="utf-8") for path in (root / "assets/js").glob("*.js")]
    problems = []
    seen = set()
    for slug in GUIDES:
        page = Page(root / "docs/public" / (slug + ".html"))
        descriptions = page.meta["description"]
        if len(descriptions) != 1 or not 120 <= len(descriptions[0]) <= 160:
            problems.append(f"{slug}: expected one 120–160 character description")
            continue
        description = descriptions[0]
        if description in seen:
            problems.append(f"{slug}: duplicate guide description")
        seen.add(description)
        if page.meta["og:description"] != descriptions:
            problems.append(f"{slug}: social description differs")
        pattern = r'"id":"public/' + re.escape(slug) + r'"[^{}]*?"description":("(?:[^"\\]|\\.)*")'
        matches = [value for chunk in chunks for value in re.findall(pattern, chunk)]
        if not matches or any(json.loads(value) != description for value in matches):
            problems.append(f"{slug}: compiled guide metadata differs or is missing")
    help_page = Page(root / "assistant.html")
    if (help_page.title.strip() != HELP_TITLE or help_page.headings < 4
            or not HELP_LINKS.issubset(help_page.links)):
        problems.append("assistant: missing public help, questions or guide links")
    if not any(HELP_TITLE in chunk and all(link in chunk for link in HELP_LINKS)
               for chunk in chunks):
        problems.append("assistant: compiled public help is missing")
    return problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("edition", type=Path)
    issues = check(parser.parse_args().edition)
    if issues:
        raise SystemExit("\n".join(issues))
    print("Five guide summaries and public assistant help verified in static and compiled assets.")
