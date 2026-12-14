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
from core.forge import pipeline as p
from core.manifest.contract import load_json
from core.release import planner as r, ledger as l

AT = "2026-12-15T01:00:00Z"
LATER = "2026-12-15T02:00:00Z"


class ReleaseHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "source"
        shutil.copytree(ROOT / "examples/forge/product", self.source)
        self.preview_dir = self.base / "previews"
        self.preview_dir.mkdir(mode=0o700)
        self.previews = p.PreviewStore(self.preview_dir, create=True)
        self.addCleanup(self.previews.db.close)
        self.db_path = self.base / "release.sqlite3"
        self.ledger = l.ReleaseLedger(self.db_path, create=True)
        self.addCleanup(self.ledger.close)
        self.manifest = load_json(self.source / "manifest.json")
        self.policy = load_json(ROOT / "examples/release/synthetic-policy.json")
        self.target = self.policy["targets"][0]
        self.configure()

    def configure(self):
        self.manifest["governance"]["policy_id"] = self.policy["policy_id"]
        self.manifest["deployment"] = {k: self.target[k] for k in
                                       ("provider", "strategy", "target_id", "mount_path")}
        self.manifest["release"]["request"] = "preview"

    def build(self, generation=0):
        result = self.previews.build(self.manifest, self.source, "static", expected_generation=generation)
        return {"schema_version": r.REQUEST, "site_id": self.manifest["site_id"],
                "target_id": self.target["target_id"], "expected_generation": result["generation"],
                "build_id": result["build_id"]}

    def register(self, req):
        return self.ledger.register(self.previews, self.manifest, self.policy, req,
                                    actor_ref="test-operator", recorded_at=AT)

    def update(self):
        path = self.source / "source/site.json"
        obj = load_json(path)
        obj["pages"][0]["summary"] = "Updated version."
        path.write_text(json.dumps(obj), encoding="utf-8")

    def rehearse(self, rec, generation):
        return self.ledger.rehearse_release(self.previews, self.policy, rec["release_id"],
            expected_generation=generation, actor_ref="test-operator", recorded_at=AT)

    def pair(self):
        first = self.register(self.build())
        self.rehearse(first, 0)
        self.update()
        second = self.register(self.build(1))
        self.rehearse(second, 1)
        return first, second

    def claim(self, rec, **kwargs):
        plan = rec["plan"]
        value = {"schema_version": l.CLAIM, "release_id": rec["release_id"], "plan_id": plan["plan_id"],
                 "site_id": rec["site_id"], "target_id": plan["target"]["target_id"],
                 "provider": plan["target"]["provider"], "provider_deployment_id": "synthetic-attempt-1",
                 "artifact_sha256": plan["artifact_sha256"], "outcome": "succeeded",
                 "observed_at": AT, "endpoint": "https://EXAMPLE.COM:443/"}
        value.update(kwargs)
        return value

    def rollback(self, first, second, expected_generation=2):
        return self.ledger.rollback_plan(self.previews, self.policy, second["channel_id"],
            first["release_id"], expected_generation=expected_generation)

    def apply(self, first, second, plan, **kwargs):
        options = dict(expected_generation=2, expected_plan_id=plan["rollback_plan_id"],
                       actor_ref="test-operator", recorded_at=LATER)
        options.update(kwargs)
        return self.ledger.rehearse_rollback(self.previews, self.policy, second["channel_id"],
                                             first["release_id"], **options)

    def test_register_exact_version_and_hold(self):
        req = self.build()
        rec = self.register(req)
        self.assertEqual(rec["version"], 1)
        self.assertEqual(rec["plan"]["request"], req)
        self.assertEqual(rec["release_id"], l.release_identity(rec["plan"]))
        self.assertEqual(rec["status"], "planned-hold")
        self.assertIsNone(rec["verified_deployed"])
        self.assertFalse(rec["execution_authorized"])
        self.assertIsNone(self.ledger.status(rec["channel_id"])["rehearsal_head"])

    def test_register_idempotent(self):
        req = self.build()
        first, second = self.register(req), self.register(req)
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["release_id"], second["release_id"])
        self.assertEqual(len(self.ledger.list_releases()), 1)

    def test_new_build_new_release_version(self):
        one, two = self.pair()
        self.assertEqual(one["channel_id"], two["channel_id"])
        self.assertNotEqual(one["release_id"], two["release_id"])
        self.assertEqual((one["version"], two["version"]), (1, 2))
        self.assertEqual([x["version"] for x in self.ledger.list_releases(channel_id=one["channel_id"])], [2, 1])

    def test_stale_plan_registration(self):
        req = self.build()
        self.update()
        self.build(1)
        with self.assertRaisesRegex(r.ReleaseError, "stale preview"):
            self.register(req)
        self.assertEqual(self.ledger.list_releases(), [])

    def test_historical_preview_accessor(self):
        one, two = self.pair()
        historical = self.previews.get_generation(one["site_id"], 1)
        self.assertEqual(historical["build_id"], one["plan"]["request"]["build_id"])
        self.assertEqual(self.previews.current(one["site_id"])["build_id"], two["plan"]["request"]["build_id"])
        with self.assertRaisesRegex(p.PipelineError, "unknown historical"):
            self.previews.get_generation(one["site_id"], 999)

    def test_persistent_history(self):
        first, second = self.pair()
        with l.ReleaseLedger(self.db_path) as other:
            self.assertEqual(other.get_release(first["release_id"])["version"], 1)
            self.assertEqual(other.status(second["channel_id"])["rehearsal_head"]["release_id"], second["release_id"])
            self.assertEqual(len(other.rehearsal_history(second["channel_id"])), 2)

    def test_policy_destination_changes_channel(self):
        req = self.build()
        first = self.register(req)
        self.target["destination"]["repository"] = "example-org/different-pages"
        second = self.register(req)
        self.assertNotEqual(first["channel_id"], second["channel_id"])
        self.assertEqual(second["version"], 1)

    def test_claim_success_is_unattested(self):
        rec = self.register(self.build())
        result = self.ledger.import_receipt(self.claim(rec))
        self.assertEqual(result["trust"], "unattested-provider-claim")
        self.assertIsNone(result["verified_deployed"])
        self.assertFalse(result["changes_production_pointer"])
        self.assertIsNone(self.ledger.status(rec["channel_id"])["verified_production_release"])
        self.assertIsNone(self.ledger.status(rec["channel_id"])["rehearsal_head"])
        self.assertEqual(self.ledger.get_release(rec["release_id"])["status"], "planned-hold")
        self.assertEqual(self.ledger.list_receipts(rec["release_id"])[0]["claim"]["endpoint"], "https://example.com/")

    def test_receipt_canonical_idempotence(self):
        rec = self.register(self.build())
        first = self.ledger.import_receipt(self.claim(rec))
        second = self.ledger.import_receipt(self.claim(rec, endpoint="https://example.com/"))
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["receipt_id"], second["receipt_id"])
        self.assertEqual(len(self.ledger.list_receipts(rec["release_id"])), 1)

    def test_receipt_binding_rejected(self):
        rec = self.register(self.build())
        for key, value in (("artifact_sha256", "f"*64), ("provider", "cloudflare-pages"),
                           ("target_id", "different"), ("site_id", "different"), ("plan_id", "b"*64)):
            with self.subTest(key=key), self.assertRaisesRegex(l.LedgerError, "binding mismatch"):
                self.ledger.import_receipt(self.claim(rec, **{key: value}))
        self.assertEqual(self.ledger.list_receipts(rec["release_id"]), [])

    def test_receipt_unknown_authority_fields_rejected(self):
        rec = self.register(self.build())
        value = self.claim(rec)
        value["verified"] = True
        with self.assertRaisesRegex(r.ReleaseError, "unknown fields"):
            self.ledger.import_receipt(value)

    def test_receipt_conflicting_same_observation(self):
        rec = self.register(self.build())
        self.ledger.import_receipt(self.claim(rec))
        with self.assertRaisesRegex(l.LedgerError, "conflicting receipt"):
            self.ledger.import_receipt(self.claim(rec, outcome="failed"))
        self.assertEqual(len(self.ledger.list_receipts(rec["release_id"])), 1)

    def test_receipt_attempt_multiple_observations(self):
        rec = self.register(self.build())
        pending = self.ledger.import_receipt(self.claim(rec, outcome="pending"))
        later = self.ledger.import_receipt(self.claim(rec, observed_at=LATER))
        self.assertEqual(pending["attempt_id"], later["attempt_id"])
        claims = self.ledger.list_receipts(rec["release_id"])
        self.assertEqual([x["claim"]["outcome"] for x in claims], ["succeeded", "pending"])

    def test_provider_attempt_cannot_bind_two_releases(self):
        one, two = self.pair()
        self.ledger.import_receipt(self.claim(one))
        with self.assertRaisesRegex(l.LedgerError, "already bound"):
            self.ledger.import_receipt(self.claim(two, observed_at=LATER))
        self.assertEqual(self.ledger.list_receipts(two["release_id"]), [])

    def test_receipt_unsafe_endpoint_rejected(self):
        rec = self.register(self.build())
        with self.assertRaises(ValueError):
            self.ledger.import_receipt(self.claim(rec, endpoint="https://user:secret@example.com/?key=secret"))
        self.assertEqual(self.ledger.list_receipts(rec["release_id"]), [])

    def test_local_provider_cannot_import_external_receipt(self):
        self.target.update(provider="local", strategy="local", environment="preview",
                           destination={"directory_id": "synthetic-private"})
        self.configure()
        rec = self.register(self.build())
        with self.assertRaisesRegex(l.LedgerError, "external provider"):
            self.ledger.import_receipt(self.claim(rec))

    def test_rehearsal_only_no_production(self):
        rec = self.register(self.build())
        event = self.rehearse(rec, 0)
        self.assertTrue(event["rehearsal_only"])
        self.assertFalse(event["deployed"])
        self.assertFalse(event["execution_authorized"])
        self.assertEqual(event["generation"], 1)
        self.assertIsNone(self.ledger.status(rec["channel_id"])["verified_production_release"])

    def test_rehearse_stale_preview_rejected(self):
        first = self.register(self.build())
        self.update()
        self.build(1)
        with self.assertRaisesRegex(l.LedgerError, "preview version changed"):
            self.rehearse(first, 0)

    def test_rehearsal_cas_across_connections(self):
        rec = self.register(self.build())
        self.rehearse(rec, 0)
        with l.ReleaseLedger(self.db_path) as other, self.assertRaisesRegex(l.LedgerError, "stale rehearsal"):
            other.rehearse_release(self.previews, self.policy, rec["release_id"],
                expected_generation=0, actor_ref="other", recorded_at=AT)
        self.assertEqual(len(self.ledger.rehearsal_history(rec["channel_id"])), 1)

    def test_rollback_exact_old_bytes_and_separate_preview_head(self):
        first, second = self.pair()
        plan = self.rollback(first, second)
        self.assertEqual(plan["artifact_sha256"], first["plan"]["artifact_sha256"])
        self.assertEqual(plan["from_build_id"], second["plan"]["request"]["build_id"])
        self.assertEqual(plan["to_build_id"], first["plan"]["request"]["build_id"])
        self.assertFalse(plan["execution_authorized"])
        event = self.apply(first, second, plan)
        self.assertEqual(event["generation"], 3)
        self.assertEqual(event["release_id"], first["release_id"])
        self.assertEqual(event["kind"], "rollback-rehearsal")
        self.assertEqual(self.previews.current(first["site_id"])["generation"], 2)
        self.assertIsNone(self.ledger.status(first["channel_id"])["verified_production_release"])
        history = self.ledger.rehearsal_history(first["channel_id"])
        self.assertEqual([x["generation"] for x in history], [3, 2, 1])
        self.assertEqual(history[0]["rollback_plan_id"], plan["rollback_plan_id"])

    def test_rollback_plan_is_deterministic(self):
        first, second = self.pair()
        self.assertEqual(self.rollback(first, second), self.rollback(first, second))

    def test_rollback_wrong_plan_does_not_move_head(self):
        first, second = self.pair()
        plan = self.rollback(first, second)
        with self.assertRaisesRegex(l.LedgerError, "plan changed"):
            self.apply(first, second, plan, expected_plan_id="f"*64)
        self.assertEqual(self.ledger.status(first["channel_id"])["rehearsal_head"]["generation"], 2)

    def test_rollback_stale_plan_rejected(self):
        first, second = self.pair()
        plan = self.rollback(first, second)
        self.apply(first, second, plan)
        with self.assertRaisesRegex(l.LedgerError, "stale rehearsal"):
            self.apply(first, second, plan)
        self.assertEqual(len(self.ledger.rehearsal_history(first["channel_id"])), 3)

    def test_rollback_needs_previous_rehearsal(self):
        first = self.register(self.build())
        self.update()
        second = self.register(self.build(1))
        self.rehearse(second, 0)
        with self.assertRaisesRegex(l.LedgerError, "no prior rehearsal"):
            self.rollback(first, second, expected_generation=1)

    def test_rollback_cross_channel_rejected(self):
        first = self.register(self.build())
        self.rehearse(first, 0)
        self.target["destination"]["repository"] = "example-org/different-pages"
        second = self.register(self.build(1))
        self.rehearse(second, 0)
        with self.assertRaisesRegex(l.LedgerError, "channel mismatch"):
            self.rollback(first, second, expected_generation=1)

    def test_policy_drift_blocks_rollback(self):
        first, second = self.pair()
        self.target["destination"]["repository"] = "example-org/different-pages"
        with self.assertRaisesRegex(l.LedgerError, "policy changed"):
            self.rollback(first, second)

    def test_corrupt_historical_artifact_blocks_rollback(self):
        first, second = self.pair()
        bid = first["plan"]["request"]["build_id"]
        (self.preview_dir / "objects" / bid / "index.html").write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(p.PipelineError, "integrity mismatch"):
            self.rollback(first, second)
        self.assertEqual(self.ledger.status(first["channel_id"])["rehearsal_head"]["generation"], 2)

    def test_deleted_historical_artifact_blocks_rollback(self):
        first, second = self.pair()
        bid = first["plan"]["request"]["build_id"]
        shutil.rmtree(self.preview_dir / "objects" / bid)
        with self.assertRaisesRegex(p.PipelineError, "missing or unsafe"):
            self.rollback(first, second)

    def test_event_time_regression(self):
        first, second = self.pair()
        plan = self.rollback(first, second)
        with self.assertRaisesRegex(l.LedgerError, "predates release"):
            self.apply(first, second, plan, recorded_at="2026-12-14T00:00:00Z")
        self.assertEqual(len(self.ledger.rehearsal_history(first["channel_id"])), 2)

    def test_database_guard_and_foreign_database(self):
        with self.assertRaisesRegex(ValueError, "outside the source"):
            l.ReleaseLedger(ROOT / "forbidden-release.sqlite3", create=True)
        with self.assertRaisesRegex(l.LedgerError, "unsupported release"):
            l.ReleaseLedger(self.preview_dir / "previews.sqlite3")

    def test_record_tamper_detected(self):
        rec = self.register(self.build())
        plan = deepcopy(rec["plan"])
        plan["artifact_sha256"] = "f"*64
        self.ledger.db.execute("UPDATE releases SET body=? WHERE release_id=?",
                               (json.dumps(plan), rec["release_id"]))
        with self.assertRaisesRegex(r.ReleaseError, "plan digest mismatch"):
            self.ledger.get_release(rec["release_id"])

    def test_cli_status_history_and_registration(self):
        req = self.build()
        args = {}
        for name, value in (("manifest", self.manifest), ("policy", self.policy), ("request", req)):
            path = self.base / (name + ".json")
            path.write_text(json.dumps(value), encoding="utf-8")
            args[name] = path

        def run(action, *extra):
            proc = subprocess.run([sys.executable, "-m", "core.release.ledger", "--db",
                str(self.db_path), action, *map(str, extra)], cwd=ROOT,
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

        rec = run("register", "--store", self.preview_dir, "--manifest", args["manifest"],
                  "--policy", args["policy"], "--request", args["request"], "--actor", "test-operator")
        self.assertEqual(rec["version"], 1)
        self.assertEqual(run("release", rec["release_id"])["release_id"], rec["release_id"])
        self.assertEqual(run("history", rec["channel_id"]), [])
        self.assertIsNone(run("status", rec["channel_id"])["verified_production_release"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
