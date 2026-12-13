import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_discovery as discovery


class CandidateDiscovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.guides = self.root / "docs/public"
        self.guides.mkdir(parents=True)
        self.assets = self.root / "assets/js"
        self.assets.mkdir(parents=True)
        for slug in discovery.GUIDES:
            summary = f"Read the {slug} guide. " + "Guide text " * 10
            summary = summary.strip()
            (self.guides / (slug + ".html")).write_text(
                f'<meta name="description" content="{summary}">'
                f'<meta property="og:description" content="{summary}">'
            )
            metadata = {"id": "public/" + slug, "title": slug, "description": summary}
            (self.assets / (slug + ".js")).write_text(json.dumps(metadata, separators=(",", ":")))
        links = "".join(f'<a href="{url}">Guide</a>' for url in discovery.HELP_LINKS)
        (self.root / "assistant.html").write_text(
            f"<main><h1>{discovery.HELP_TITLE}</h1>{'<h2>Question</h2>' * 4}{links}</main>"
        )
        (self.assets / "help.js").write_text(json.dumps([discovery.HELP_TITLE, *discovery.HELP_LINKS]))

    def test_guide_and_help_candidate(self):
        self.assertEqual(discovery.check(self.root), [])

    def test_stale_compiled_assets_cannot_be_masked_by_html(self):
        (self.assets / "quickstart.js").write_text('{"id":"public/quickstart","description":"Old"}')
        (self.assets / "help.js").write_text("Documentation assistant unavailable")
        self.assertEqual(len(discovery.check(self.root)), 2)

    def test_stale_sidebar_copy(self):
        (self.assets / "sidebar.js").write_text('{"id":"public/roadmap","description":"Old"}')
        self.assertEqual(len(discovery.check(self.root)), 1)

    def test_missing_social_tags_and_empty_help(self):
        guide = self.guides / "roadmap.html"
        guide.write_text(guide.read_text().replace("og:description", "og:title"))
        (self.root / "assistant.html").write_text("<main>Unavailable</main>")
        self.assertEqual(len(discovery.check(self.root)), 2)

    def test_missing_candidate(self):
        self.assertEqual(len(discovery.check(self.root / "absent")), 7)
