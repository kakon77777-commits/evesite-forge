from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.forge.generator import ForgeError, build, fingerprint, prepare
from core.manifest.contract import load_json

FIXTURES = ROOT / "examples/forge"


class GenericForge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "input"
        shutil.copytree(FIXTURES / "product", self.source)
        self.manifest = load_json(self.source / "manifest.json")
        self.spec_path = self.source / "source/site.json"
        self.spec = load_json(self.spec_path)
        self.output = self.base / "preview"

    def write_spec(self):
        self.spec_path.write_text(json.dumps(self.spec, ensure_ascii=False), encoding="utf-8")

    def build(self):
        return build(self.manifest, self.source, self.output)

    def reject(self, fragment):
        with self.assertRaisesRegex(ForgeError, fragment):
            self.build()
        self.assertFalse(self.output.exists())

    def test_product_multipage_build(self):
        receipt = self.build()
        paths = {p.relative_to(self.output).as_posix() for p in self.output.rglob("*") if p.is_file()}
        self.assertEqual(paths, {"index.html", "pages/guide.html", "style.css"})
        main = (self.output / "index.html").read_text(encoding="utf-8")
        guide = (self.output / "pages/guide.html").read_text(encoding="utf-8")
        self.assertIn('href="pages/guide.html"', main)
        self.assertIn('href="../index.html"', guide)
        self.assertIn('href="../style.css"', guide)
        self.assertIn('aria-current="page"', guide)
        self.assertEqual(receipt["site_type"], "product")

    def test_research_unicode_build(self):
        base = FIXTURES / "research"
        receipt = build(load_json(base / "manifest.json"), base, self.output)
        rendered = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertIn('lang="zh-Hant"', rendered)
        self.assertIn("研究命題", rendered)
        self.assertIn("合成資料", rendered)
        self.assertEqual(receipt["site_type"], "research")

    def test_deterministic_receipt_and_bytes(self):
        first = self.build()
        second = build(self.manifest, self.source, self.base / "other-preview")
        self.assertEqual(first, second)
        for record in first["artifact_files"]:
            path = record["path"]
            raw = (self.output / path).read_bytes()
            self.assertEqual(raw, (self.base / "other-preview" / path).read_bytes())
            self.assertEqual(hashlib.sha256(raw).hexdigest(), record["sha256"])
            self.assertEqual(len(raw), record["bytes"])
        self.assertEqual(first["artifact_sha256"], fingerprint(first["artifact_files"]))

    def test_receipt_scope_and_no_raw_metadata(self):
        receipt = self.build()
        self.assertFalse(receipt["source_pin_verified"])
        self.assertFalse(receipt["publication_approved"])
        self.assertFalse(receipt["deployed"])
        self.assertEqual(receipt["scope"], "local-preview-only")
        for path in self.output.rglob("*"):
            if path.is_file():
                self.assertNotIn("example-org/synthetic-site-source", path.read_text(encoding="utf-8"))
        self.assertFalse((self.output / "site.json").exists())
        self.assertFalse((self.output / "manifest.json").exists())

    def test_source_changes_change_projection_and_artifact(self):
        first = self.build()
        self.spec["pages"][0]["blocks"][0]["body"] = "Updated."
        self.write_spec()
        second = build(self.manifest, self.source, self.base / "updated")
        self.assertNotEqual(first["projection_sha256"], second["projection_sha256"])
        self.assertNotEqual(first["artifact_sha256"], second["artifact_sha256"])

    def test_unlisted_private_file_not_exported(self):
        (self.source / "source/private.txt").write_text("PRIVATE-SENTINEL", encoding="utf-8")
        self.build()
        self.assertFalse((self.output / "private.txt").exists())
        self.assertNotIn("PRIVATE-SENTINEL", "".join(p.read_text(encoding="utf-8")
                         for p in self.output.rglob("*") if p.is_file()))

    def test_unlisted_document_rejected_before_read(self):
        self.spec["pages"][1]["blocks"][0]["path"] = "private.txt"
        self.write_spec()
        self.reject("exactly site.json")

    def test_unused_allowlist_rejected(self):
        self.manifest["projection"]["files"].append("unused.md")
        self.reject("exactly site.json")

    def test_no_allowlist_rejected(self):
        self.manifest["projection"] = {"mode": "none", "files": []}
        self.reject("allowlist")

    def test_production_intent_rejected(self):
        self.manifest["deployment"].update(provider="github-pages", strategy="subpath",
                                           target_id="test", mount_path="demo")
        self.manifest["release"]["request"] = "production"
        self.manifest["governance"]["approval_ref"] = "test-approval"
        self.reject("production release")

    def test_dynamic_and_legacy_types_rejected(self):
        self.manifest["classification"]["technology"] = "dynamic"
        self.reject("static output only")
        self.manifest["classification"]["technology"] = "static"
        self.manifest["site_type"] = "theory-interface"
        self.reject("site type not supported")

    def test_retired_site_rejected(self):
        self.manifest["lifecycle"] = "retired"
        self.reject("lifecycle")

    def test_identity_mismatch(self):
        self.spec["site_id"] = "another-site"
        self.write_spec()
        self.reject("identity")

    def test_duplicate_page(self):
        self.spec["pages"].append(deepcopy(self.spec["pages"][0]))
        self.write_spec()
        self.reject("duplicate page")

    def test_missing_index(self):
        self.spec["pages"].pop(0)
        self.write_spec()
        self.reject("index page required")

    def test_unsafe_page_id(self):
        self.spec["pages"][1]["id"] = "../escape"
        self.write_spec()
        self.reject("invalid page ID")

    def test_unknown_fields_and_raw_html(self):
        self.spec["pages"][0]["blocks"][0]["html"] = "<script>alert(1)</script>"
        self.write_spec()
        self.reject("unknown fields")
        del self.spec["pages"][0]["blocks"][0]["html"]
        self.spec["pages"][0]["blocks"][0]["kind"] = "raw-html"
        self.write_spec()
        self.reject("unknown block kind")

    def test_text_and_document_escaped(self):
        self.spec["pages"][0]["blocks"][0]["body"] = '<script>alert("x")</script>'
        self.write_spec()
        (self.source / "source/docs/guide.md").write_text('<img src=x onerror="alert(1)">', encoding="utf-8")
        self.build()
        main = (self.output / "index.html").read_text(encoding="utf-8")
        guide = (self.output / "pages/guide.html").read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;", main)
        self.assertIn("&lt;img", guide)
        self.assertNotIn("<script", main)
        self.assertNotIn("<img", guide)
        self.assertIn("Content-Security-Policy", main)

    def test_document_path_escape(self):
        self.spec["pages"][1]["blocks"][0]["path"] = "../guide.md"
        self.write_spec()
        self.reject("portable")

    def test_document_unsupported_extension(self):
        self.spec["pages"][1]["blocks"][0]["path"] = "docs/guide.html"
        self.write_spec()
        self.reject("portable")

    def test_missing_file(self):
        (self.source / "source/docs/guide.md").unlink()
        self.reject("missing or case mismatch")

    def test_invalid_utf8_document(self):
        (self.source / "source/docs/guide.md").write_bytes(b"\xff")
        self.reject("UTF-8")

    def test_file_cap(self):
        (self.source / "source/docs/guide.md").write_bytes(b"a" * (256 * 1024 + 1))
        self.reject("size cap")

    def test_invalid_language(self):
        self.spec["language"] = '" onload="x'
        self.write_spec()
        self.reject("language tag")

    def test_source_pin_not_assumed(self):
        self.manifest["source"]["revision"] = "b" * 40
        receipt = self.build()
        self.assertFalse(receipt["source_pin_verified"])

    @unittest.skipUnless(os.name == "posix", "POSIX symlink test")
    def test_symlink_source_rejected(self):
        target = self.base / "outside.md"
        target.write_text("private", encoding="utf-8")
        document = self.source / "source/docs/guide.md"
        document.unlink()
        document.symlink_to(target)
        self.reject("links/reparse")

    @unittest.skipUnless(os.name == "posix", "POSIX hardlink test")
    def test_hardlinked_source_rejected(self):
        target = self.base / "outside.md"
        target.write_text("private", encoding="utf-8")
        document = self.source / "source/docs/guide.md"
        document.unlink()
        os.link(target, document)
        self.reject("hard-linked")

    def test_existing_output_never_overwritten(self):
        self.output.mkdir()
        existing = self.output / "keep.txt"
        existing.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ForgeError, "already exists"):
            self.build()
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep")

    def test_output_inside_checkout_rejected(self):
        with self.assertRaisesRegex(ForgeError, "outside source checkout"):
            build(self.manifest, self.source, ROOT / "forbidden-preview-k05")

    def test_source_output_overlap_rejected(self):
        with self.assertRaisesRegex(ForgeError, "overlap"):
            build(self.manifest, self.source, self.source / "source/preview")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions test")
    def test_public_parent_rejected(self):
        shared = self.base / "shared"
        shared.mkdir()
        shared.chmod(0o755)
        with self.assertRaisesRegex(ForgeError, "owner-only"):
            build(self.manifest, self.source, shared / "preview")

    def test_artifact_size_cap(self):
        with patch("core.forge.generator.MAX_ARTIFACT", 100):
            self.reject("artifact exceeds")

    def test_failed_write_leaves_no_stage(self):
        with patch("core.forge.generator.Path.rename", side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                self.build()
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.base.glob(".esf-k05-*")), [])

    def test_cli(self):
        result = subprocess.run([sys.executable, "-m", "core.forge.generator",
                                 str(self.source / "manifest.json"), "--source-base", str(self.source),
                                 "--output", str(self.output)], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["scope"], "local-preview-only")


if __name__ == "__main__":
    unittest.main(verbosity=2)
