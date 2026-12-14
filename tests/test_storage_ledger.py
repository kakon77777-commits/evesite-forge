from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.discovery.engine import import_capture, import_urls
from core.manifest.contract import load_json
from core.registry.model import RegistryError
from core.storage.ledger import AssetStore, StoreError
from core.storage.intake import verify_report

REGISTRY = ROOT / "examples/registry/synthetic-registry.json"
CAPTURE = ROOT / "examples/discovery/synthetic-github-capture.json"
URLS = ROOT / "examples/discovery/synthetic-url-intake.json"
AT = "2026-12-15T01:00:00Z"
LATER = "2026-12-15T02:00:00Z"
CID = "github-repo-101"


class StorageContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.sqlite3"
        self.store = AssetStore(self.path, create=True)
        self.addCleanup(self.store.close)
        self.snapshot = load_json(REGISTRY)
        self.capture = load_json(CAPTURE)

    def save(self, revision=0):
        return self.store.save_snapshot(self.snapshot, expected_revision=revision, actor_ref="operator-test")

    def report(self):
        return import_capture(self.capture, self.snapshot)

    def import_report(self):
        return self.store.import_report(self.report())["report_id"]

    def review(self, rid, **kwargs):
        args = dict(disposition="defer", actor_ref="operator-test", reason_code="needs-evidence",
                    recorded_at=AT, expected_revision=0)
        args.update(kwargs)
        return self.store.review(CID, rid, **args)

    def test_empty_is_unknown(self):
        self.assertIsNone(self.store.get_snapshot())
        self.assertIsNone(self.store.stats()["statistics"])
        self.assertEqual(self.store.history(), [])
        self.assertEqual(self.store.list_candidates()["total"], 0)

    def test_persistence_reopen_and_count(self):
        result = self.save()
        self.assertEqual(result["revision"], 1)
        with AssetStore(self.path) as other:
            stats = other.stats()
            self.assertEqual(stats["statistics"]["counts"]["websites"], 3)
            self.assertIsNone(stats["statistics"]["verified_live_websites"])
            self.assertEqual(other.get_site("old-a")["site"]["manifest"]["site_id"], "research-a")

    def test_snapshot_idempotent(self):
        first = self.save()
        second = self.save(1)
        self.assertEqual(first["digest"], second["digest"])
        self.assertFalse(second["created"])
        self.assertEqual(len(self.store.history()), 1)

    def test_normalized_reorder_idempotent(self):
        first = self.save()
        for key in ("sites", "endpoints", "domains", "deployments"):
            self.snapshot[key].reverse()
        self.assertEqual(self.save(1)["digest"], first["digest"])

    def test_optimistic_concurrency(self):
        self.save()
        with AssetStore(self.path) as other:
            with self.assertRaisesRegex(StoreError, "stale registry"):
                other.save_snapshot(self.snapshot, expected_revision=0, actor_ref="operator-test")
        self.assertEqual(len(self.store.history()), 1)

    def test_history_export_filters(self):
        self.save()
        self.snapshot["as_of"] = AT
        self.snapshot["sites"][0]["manifest"]["title"] = "Renamed"
        self.snapshot["sites"][0]["manifest"]["lifecycle"] = "retired"
        self.save(1)
        self.assertEqual([r["revision"] for r in self.store.history()], [2, 1])
        self.assertEqual(self.store.get_site("old-a", 1)["site"]["manifest"]["title"], "Research A")
        self.assertEqual(self.store.get_site("old-a")["site"]["manifest"]["title"], "Renamed")
        self.assertEqual(self.store.list_sites(site_type="research", limit=1)["total"], 2)
        self.assertEqual(self.store.list_sites(lifecycle="retired")["total"], 1)

    def test_site_removal_forbidden(self):
        self.save()
        self.snapshot["sites"].pop()
        with self.assertRaisesRegex(StoreError, "site removal"):
            self.save(1)
        self.assertEqual(self.store.get_snapshot()["revision"], 1)

    def test_alias_cannot_disappear_or_be_reassigned(self):
        self.save()
        self.snapshot["sites"][0]["aliases"] = []
        self.snapshot["sites"][1]["aliases"] = ["old-a"]
        with self.assertRaisesRegex(StoreError, "historical aliases"):
            self.save(1)
        self.assertEqual(self.store.get_site("old-a")["site"]["manifest"]["site_id"], "research-a")

    def test_time_regression(self):
        self.save()
        self.snapshot["as_of"] = "2026-12-14T00:00:00Z"
        with self.assertRaisesRegex(StoreError, "time regression"):
            self.save(1)

    def test_deployment_id_reassignment_rolls_back(self):
        self.save()
        self.snapshot["deployments"][0]["target_id"] = "new-target"
        self.snapshot["sites"][0]["aliases"].append("new-alias")
        with self.assertRaisesRegex(StoreError, "deployment ID reassignment"):
            self.save(1)
        self.assertEqual(len(self.store.history()), 1)
        row = self.store.conn.execute("SELECT * FROM site_names WHERE name='new-alias'").fetchone()
        self.assertIsNone(row)

    def test_deployment_slot_reassignment_after_removal(self):
        self.save()
        removed = self.snapshot["deployments"].pop(1)
        self.snapshot["endpoints"][2]["deployment_id"] = None
        self.save(1)
        removed["deployment_id"] = "different-id"
        self.snapshot["deployments"].append(removed)
        with self.assertRaisesRegex(StoreError, "slot reassignment"):
            self.save(2)

    def test_invalid_snapshot_is_atomic(self):
        self.save()
        self.snapshot["endpoints"][0]["site_id"] = "missing"
        with self.assertRaises(RegistryError):
            self.save(1)
        self.assertEqual(len(self.store.history()), 1)

    def test_report_content_reconstructed(self):
        report = self.report()
        canonical = verify_report(report)
        self.assertEqual(canonical["counts"], report["counts"])
        self.assertTrue(all(c["matches"] == {"source_site_ids": [], "endpoint_site_ids": []}
                            for c in canonical["candidates"]))
        report["candidates"][0]["matches"]["source_site_ids"] = ["arbitrary-hint"]
        self.assertEqual(verify_report(report), canonical)

    def test_report_tamper_evidence_rejected(self):
        report = self.report()
        report["observations"][0]["facts"]["visibility"] = "unknown"
        with self.assertRaisesRegex(RegistryError, "digest mismatch"):
            self.store.import_report(report)
        self.assertEqual(self.store.list_candidates()["total"], 0)

    def test_report_tamper_candidate_rejected(self):
        report = self.report()
        report["candidates"][0]["urls"] = ["https://example.org/"]
        with self.assertRaisesRegex(RegistryError, "candidate derivation"):
            self.store.import_report(report)

    def test_report_false_authority_rejected(self):
        report = self.report()
        report["grants_management_or_release_authority"] = True
        with self.assertRaisesRegex(RegistryError, "authority"):
            self.store.import_report(report)

    def test_report_idempotence_and_separation(self):
        rid = self.import_report()
        second = self.store.import_report(self.report())
        self.assertFalse(second["created"])
        self.assertEqual(second["report_id"], rid)
        self.assertIsNone(self.store.get_snapshot())
        self.assertEqual(self.store.list_candidates()["total"], 2)
        self.assertEqual(self.store.get_report(rid)["trust"], "unattested-import")
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 3)

    def test_current_matches_recomputed(self):
        self.import_report()
        self.assertEqual(self.store.get_candidate(CID)["candidate"]["matches"]["source_site_ids"], [])
        self.save()
        self.assertEqual(self.store.get_candidate(CID)["candidate"]["matches"]["source_site_ids"], ["research-a", "research-b"])

    def test_cross_report_url_conflict(self):
        self.import_report()
        self.store.import_report(import_urls(load_json(URLS), self.snapshot))
        view = self.store.get_candidate(CID)
        conflict = next(c for c in view["current_url_conflicts"] if c["url"] == "https://example.com/a/")
        self.assertEqual(len(conflict["candidate_ids"]), 3)
        self.assertEqual(self.store.list_candidates(limit=1)["total"], 4)

    def test_decision_does_not_register_or_authorize(self):
        rid = self.import_report()
        result = self.review(rid, disposition="approve-registration")
        self.assertFalse(result["grants_authority"])
        self.assertFalse(result["registry_mutated"])
        self.assertIsNone(self.store.get_snapshot())
        self.assertEqual(self.store.get_candidate(CID)["review_status"], "approve-registration")

    def test_link_requires_existing_canonical_site(self):
        rid = self.import_report()
        with self.assertRaisesRegex(StoreError, "existing canonical"):
            self.review(rid, disposition="link-existing", site_id="research-a")
        self.save()
        with self.assertRaisesRegex(StoreError, "existing canonical"):
            self.review(rid, disposition="link-existing", site_id="old-a", expected_revision=1)
        self.review(rid, disposition="link-existing", site_id="research-a", expected_revision=1)
        self.assertEqual(self.store.get_candidate(CID)["decision"]["site_id"], "research-a")
        self.assertEqual(len(self.store.history()), 1)

    def test_decision_compare_and_swap(self):
        rid = self.import_report()
        first = self.review(rid)
        with self.assertRaisesRegex(StoreError, "stale decision"):
            self.review(rid, disposition="reject")
        second = self.review(rid, disposition="reject", expected_previous=first["decision_id"])
        self.assertEqual([d["decision_id"] for d in self.store.decision_history(CID)],
                         [second["decision_id"], first["decision_id"]])

    def test_new_observation_requires_new_review(self):
        rid = self.import_report()
        self.review(rid)
        self.capture["recorded_at"] = AT
        newer = self.import_report()
        self.assertNotEqual(newer, rid)
        self.assertEqual(self.store.get_candidate(CID)["review_status"], "needs-review")
        with self.assertRaisesRegex(StoreError, "stale or unknown"):
            self.review(rid)
        self.assertEqual(len(self.store.candidate_history(CID)), 2)

    def test_late_old_report_does_not_replace_newer(self):
        self.capture["recorded_at"] = LATER
        newest = self.import_report()
        self.capture["recorded_at"] = AT
        self.import_report()
        self.assertEqual(self.store.get_candidate(CID)["report_id"], newest)

    def test_decision_revision_stale_after_snapshot_change(self):
        rid = self.import_report()
        self.save()
        self.review(rid, expected_revision=1)
        self.snapshot["as_of"] = AT
        self.save(1)
        self.assertTrue(self.store.get_candidate(CID)["decision_registry_stale"])
        with self.assertRaisesRegex(StoreError, "stale registry"):
            self.review(rid, expected_revision=1)

    def test_decision_predates_evidence(self):
        rid = self.import_report()
        with self.assertRaisesRegex(StoreError, "predates"):
            self.review(rid, recorded_at="2026-12-14T00:00:00Z")

    def test_database_inside_checkout_forbidden(self):
        with self.assertRaisesRegex(StoreError, "outside the source"):
            AssetStore(ROOT / "forbidden-k04.sqlite3", create=True)

    def test_uninitialized_and_unknown_version(self):
        with self.assertRaisesRegex(StoreError, "not initialized"):
            AssetStore(Path(self.tmp.name) / "absent.sqlite3")
        self.store.conn.execute("PRAGMA user_version=99")
        with self.assertRaisesRegex(StoreError, "unsupported"):
            AssetStore(self.path)

    @unittest.skipUnless(os.name == "posix", "POSIX permission check")
    def test_private_directory_permissions(self):
        target = Path(self.tmp.name) / "shared"
        target.mkdir(mode=0o755)
        target.chmod(0o755)
        with self.assertRaisesRegex(StoreError, "owner-only"):
            AssetStore(target / "db.sqlite3", create=True)

    def test_foreign_sqlite_rejected(self):
        path = Path(self.tmp.name) / "other.sqlite3"
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE other(value TEXT)")
        if os.name == "posix":
            path.chmod(0o600)
        with self.assertRaisesRegex(StoreError, "unrecognized nonempty"):
            AssetStore(path, create=True)

    def test_query_limit(self):
        for limit in (0, 501, True):
            with self.subTest(limit=limit), self.assertRaises(StoreError):
                self.store.list_sites(limit=limit)

    def test_cli(self):
        commands = [
            ["save", str(REGISTRY), "--expected-revision", "0", "--actor", "operator-test"],
            ["stats"], ["site", "old-a"],
        ]
        for command in commands:
            with self.subTest(command=command):
                proc = subprocess.run([sys.executable, "-m", "core.storage.ledger", "--db", str(self.path), *command],
                                      cwd=ROOT, capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["revision"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
