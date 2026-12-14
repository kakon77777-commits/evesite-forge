from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.forge import generator as g, composition as c, pipeline as p
from core.manifest.contract import load_json


class PreviewPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.store_root = self.base / "store"
        self.store_root.mkdir(mode=0o700)
        self.store = p.PreviewStore(self.store_root, create=True)
        self.addCleanup(self.store.db.close)
        self.product = self.base / "product"
        self.research = self.base / "research"
        shutil.copytree(ROOT / "examples/forge/product", self.product)
        shutil.copytree(ROOT / "examples/composition/research", self.research)
        self.pm = load_json(self.product / "manifest.json")
        self.rm = load_json(self.research / "manifest.json")
        self.pid = self.pm["site_id"]
        self.rid = self.rm["site_id"]

    def product_build(self, generation=0):
        return self.store.build(self.pm, self.product, "static", expected_generation=generation)

    def research_build(self, generation=0):
        return self.store.build(self.rm, self.research, "composition", expected_generation=generation)

    def update_product(self):
        path = self.product / "source/site.json"
        data = load_json(path)
        data["pages"][0]["summary"] = "Changed."
        path.write_text(json.dumps(data), encoding="utf-8")

    def jobs(self, pg=0, rg=0):
        return [{"site_id": self.pid, "manifest": self.pm, "source_base": self.product,
                 "engine": "static", "expected_generation": pg},
                {"site_id": self.rid, "manifest": self.rm, "source_base": self.research,
                 "engine": "composition", "expected_generation": rg}]

    def test_first_build_and_current_receipt(self):
        result = self.product_build()
        self.assertEqual((result["cache"], result["generation"]), ("miss", 1))
        current = self.store.current(self.pid)
        self.assertEqual(current["build_id"], result["build_id"])
        self.assertFalse(current["receipt"]["deployed"])
        self.assertTrue((self.store_root / result["artifact_directory"] / "index.html").exists())

    def test_cache_hit_skips_renderer(self):
        first = self.product_build()
        with patch.object(g, "render_inputs", side_effect=AssertionError("must not render")):
            again = self.product_build(1)
        self.assertEqual(again["build_id"], first["build_id"])
        self.assertEqual(again["cache"], "hit")
        self.assertFalse(again["changed"])
        self.assertEqual(len(self.store.history(self.pid)), 1)

    def test_composition_cache_hit(self):
        self.research_build()
        with patch.object(c, "render_inputs", side_effect=AssertionError("must not render")):
            self.assertEqual(self.research_build(1)["cache"], "hit")

    def test_two_site_incremental_only_changed_renders(self):
        first = self.store.batch(self.jobs())
        self.assertEqual(first["counts"]["rendered"], 2)
        self.update_product()
        with patch.object(c, "render_inputs", side_effect=AssertionError("unchanged site rendered")):
            second = self.store.batch(self.jobs(1, 1))
        self.assertEqual(second["counts"], {"ok": 2, "failed": 0, "cache_hits": 1, "rendered": 1})
        self.assertEqual(second["results"][0]["generation"], 2)
        self.assertEqual(second["results"][1]["generation"], 1)

    def test_failed_site_preserves_head_and_other_progress(self):
        first = self.product_build()
        (self.product / "source/site.json").write_text("invalid JSON", encoding="utf-8")
        result = self.store.batch(self.jobs(1, 0))
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(result["counts"]["ok"], 1)
        self.assertEqual(self.store.current(self.pid)["build_id"], first["build_id"])
        self.assertEqual(self.store.current(self.rid)["generation"], 1)

    def test_unlisted_file_change_does_not_invalidate(self):
        first = self.product_build()
        (self.product / "source/private.txt").write_text("not in projection", encoding="utf-8")
        self.assertEqual(self.product_build(1)["build_id"], first["build_id"])

    def test_document_change_invalidates(self):
        first = self.product_build()
        (self.product / "source/docs/guide.md").write_text("Changed document", encoding="utf-8")
        second = self.product_build(1)
        self.assertNotEqual(first["build_id"], second["build_id"])
        self.assertNotEqual(first["artifact_sha256"], second["artifact_sha256"])

    def test_manifest_change_invalidates(self):
        first = self.product_build()
        self.pm["title"] = "Renamed product"
        self.assertNotEqual(self.product_build(1)["build_id"], first["build_id"])

    def test_renderer_identity_change_invalidates_even_same_output(self):
        first = self.product_build()
        with patch.object(p, "code_identity", return_value="b" * 64):
            second = self.product_build(1)
        self.assertNotEqual(first["build_id"], second["build_id"])
        self.assertEqual(first["artifact_sha256"], second["artifact_sha256"])

    def test_previous_build_reused_as_new_generation(self):
        original = (self.product / "source/site.json").read_bytes()
        first = self.product_build()
        self.update_product()
        self.product_build(1)
        (self.product / "source/site.json").write_bytes(original)
        third = self.product_build(2)
        self.assertEqual(third["cache"], "hit")
        self.assertEqual(third["build_id"], first["build_id"])
        self.assertEqual(third["generation"], 3)
        self.assertEqual([r["generation"] for r in self.store.history(self.pid)], [3, 2, 1])

    def test_stale_generation_rejected_across_connections(self):
        self.product_build()
        with p.PreviewStore(self.store_root) as other:
            with self.assertRaisesRegex(p.PipelineError, "stale preview generation"):
                other.build(self.pm, self.product, "static", expected_generation=0)
        self.assertEqual(len(self.store.history(self.pid)), 1)

    def test_persistence_reopen(self):
        first = self.product_build()
        with p.PreviewStore(self.store_root) as other:
            self.assertEqual(other.current(self.pid)["build_id"], first["build_id"])
            self.assertEqual(other.build(self.pm, self.product, "static", expected_generation=1)["cache"], "hit")

    def test_corrupted_artifact_rejected_without_overwrite(self):
        first = self.product_build()
        path = self.store_root / first["artifact_directory"] / "index.html"
        path.write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(p.PipelineError, "integrity mismatch"):
            self.product_build(1)
        self.assertEqual(path.read_text(), "tampered")
        with self.assertRaisesRegex(p.PipelineError, "integrity mismatch"):
            self.store.current(self.pid)
        self.assertEqual(self.store.head(self.pid)["generation"], 1)

    def test_extra_artifact_file_rejected(self):
        first = self.product_build()
        (self.store_root / first["artifact_directory"] / "extra.txt").write_text("extra")
        with self.assertRaisesRegex(p.PipelineError, "unexpected artifact path"):
            self.product_build(1)

    def test_extra_empty_directory_rejected(self):
        first = self.product_build()
        (self.store_root / first["artifact_directory"] / "extra").mkdir()
        with self.assertRaisesRegex(p.PipelineError, "unexpected artifact directories"):
            self.product_build(1)

    @unittest.skipUnless(os.name == "posix", "POSIX symlink check")
    def test_artifact_symlink_rejected(self):
        first = self.product_build()
        path = self.store_root / first["artifact_directory"] / "style.css"
        outside = self.base / "outside.css"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaisesRegex(p.PipelineError, "unsafe artifact file"):
            self.product_build(1)

    def test_receipt_tamper_detected(self):
        first = self.product_build()
        self.store.db.execute("UPDATE builds SET receipt_sha256=? WHERE build_id=?", ("0"*64, first["build_id"]))
        with self.assertRaisesRegex(p.PipelineError, "receipt fingerprint"):
            self.product_build(1)

    def test_failure_before_object_promotion_keeps_head(self):
        first = self.product_build()
        self.update_product()
        with patch.object(g, "write_preview", side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                self.product_build(1)
        self.assertEqual(self.store.current(self.pid)["build_id"], first["build_id"])

    def test_crash_orphan_adopted_only_after_exact_rebuild(self):
        first = self.product_build()
        self.store.db.execute("DELETE FROM history")
        self.store.db.execute("DELETE FROM heads")
        self.store.db.execute("DELETE FROM builds")
        self.assertEqual(self.store.recover()["orphan_objects"], [first["build_id"]])
        rebuilt = self.product_build()
        self.assertEqual(rebuilt["build_id"], first["build_id"])
        self.assertEqual(rebuilt["cache"], "miss")
        self.assertEqual(self.store.recover()["orphan_objects"], [])

    def test_mismatched_orphan_not_overwritten(self):
        first = self.product_build()
        self.store.db.execute("DELETE FROM history")
        self.store.db.execute("DELETE FROM heads")
        self.store.db.execute("DELETE FROM builds")
        path = self.store_root / first["artifact_directory"] / "index.html"
        path.write_text("modified")
        with self.assertRaisesRegex(p.PipelineError, "orphan artifact mismatch"):
            self.product_build()
        self.assertIsNone(self.store.head(self.pid))
        self.assertEqual(path.read_text(), "modified")

    def test_recover_only_abandoned_stages(self):
        first = self.product_build()
        objects = self.store_root / "objects"
        stage = objects / ".esf-k05-abandoned"
        stage.mkdir()
        (stage / "file").write_text("partial")
        unknown = objects / "keep"
        unknown.mkdir()
        result = self.store.recover()
        self.assertEqual(result["removed_stages"], [stage.name])
        self.assertFalse(stage.exists())
        self.assertTrue(unknown.exists())
        self.assertTrue((self.store_root / first["artifact_directory"]).exists())

    def test_missing_object_reported(self):
        first = self.product_build()
        shutil.rmtree(self.store_root / first["artifact_directory"])
        self.assertEqual(self.store.recover()["missing_objects"], [first["build_id"]])
        with self.assertRaises(p.PipelineError):
            self.store.current(self.pid)

    def test_duplicate_batch_sites_preflight(self):
        jobs = self.jobs()
        jobs.append(deepcopy(jobs[0]))
        with self.assertRaisesRegex(p.PipelineError, "duplicate"):
            self.store.batch(jobs)
        self.assertIsNone(self.store.head(self.pid))

    def test_batch_identity_mismatch_isolated(self):
        jobs = self.jobs()
        jobs[0]["manifest"] = self.rm
        result = self.store.batch(jobs)
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(result["counts"]["ok"], 1)
        self.assertIsNone(self.store.head(self.pid))

    def test_unknown_engine_rejected(self):
        with self.assertRaisesRegex(p.PipelineError, "unknown trusted engine"):
            self.store.build(self.pm, self.product, "os.system", expected_generation=0)

    def test_store_source_overlap_rejected(self):
        with self.assertRaisesRegex(p.PipelineError, "source/store overlap"):
            self.store.build(self.pm, self.base, "static", expected_generation=0)

    def test_checkout_store_rejected(self):
        with self.assertRaisesRegex(p.PipelineError, "outside checkout"):
            p.PreviewStore(ROOT, create=True)

    def test_legacy_prepare_unchanged_shape(self):
        for renderer, manifest, base in ((g, self.pm, self.product), (c, self.rm, self.research)):
            with self.subTest(renderer=renderer.__name__):
                old = renderer.prepare(manifest, base)
                new = renderer.render_inputs(manifest, renderer.load_inputs(manifest, base))
                self.assertEqual(old, new)

    def test_cli_batch_and_partial_exit(self):
        request = self.base / "batch.json"
        request.write_text(json.dumps({"schema_version": p.BATCH, "jobs": [
            {"site_id": self.pid, "manifest": "product/manifest.json", "source_base": "product",
             "engine": "static", "expected_generation": 0},
            {"site_id": self.rid, "manifest": "missing.json", "source_base": "research",
             "engine": "composition", "expected_generation": 0}
        ]}), encoding="utf-8")
        proc = subprocess.run([sys.executable, "-m", "core.forge.pipeline", "--store",
                               str(self.store_root), "batch", str(request)], cwd=ROOT,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["counts"]["ok"], 1)
        self.assertEqual(result["counts"]["failed"], 1)
        self.assertEqual(self.store.current(self.pid)["generation"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
