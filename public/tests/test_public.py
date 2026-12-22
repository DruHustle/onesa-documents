import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import build as edition


class PublicEdition(unittest.TestCase):
    def test_public_release_matches_reviewed_deployment_baseline(self):
        # The public site is anonymous. A change to its approved static corpus
        # must therefore be an explicit reviewed release, not merely a
        # self-consistent edit to release.json and its chunks.
        release = json.loads((edition.ROOT / "release.json").read_text())
        self.assertEqual(
            release["deployment"],
            "dpl_HgK26DEvNtJS4i5bzXUd6sSVM8fz",
        )
        self.assertEqual(
            release["source_revision"],
            "d8a0807f43dfd83388927cdb1e84bf058ed81286",
        )
        self.assertEqual(
            release["archive_sha256"],
            "356ab43033cba59e9d04e3f27f66a13b84315e7a93da4b7f929b680b22db1e3a",
        )
        # Pin every display-only change independently from the immutable input archive.
        self.assertEqual(
            hashlib.sha256(json.dumps(release["display_name_files"], sort_keys=True).encode()).hexdigest(),
            "7074639202d997ef37eff2e622a4b4acfc4d18eaee23cd5f2702b21dad7a34e2",
        )

    def test_unapproved_display_name_bytes_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "display name checksum mismatch"):
            edition.display_name_bytes("index.html", b"AI Platform", {}, {"index.html": "0" * 64})

    def test_approved_artifact_is_reconstructed_without_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "site"
            with patch.dict("os.environ", {}, clear=True):
                edition.build(output)
            release = json.loads((edition.ROOT / "release.json").read_text())
            expected = release["files"] | release["display_name_files"]
            pins = json.loads((edition.ROOT / "discovery_hashes.json").read_text())
            self.assertEqual(hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest(),
                             "c0cf253fa72669268c9c19973b9a0a2bde135963226df2b155dc59a5231f668b")
            self.assertEqual(len(pins["files"]), 15)
            self.assertTrue(pins["files"].keys() <= expected.keys())
            expected.update(pins["files"])
            # The last step's result is pinned as well: new names, then new bytes.
            refined = json.loads((edition.ROOT / "refinements_hashes.json").read_text())
            self.assertEqual(hashlib.sha256(json.dumps(refined, sort_keys=True).encode()).hexdigest(),
                             "bbfde3e09e0ada42121dd46dc03c753a2379e29bded2a7a731ae9695c883cd0d")
            self.assertEqual((len(refined["renamed"]), len(refined["files"])), (25, 59))
            self.assertTrue(refined["renamed"].keys() <= expected.keys())
            for old, new in refined["renamed"].items():
                expected[new] = expected.pop(old)
            # Only the Cloudflare Pages rules are new files.
            self.assertEqual(refined["files"].keys() - expected.keys(), {"_headers", "_redirects"})
            expected.update(refined["files"])
            import check_discovery
            self.assertEqual(check_discovery.check(output), [])
            tutorial = (output / "tutorials.html").read_text()
            self.assertEqual(tutorial.count("What to check"), 7)
            self.assertNotIn("Screenshot unavailable", tutorial)
            files = {
                p.relative_to(output).as_posix(): hashlib.sha256(
                    p.read_bytes()
                ).hexdigest()
                for p in output.rglob("*")
                if p.is_file()
            }
            self.assertEqual(files, expected)
            self.assertIn("<h1>Onesa AI</h1>", (output / "docs/public/ai-platform.html").read_text())
            self.assertIn("https://platform.onesa.eu", (output / "index.html").read_text())
            for name in files:
                if Path(name).suffix in (".html", ".js", ".svg", ".mmd", ".json"):
                    text = (output / name).read_text()
                    if name == "generated/manuals.json":
                        for manual in json.loads(text):
                            self.assertIn("generated/manuals/" + manual["file"], files)
                            self.assertNotIn("AI Platform", manual["name"] + manual["description"])
                    else:
                        self.assertNotIn("ai platform", text.casefold(), name)
            for diagram in json.loads((output / "generated/diagrams.json").read_text()):
                path = "generated/diagrams/" + diagram["id"] + ".mmd"
                self.assertEqual(diagram["source_sha256"], files[path])
            self.assertIn(
                "Onesa Developer Docs",
                (output / "docs/public/introduction.html").read_text(),
            )
            self.assertTrue(list(output.glob("generated/**/*.pdf")))
            self.assertFalse((output / "docs/hr").exists())
            self.assertFalse(
                (output / "docs/architecture/ONESA_DESIGN_SYSTEM.html").exists()
            )
            self.assertFalse((output / "api/attachments").exists())
            for name in files:
                self.assertFalse(name.endswith((".sqlite", ".env", ".py")))

            scripts = output / "assets/js"
            runtime, = scripts.glob("runtime~main.*.js")
            chunk_map = re.search(
                r'\.u=e=>"assets/js/"\+\(\{([^}]+)\}\[e\]\|\|e\)\+"\."\+\{([^}]+)\}\[e\]\+"\.js"',
                runtime.read_text(),
            )
            self.assertIsNotNone(chunk_map, "Docusaurus runtime module map changed")
            names = dict(re.findall(r'(\d+):"([a-f\d]+)"', chunk_map[1]))
            hashes = dict(re.findall(r'(\d+):"([a-f\d]+)"', chunk_map[2]))
            self.assertTrue(hashes, "Docusaurus runtime has no chunks")
            expected_chunks = {f"{names.get(chunk, chunk)}.{digest}.js" for chunk, digest in hashes.items()}
            missing = sorted(name for name in expected_chunks if not (scripts / name).is_file())
            self.assertEqual(missing, [], "Routes depend on these absent JavaScript chunks")
