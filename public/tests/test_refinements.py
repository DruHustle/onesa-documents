"""Presentation changes to the approved public edition, checked on the built files."""
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build as edition
import refinements


class RefinedEdition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.site = Path(cls.temp.name) / "site"
        edition.build(cls.site)
        cls.pages = {path.relative_to(cls.site).as_posix(): path.read_text() for path in cls.site.rglob("*.html")}
        cls.scripts = {path.name: path.read_text() for path in (cls.site / "assets/js").glob("*.js")}
        cls.main, = [text for name, text in cls.scripts.items() if name.startswith("main.")]

    def test_every_page_links_to_the_legal_notice_and_privacy(self):
        self.assertEqual(len(self.pages), 32)
        for name, page in self.pages.items():
            footer = page[page.index("<footer"):]
            self.assertIn('<a href="https://onesa.eu/en/impressum">Legal notice</a>', footer, name)
            self.assertIn('<a href="https://onesa.eu/en/privacy">Privacy</a>', footer, name)
        # The interactive page draws the same footer.
        shown = re.search(r'footer:\{style:"dark",copyright:("(?:[^"\\]|\\.)*")', self.main)
        self.assertIn(json.loads(shown[1]), self.pages["index.html"])

    def test_every_page_has_a_useful_description(self):
        seen = set()
        for name, page in self.pages.items():
            found = re.findall(r'name="description" content="([^"]*)"', page)
            social = re.findall(r'property="og:description" content="([^"]*)"', page)
            if name == "404.html":
                self.assertEqual(found, [])
                continue
            self.assertEqual(len(found), 1, name)
            self.assertEqual(found, social, name)
            self.assertGreaterEqual(len(found[0]), 60, name)
            self.assertNotIn("|", found[0], name)
            self.assertNotIn(found[0], seen, name)
            seen.add(found[0])

    def test_cloudflare_pages_gets_the_same_rules_as_vercel(self):
        headers, redirects = [(self.site / name).read_text() for name in ("_headers", "_redirects")]
        config = json.loads((edition.ROOT / "vercel.json").read_text())
        for rule in config["headers"]:
            block = headers[headers.index(rule["source"].replace("(.*)", "*") + "\n"):]
            for item in rule["headers"]:
                self.assertIn("  " + item["key"] + ": " + item["value"] + "\n", block)
        self.assertIn("X-Frame-Options: DENY", headers)
        self.assertEqual(redirects.split(), [
            "/docs", "/docs/public/introduction", "307", "/docs/public", "/docs/public/introduction", "307"])
        self.assertTrue((self.site / "docs/public/introduction.html").is_file())

    def test_page_not_found_leads_back_with_and_without_scripts(self):
        page = self.pages["404.html"]
        self.assertNotIn("contact the owner of the site", page)
        for link in ("/", "/docs/public/introduction", "/assistant"):
            self.assertIn('<a href="' + link + '">', page[page.index("not-found-links"):])
        owners = [text for text in self.scripts.values() if "theme.NotFound.p1" in text]
        self.assertEqual(len(owners), 2)
        for text in owners:
            self.assertIn('className:"not-found-links"', text)
            self.assertNotIn("contact the owner of the site", text)

    def test_dark_code_colours_are_readable(self):
        def light(colour):
            parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            parts = [p / 12.92 if p <= .04045 else ((p + .055) / 1.055) ** 2.4 for p in parts]
            return .2126 * parts[0] + .7152 * parts[1] + .0722 * parts[2]

        theme = json.loads((edition.ROOT / "refinements.json").read_text())["dark_code"]
        self.assertIn("darkTheme:" + json.dumps(theme, separators=(",", ":")), self.main)
        back = light(theme["plain"]["backgroundColor"])
        for style in [theme["plain"]] + [entry["style"] for entry in theme["styles"]]:
            if "color" in style:
                self.assertGreaterEqual((light(style["color"]) + .05) / (back + .05), 4.5, style)

    def test_changed_assets_have_new_names_and_nothing_points_at_the_old_ones(self):
        renamed = json.loads((edition.ROOT / "refinements_hashes.json").read_text())["renamed"]
        for old, new in renamed.items():
            self.assertFalse((self.site / old).exists(), old)
            self.assertTrue((self.site / new).is_file(), new)
        for name, page in self.pages.items():
            for asset in re.findall(r'(?:src|href)="/(assets/(?:js|css)/[^"]+)"', page):
                self.assertTrue((self.site / asset).is_file(), name + " " + asset)

    def test_word_count_exercise_matches_the_tool(self):
        for text in (self.pages["tutorials.html"], *self.scripts.values()):
            self.assertNotIn("a count of three", text)
            self.assertNotIn("sign in through the Company Portal", text)
        self.assertEqual(len("Count the words in hello local model".split()), 7)
        self.assertIn("the tool result shows 7 words", self.pages["tutorials.html"])

    def test_unreviewed_refinements_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            public = Path(directory)
            for name in (*refinements.INPUTS, "refinements_hashes.json"):
                shutil.copy(edition.ROOT / name, public / name)
            (public / "refinements.css").write_text("body{display:none}")
            with self.assertRaisesRegex(ValueError, "Unreviewed public refinement"):
                refinements.publish(public / "stage", public)

    def test_hosting_adds_headers_and_two_exact_redirects_without_a_catch_all(self):
        config = json.loads((edition.ROOT / "vercel.json").read_text())
        self.assertNotIn("rewrites", config)
        self.assertEqual(
            {entry["source"]: entry["destination"] for entry in config["redirects"]},
            {"/docs": "/docs/public/introduction", "/docs/public": "/docs/public/introduction"},
        )
        self.assertIn("docs/public/introduction.html", self.pages)
        headers = {entry["source"]: {h["key"]: h["value"] for h in entry["headers"]} for entry in config["headers"]}
        self.assertEqual(headers["/(.*)"]["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["/(.*)"]["X-Frame-Options"], "DENY")
        self.assertEqual(headers["/(.*)"]["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertIn("camera=()", headers["/(.*)"]["Permissions-Policy"])
        self.assertIn("immutable", headers["/assets/(.*)"]["Cache-Control"])
        # A year in the cache is only safe while every name follows its content.
        for path in (self.site / "assets").rglob("*"):
            if path.is_file() and not path.name.endswith(".LICENSE.txt"):
                self.assertRegex(path.name, r"[.-][0-9a-f]{8,32}\.(js|css|png)$")


if __name__ == "__main__":
    unittest.main()
