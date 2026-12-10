import unittest

from internal_documents import render

GITHUB = "https://github.com/onesa/repo/blob/" + "a" * 40 + "/docs/"


class RenderTest(unittest.TestCase):
    def test_document_html_is_shown_as_text_and_unsafe_links_stay_inert(self):
        html, _, _ = render.document(
            GITHUB + "X.md",
            "<script>alert(1)</script>\n\n[run](javascript:alert(1)) <img src=x onerror=alert(1)>\n\n"
            "[ok](https://example.test/page) ![chart](https://images.example.test/c.png)",
            "X",
        )
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertNotIn('href="javascript:', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('<a href="https://example.test/page">ok</a>', html)
        # Remote images would be blocked by the CSP: link to them instead.
        self.assertIn('<a href="https://images.example.test/c.png">Image: chart</a>', html)

    def test_headings_fit_under_the_page_title_with_stable_ids(self):
        html, outline, kind = render.document(
            GITHUB + "OVERVIEW.md",
            "# Pump drawing\n\nIntro.\n\n## Install\n\n### Wiring\n\n## Files\n\n## Install\n",
            "Pump drawing",
        )
        self.assertEqual(kind, "markdown")
        # The title is already the page's only h1.
        self.assertNotIn("<h1", html)
        self.assertNotIn("Pump drawing", html)
        self.assertIn('<h2 id="install">Install</h2>', html)
        self.assertIn('<h3 id="wiring">Wiring</h3>', html)
        # IDs the page itself uses and repeated headings get distinct IDs.
        self.assertIn('<h2 id="files-2">Files</h2>', html)
        self.assertEqual(outline, [("install", "Install"), ("files-2", "Files"), ("install-2", "Install")])

    def test_documents_starting_below_h2_are_lifted_and_never_skip_levels(self):
        html, _, _ = render.document("", "### Only section\n\n#### Detail\n", "Notes")
        self.assertIn('<h2 id="only-section">', html)
        self.assertIn('<h3 id="detail">', html)

    def test_tables_scroll_in_their_own_keyboard_region(self):
        html, _, _ = render.document("", "| A | B |\n|---|---|\n| 1 | 2 |\n\n| C |\n|---|\n| 3 |\n", "T")
        self.assertIn('<div class="table" role="region" tabindex="0" aria-label="Table 1"><table>', html)
        self.assertIn('aria-label="Table 2"', html)
        self.assertIn("<td>1</td>", html)

    def test_checklists_read_as_boxes(self):
        html, _, _ = render.document("", "- [ ] Encrypt the disk\n- [x] Join the VPN\n- Keep [ ] mid-line", "T")
        self.assertIn("<li>☐ Encrypt the disk</li>", html)
        self.assertIn("<li>☑ Join the VPN</li>", html)
        self.assertIn("<li>Keep [ ] mid-line</li>", html)

    def test_format_comes_from_the_source_file_then_the_text(self):
        cases = [
            (GITHUB + "api.json", "{}", "json"),
            (GITHUB + "flow.mmd", "graph TD; A-->B", "mermaid"),
            (GITHUB + "notes.txt", "# not a heading", "text"),
            (GITHUB + "deploy.yaml", "a: 1", "code"),
            ("", '{"a": [1, 2]}', "json"),
            ("", "%% comment\nsequenceDiagram\n  A->>B: hi", "mermaid"),
            ("", "{ not json", "markdown"),
            ("https://git.example.test/onesa/abc", "Plain words", "markdown"),
        ]
        for source, body, expected in cases:
            with self.subTest(source=source, body=body):
                self.assertEqual(render.kind(source, body), expected)

    def test_data_and_diagrams_are_labelled_monospace_source(self):
        html, outline, kind = render.document(GITHUB + "api.json", '{"b":1,"a":"<x>"}', "API")
        self.assertEqual((kind, outline), ("json", []))
        self.assertIn("<figcaption>JSON data</figcaption>", html)
        self.assertIn('{\n  &quot;b&quot;: 1,\n  &quot;a&quot;: &quot;&lt;x&gt;&quot;\n}', html)
        html, _, _ = render.document(GITHUB + "flow.mmd", "graph TD; A-->B", "Flow")
        self.assertIn("<figcaption>Diagram source (Mermaid)</figcaption>", html)
        self.assertIn("A--&gt;B", html)
        html, _, _ = render.document(GITHUB + "notes.txt", "<b>keep</b>\n  spacing", "Notes")
        self.assertIn('<pre class="text">&lt;b&gt;keep&lt;/b&gt;\n  spacing</pre>', html)


if __name__ == "__main__":
    unittest.main()
