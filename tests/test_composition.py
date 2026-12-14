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
from core.forge import composition as c, generator as g
from core.manifest.contract import load_json

FIXTURES = ROOT / "examples/composition"


class CompositionContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "source-package"
        shutil.copytree(FIXTURES / "product", self.source)
        self.manifest = load_json(self.source / "manifest.json")
        self.spec_path = self.source / "source/site.json"
        self.spec = load_json(self.spec_path)
        self.output = self.base / "preview"

    def save(self):
        self.spec_path.write_text(json.dumps(self.spec, ensure_ascii=False), encoding="utf-8")

    def build(self):
        return c.build(self.manifest, self.source, self.output)

    def reject(self, fragment):
        self.save()
        with self.assertRaisesRegex(g.ForgeError, fragment):
            self.build()
        self.assertFalse(self.output.exists())

    def test_catalog_fixed_exact_versions(self):
        catalog = c.catalog()
        self.assertEqual(len(catalog["templates"]), 6)
        self.assertEqual(len(catalog["modules"]), 8)
        self.assertTrue(all(row["ref"].endswith("@1") for row in catalog["templates"] + catalog["modules"]))
        self.assertEqual(catalog, c.catalog())

    def test_product_composition(self):
        receipt = self.build()
        self.assertEqual(receipt["template"], "product@1")
        self.assertEqual(receipt["module_instances"]["page-links@1"], 2)
        self.assertEqual(sum(receipt["module_instances"].values()), 7)
        main = (self.output / "index.html").read_text(encoding="utf-8")
        guide = (self.output / "pages/guide.html").read_text(encoding="utf-8")
        self.assertIn("layout-product", main)
        self.assertIn("<details>", main)
        self.assertIn('href="pages/guide.html"', main)
        self.assertIn('href="../index.html"', guide)
        self.assertIn("notice caution", guide)

    def test_research_composition_and_all_modules(self):
        source = FIXTURES / "research"
        receipt = c.build(load_json(source / "manifest.json"), source, self.output)
        page = (self.output / "index.html").read_text(encoding="utf-8")
        self.assertEqual(receipt["template"], "research@1")
        self.assertIn('lang="zh-Hant"', page)
        self.assertIn("<caption>合成測試資料</caption>", page)
        self.assertIn('<th scope="col">', page)
        self.assertIn('<dl class="metrics">', page)
        self.assertIn("合成來源", page)
        self.assertIn("非實測數據", page)

    def test_all_templates_can_render_compatible_type(self):
        for ref, template in c.TEMPLATES.items():
            with self.subTest(template=ref):
                self.spec["template"] = ref
                self.manifest["site_type"] = template.site_types[0]
                self.save()
                files, receipt, _ = c.prepare(self.manifest, self.source)
                self.assertIn(f"layout-{template.layout}".encode(), files["index.html"])
                self.assertEqual(receipt["template"], ref)
                self.assertIn(template.css.encode(), files["style.css"])

    def test_template_changes_artifact(self):
        first = self.build()
        self.spec["template"] = "generic@1"
        self.save()
        other = c.build(self.manifest, self.source, self.base / "other")
        self.assertNotEqual(first["artifact_sha256"], other["artifact_sha256"])
        self.assertNotEqual(first["composition_sha256"], other["composition_sha256"])

    def test_receipt_determinism_and_file_hashes(self):
        first = self.build()
        second = c.build(self.manifest, self.source, self.base / "other")
        self.assertEqual(first, second)
        self.assertEqual(first["artifact_sha256"], g.fingerprint(first["artifact_files"]))
        for record in first["artifact_files"]:
            raw = (self.output / record["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), record["sha256"])
            self.assertEqual(len(raw), record["bytes"])

    def test_receipt_no_authority(self):
        receipt = self.build()
        self.assertEqual(receipt["schema_version"], c.RECEIPT)
        self.assertEqual(receipt["scope"], "local-preview-only")
        for key in ("deployed", "source_pin_verified", "publication_approved"):
            self.assertIs(receipt[key], False)
        self.assertFalse((self.output / "site.json").exists())
        self.assertFalse((self.output / "manifest.json").exists())

    def test_unknown_template_version(self):
        self.spec["template"] = "product@2"
        self.reject("unknown template")

    def test_incompatible_template(self):
        self.spec["template"] = "research@1"
        self.reject("template incompatible")

    def test_unknown_module_version(self):
        self.spec["pages"][0]["modules"][0]["module"] = "features@99"
        self.reject("unknown module")

    def test_no_dynamic_import(self):
        self.spec["pages"][0]["modules"][0]["module"] = "os.system@1"
        self.reject("unknown module")

    def test_unknown_config_field(self):
        self.spec["pages"][0]["modules"][1]["config"]["html"] = "<script>x</script>"
        self.reject("unknown fields")

    def test_unknown_composition_field(self):
        self.spec["plugins"] = ["example"]
        self.reject("unknown fields")

    def test_duplicate_module_id_rejected(self):
        self.spec["pages"][0]["modules"][1]["id"] = "features"
        self.reject("duplicate module instance")

    def test_same_instance_id_different_pages_allowed(self):
        self.spec["pages"][1]["modules"][0]["id"] = "features"
        self.save()
        self.build()
        self.assertIn('id="module-features"', (self.output / "pages/guide.html").read_text())

    def test_duplicate_page_rejected(self):
        self.spec["pages"].append(deepcopy(self.spec["pages"][0]))
        self.reject("duplicate page")

    def test_missing_index_rejected(self):
        self.spec["pages"].pop(0)
        self.reject("index page required")

    def test_bad_identity(self):
        self.spec["site_id"] = "not-this-site"
        self.reject("identity")

    def test_link_to_missing_page(self):
        self.spec["pages"][0]["modules"][-1]["config"]["items"][0]["page_id"] = "missing"
        self.reject("unknown internal page link")

    def test_external_and_javascript_link_rejected(self):
        for target in ("https://example.com/", "javascript:alert(1)", "../index"):
            with self.subTest(target=target):
                self.spec["pages"][0]["modules"][-1]["config"]["items"][0]["page_id"] = target
                self.reject("unknown internal page link")

    def test_table_width_rejected(self):
        self.spec["pages"][0]["modules"].append({"id":"table", "module":"table@1", "title":"Table",
                                                "config":{"caption":"Test", "columns":["A","B"], "rows":[["one"]]}})
        self.reject("row width")

    def test_metrics_require_notes(self):
        self.spec["pages"][0]["modules"].append({"id":"metric", "module":"metrics@1", "title":"Metric",
                                                 "config":{"items":[{"label":"A","value":"1"}]}})
        self.reject("unknown fields")

    def test_faq_requires_text(self):
        self.spec["pages"][0]["modules"][2]["config"]["items"][0]["answer"] = ""
        self.reject("nonempty bounded text")

    def test_notice_tone_injection_rejected(self):
        self.spec["pages"][1]["modules"][1]["config"]["tone"] = 'x" onclick="alert(1)'
        self.reject("unknown notice tone")

    def test_text_config_escaped_and_no_script(self):
        self.spec["pages"][0]["modules"][1]["config"]["body"] = '<script>alert(1)</script>'
        self.spec["pages"][0]["modules"][2]["config"]["items"][0]["question"] = '<img src=x onerror=alert(1)>'
        self.spec["pages"][0]["modules"][-1]["config"]["items"][0]["label"] = '<svg onload=alert(1)>'
        self.save()
        self.build()
        page = (self.output / "index.html").read_text(encoding="utf-8")
        for raw, escaped in (("<script", "&lt;script"), ("<img", "&lt;img"), ("<svg", "&lt;svg")):
            self.assertNotIn(raw, page)
            self.assertIn(escaped, page)
        self.assertIn("Content-Security-Policy", page)

    def test_document_escape_and_unlisted_file_not_emitted(self):
        (self.source / "source/docs/guide.md").write_text("<script>bad</script>", encoding="utf-8")
        (self.source / "source/private.txt").write_text("PRIVATE-SENTINEL", encoding="utf-8")
        self.build()
        page = (self.output / "pages/guide.html").read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("PRIVATE-SENTINEL", "".join(p.read_text(encoding="utf-8")
                         for p in self.output.rglob("*") if p.is_file()))

    def test_unlisted_document_rejected(self):
        self.spec["pages"][1]["modules"][0]["config"]["path"] = "docs/other.md"
        self.reject("exactly site.json")

    def test_unused_projection_rejected(self):
        self.manifest["projection"]["files"].append("extra.txt")
        self.reject("exactly site.json")

    def test_path_escape_rejected(self):
        self.spec["pages"][1]["modules"][0]["config"]["path"] = "../outside.txt"
        self.reject("portable")

    @unittest.skipUnless(os.name == "posix", "POSIX symlink test")
    def test_symlink_rejected(self):
        path = self.source / "source/docs/guide.md"
        outside = self.base / "outside.md"
        outside.write_text("private", encoding="utf-8")
        path.unlink()
        path.symlink_to(outside)
        self.reject("links/reparse")

    def test_artifact_budget(self):
        with patch.object(g, "MAX_ARTIFACT", 100):
            self.reject("artifact exceeds")

    def test_module_limit(self):
        self.spec["pages"][0]["modules"] = [
            {"id":f"m-{i}", "module":"text@1", "title":"T", "config":{"body":"Text"}}
            for i in range(g.MAX_BLOCKS + 1)]
        self.reject("invalid array size")

    def test_production_intent_rejected(self):
        self.manifest["deployment"].update(provider="github-pages", strategy="subpath",
                                           target_id="test", mount_path="demo")
        self.manifest["release"]["request"] = "production"
        self.manifest["governance"]["approval_ref"] = "test-approval"
        self.reject("production release")

    def test_existing_output_not_replaced(self):
        self.output.mkdir()
        keep = self.output / "keep.txt"
        keep.write_text("keep")
        with self.assertRaisesRegex(g.ForgeError, "already exists"):
            self.build()
        self.assertEqual(keep.read_text(), "keep")

    def test_legacy_k05_compatible(self):
        source = ROOT / "examples/forge/product"
        receipt = g.build(load_json(source / "manifest.json"), source, self.output)
        self.assertEqual(receipt["schema_version"], g.RECEIPT)
        self.assertIn("pages/guide.html", {r["path"] for r in receipt["artifact_files"]})

    def test_cli_catalog_inspect_and_build(self):
        for command in (
            ["catalog"],
            ["inspect", str(self.source / "manifest.json"), "--source-base", str(self.source)],
            ["build", str(self.source / "manifest.json"), "--source-base", str(self.source), "--output", str(self.output)],
        ):
            proc = subprocess.run([sys.executable, "-m", "core.forge.composition", *command],
                                  cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            if command[0] == "catalog":
                self.assertEqual(len(data["templates"]), 6)
            else:
                self.assertEqual(data["template"], "product@1")
            if command[0] == "inspect":
                self.assertFalse(self.output.exists())
        self.assertTrue(self.output.is_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
