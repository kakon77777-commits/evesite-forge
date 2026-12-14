from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.manifest.contract import load_json, load_json_bytes, migrate_legacy, portable_path, structural_errors, validate

GOOD = ROOT / "examples/manifests/research-preview.json"
BAD = ROOT / "examples/manifests/rejected-production.json"


class ManifestContract(unittest.TestCase):
    def setUp(self):
        self.data = load_json(GOOD)

    def reject(self, fragment):
        self.assertTrue(any(fragment in x for x in validate(self.data)), validate(self.data))

    def production(self):
        self.data["release"]["request"] = "production"
        self.data["governance"]["approval_ref"] = "synthetic-review"

    def test_valid_preview(self):
        self.assertEqual(validate(self.data), [])

    def test_rejected_fixture(self):
        self.assertGreaterEqual(len(validate(load_json(BAD))), 1)

    def test_unknown_version(self):
        self.data["schema_version"] = "v99"
        self.reject("schema_version")

    def test_required_and_unknown_properties(self):
        del self.data["site_id"]
        self.data["token"] = "synthetic-placeholder"
        self.reject("required")
        self.reject("unknown properties")

    def test_bad_identity_and_boolean_type(self):
        self.data["site_id"] = "ABC/path"
        self.data["governance"]["auto_update_requested"] = 1
        self.reject("site_id")
        self.reject("wrong type")

    def test_source_must_be_pinned(self):
        self.data["source"]["revision"] = "main"
        self.reject("revision")

    def test_source_kind_exclusive(self):
        self.data["source"]["bundle_sha256"] = "b" * 64
        self.reject("no bundle digest")

    def test_bundle_source(self):
        self.data["source"].update(kind="bundle", repository=None, revision=None, bundle_sha256="b" * 64, root=".")
        self.assertEqual(validate(self.data), [])

    def test_path_escape_and_reserved(self):
        for value in ("../x", "/x", "a/../x", "a//b", "C:/x", "a\\b", "%2e%2e/x", ".env", "a/NUL.txt", "a/secrets/key", "x.", "a/./b"):
            with self.subTest(value=value):
                self.assertFalse(portable_path(value))
                self.data["projection"]["files"] = [value]
                self.reject("unsafe portable path")

    def test_projection_collision(self):
        self.data["projection"]["files"] = ["A.md", "a.md"]
        self.reject("case-insensitive")
        self.data["projection"]["files"] = ["a", "a/b.md"]
        self.reject("file/directory")

    def test_empty_projection(self):
        self.data["projection"]["files"] = []
        self.reject("allowlist requires files")

    def test_release_requires_target(self):
        self.data["deployment"].update(provider="none", strategy="none", target_id=None, mount_path=None)
        self.reject("requires a deployment target")

    def test_pages_rejects_dynamic(self):
        self.data["classification"]["technology"] = "dynamic"
        self.reject("static output only")

    def test_mount_and_local_strategy(self):
        self.data["deployment"]["mount_path"] = "../escape"
        self.reject("safe relative mount")
        self.data["deployment"].update(provider="local", strategy="subpath", mount_path="ok")
        self.reject("local provider and strategy")

    def test_production_requires_approval_reference(self):
        self.data["release"]["request"] = "production"
        self.reject("approval reference")

    def test_production_is_description_only(self):
        self.production()
        self.assertEqual(validate(self.data), [])
        self.data["source"]["visibility"] = "unknown"
        self.reject("visibility unknown")

    def test_private_production_not_supported(self):
        self.production()
        self.data["classification"]["audience"] = "internal"
        self.reject("limited to public")

    def test_retired_production_rejected(self):
        self.production()
        self.data["lifecycle"] = "retired"
        self.reject("incompatible")

    def test_auto_update_not_implicit(self):
        self.data["governance"]["auto_update_requested"] = True
        self.reject("auto-update intent")

    def test_duplicate_json_and_nonfinite(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":Infinity}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_json_bytes(raw)

    def test_schema_unknown_keyword_fail_closed(self):
        with self.assertRaises(ValueError):
            structural_errors("abc", {"type": "string", "unimplemented": True})

    def test_legacy_migration(self):
        manifests = migrate_legacy()
        self.assertEqual([m["site_id"] for m in manifests], ["gwsm", "theory-interface"])
        for m in manifests:
            self.assertEqual(validate(m), [])
            self.assertEqual(m["lifecycle"], "reference")
            self.assertEqual(m["release"]["request"], "none")
            self.assertEqual(m["deployment"]["provider"], "none")
            self.assertEqual(m["projection"]["files"], [])

    def test_legacy_drift_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("docs/K00/legacy-baseline.json", "registry/site-group.json"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / rel, root / rel)
            with (root / "registry/site-group.json").open("ab") as f:
                f.write(b" ")
            with self.assertRaisesRegex(ValueError, "drift"):
                migrate_legacy(root)

    def test_cli_valid_and_rejected(self):
        for file, code in ((GOOD, 0), (BAD, 1)):
            with self.subTest(file=file):
                proc = subprocess.run([sys.executable, "-m", "core.manifest.contract", "validate", str(file)],
                                      cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(proc.returncode, code, proc.stderr)
                if code == 0:
                    self.assertIn("no release or execution authorization", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
