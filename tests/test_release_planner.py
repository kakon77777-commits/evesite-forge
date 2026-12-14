from copy import deepcopy
import json
import os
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
from core.release import planner as r

AT = "2026-12-15T01:00:00Z"
KEY = b"synthetic-test-key-not-for-production" * 2


class ReleasePlanning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "source"
        shutil.copytree(ROOT / "examples/forge/product", self.source)
        self.store_dir = self.base / "store"
        self.store_dir.mkdir(mode=0o700)
        self.store = p.PreviewStore(self.store_dir, create=True)
        self.addCleanup(self.store.db.close)
        self.manifest = load_json(self.source / "manifest.json")
        self.policy = load_json(ROOT / "examples/release/synthetic-policy.json")
        self.target = self.policy["targets"][0]
        self.configure_manifest()

    def configure_manifest(self):
        self.manifest["governance"]["policy_id"] = self.policy["policy_id"]
        self.manifest["deployment"] = {k: self.target[k] for k in
                                       ("provider", "strategy", "target_id", "mount_path")}
        self.manifest["release"]["request"] = "preview"

    def build(self, generation=0):
        result = self.store.build(self.manifest, self.source, "static", expected_generation=generation)
        return {"schema_version": r.REQUEST, "site_id": self.manifest["site_id"],
                "target_id": self.target["target_id"], "build_id": result["build_id"],
                "expected_generation": result["generation"]}

    def plan(self, request=None):
        return r.plan(self.store, self.manifest, self.policy, request or self.build())

    def approval(self, plan, **kwargs):
        options = dict(expected_plan_id=plan["plan_id"], key=KEY, actor_ref="test-operator",
                       ttl_seconds=600, now=AT)
        options.update(kwargs)
        return r.approve(plan, **options)

    def test_plan_exact_artifact_and_hold(self):
        req = self.build()
        plan = self.plan(req)
        current = self.store.current(req["site_id"])
        self.assertEqual(plan["artifact_sha256"], current["receipt"]["artifact_sha256"])
        self.assertEqual(plan["request"], req)
        self.assertEqual(plan["plan_id"], r.plan_digest(plan))
        self.assertFalse(plan["execution_authorized"])
        self.assertFalse(plan["deployed"])
        self.assertIn("source-pin-not-attested", plan["blockers"])

    def test_plan_repeat_deterministic(self):
        req = self.build()
        self.assertEqual(self.plan(req), self.plan(req))

    def test_signed_approval_remains_hold(self):
        plan = self.plan()
        result = r.evaluate(plan, self.approval(plan), KEY, now=AT)
        self.assertTrue(result["local_plan_review_verified"])
        self.assertEqual(result["status"], "hold")
        self.assertFalse(result["execution_authorized"])
        self.assertFalse(result["deployed"])
        self.assertEqual(result["external_requests"], 0)

    def test_missing_approval(self):
        result = r.evaluate(self.plan())
        self.assertIn("local-plan-approval-missing", result["blockers"])
        self.assertFalse(result["local_plan_review_verified"])

    def test_approval_wrong_key(self):
        plan = self.plan()
        with self.assertRaisesRegex(r.ReleaseError, "authentication failed"):
            r.verify_approval(plan, self.approval(plan), b"x" * 32, now=AT)

    def test_approval_tamper(self):
        plan = self.plan()
        approved = self.approval(plan)
        approved["actor_ref"] = "other-actor"
        with self.assertRaisesRegex(r.ReleaseError, "authentication failed"):
            r.verify_approval(plan, approved, KEY, now=AT)

    def test_expiry_and_future(self):
        plan = self.plan()
        approval = self.approval(plan)
        for now in ("2026-12-15T01:10:00Z", "2026-12-15T00:59:59Z"):
            with self.subTest(now=now), self.assertRaisesRegex(r.ReleaseError, "expired or not yet"):
                r.verify_approval(plan, approval, KEY, now=now)

    def test_ttl_bounds_and_exact_review(self):
        plan = self.plan()
        for ttl in (0, 86401, True):
            with self.subTest(ttl=ttl), self.assertRaisesRegex(r.ReleaseError, "TTL"):
                self.approval(plan, ttl_seconds=ttl)
        with self.assertRaisesRegex(r.ReleaseError, "plan changed"):
            self.approval(plan, expected_plan_id="f" * 64)

    def test_plan_tamper(self):
        plan = self.plan()
        plan["artifact_sha256"] = "f" * 64
        with self.assertRaisesRegex(r.ReleaseError, "digest mismatch"):
            r.plan_digest(plan)

    def test_policy_destination_change_invalidates_approval(self):
        request = self.build()
        plan = self.plan(request)
        approved = self.approval(plan)
        self.target["destination"]["repository"] = "example-org/other-pages"
        updated = self.plan(request)
        self.assertNotEqual(plan["plan_id"], updated["plan_id"])
        with self.assertRaisesRegex(r.ReleaseError, "approval plan mismatch"):
            r.verify_approval(updated, approved, KEY, now=AT)

    def test_new_build_invalidates_previous_request_and_approval(self):
        old_req = self.build()
        old_plan = self.plan(old_req)
        approved = self.approval(old_plan)
        site = self.source / "source/site.json"
        value = load_json(site)
        value["pages"][0]["summary"] = "Changed"
        site.write_text(json.dumps(value), encoding="utf-8")
        new_req = self.build(1)
        with self.assertRaisesRegex(r.ReleaseError, "stale preview"):
            self.plan(old_req)
        with self.assertRaisesRegex(r.ReleaseError, "approval plan mismatch"):
            r.verify_approval(self.plan(new_req), approved, KEY, now=AT)

    def test_stale_generation_rejected(self):
        req = self.build()
        req["expected_generation"] += 1
        with self.assertRaisesRegex(r.ReleaseError, "stale preview"):
            self.plan(req)

    def test_manifest_drift_rejected(self):
        req = self.build()
        self.manifest["title"] = "Different manifest"
        with self.assertRaisesRegex(r.ReleaseError, "manifest does not match"):
            self.plan(req)

    def test_corrupt_artifact_blocks_plan(self):
        req = self.build()
        path = self.store_dir / "objects" / req["build_id"] / "index.html"
        path.write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(p.PipelineError, "integrity mismatch"):
            self.plan(req)

    def test_outside_target_scope(self):
        req = self.build()
        self.target["allowed_site_ids"] = ["other-site"]
        with self.assertRaisesRegex(r.ReleaseError, "outside policy"):
            self.plan(req)

    def test_manifest_target_mismatch(self):
        req = self.build()
        self.target["target_id"] = "other-target"
        req["target_id"] = "other-target"
        with self.assertRaisesRegex(r.ReleaseError, "target mismatch"):
            self.plan(req)

    def test_policy_id_mismatch(self):
        req = self.build()
        self.policy["policy_id"] = "other-policy"
        with self.assertRaisesRegex(r.ReleaseError, "policy mismatch"):
            self.plan(req)

    def test_nonpublic_production_rejected(self):
        self.manifest["classification"]["audience"] = "internal"
        req = self.build()
        with self.assertRaisesRegex(r.ReleaseError, "audience must be public"):
            self.plan(req)

    def test_unknown_source_visibility_rejected(self):
        self.manifest["source"]["visibility"] = "unknown"
        req = self.build()
        with self.assertRaisesRegex(r.ReleaseError, "visibility unknown"):
            self.plan(req)

    def test_subpath_shared_root_hold(self):
        self.target.update(strategy="subpath", scope="shared-root", mount_path="sites/product")
        self.target["allowed_site_ids"].append("other-site")
        self.configure_manifest()
        plan = self.plan()
        self.assertIn("complete-shared-root-composition-not-implemented", plan["blockers"])
        self.assertFalse(r.evaluate(plan, self.approval(plan), KEY, now=AT)["execution_authorized"])

    def test_subpath_cannot_claim_dedicated_root(self):
        self.target.update(strategy="subpath", mount_path="sites/product")
        with self.assertRaisesRegex(r.ReleaseError, "shared-root"):
            r.normalize_policy(self.policy)

    def test_duplicate_destination_rejected(self):
        duplicate = deepcopy(self.target)
        duplicate["target_id"] = "other-target"
        duplicate["environment"] = "preview"
        self.policy["targets"].append(duplicate)
        with self.assertRaisesRegex(r.ReleaseError, "duplicate provider destination"):
            r.normalize_policy(self.policy)

    def test_dedicated_root_requires_one_site(self):
        self.target["allowed_site_ids"].append("other-site")
        with self.assertRaisesRegex(r.ReleaseError, "exactly one site"):
            r.normalize_policy(self.policy)

    def test_unknown_provider_and_credentials_rejected(self):
        self.target["provider"] = "shell"
        with self.assertRaisesRegex(r.ReleaseError, "unsupported provider"):
            r.normalize_policy(self.policy)
        self.target["provider"] = "github-pages"
        self.target["destination"]["token"] = "synthetic"
        with self.assertRaisesRegex(r.ReleaseError, "unknown fields"):
            r.normalize_policy(self.policy)

    def test_cloudflare_dry_run(self):
        self.target.update(provider="cloudflare-pages", environment="preview",
                           destination={"account_ref": "synthetic-account", "project": "synthetic-project"})
        self.configure_manifest()
        plan = self.plan()
        self.assertIn("provider-private-preview-access-unverified", plan["blockers"])
        self.assertEqual(plan["adapter"]["provider"], "cloudflare-pages")

    def test_local_preview_plan(self):
        self.target.update(provider="local", strategy="local", environment="preview",
                           destination={"directory_id": "synthetic-private-preview"})
        self.configure_manifest()
        plan = self.plan()
        self.assertEqual(plan["adapter"]["provider"], "local")
        self.assertEqual(plan["adapter"]["external_requests"], 0)
        self.assertFalse(plan["execution_authorized"])

    def test_local_production_forbidden(self):
        self.target.update(provider="local", strategy="local",
                           destination={"directory_id": "synthetic"})
        with self.assertRaisesRegex(r.ReleaseError, "preview only"):
            r.normalize_policy(self.policy)

    def test_unknown_request_fields(self):
        req = self.build()
        req["force"] = True
        with self.assertRaisesRegex(r.ReleaseError, "unknown fields"):
            self.plan(req)

    def test_key_outside_checkout(self):
        with self.assertRaises(ValueError):
            r.load_key(ROOT / "example-key")

    def test_private_key_read(self):
        path = self.base / "key"
        path.write_bytes(KEY)
        if os.name == "posix":
            path.chmod(0o600)
        self.assertEqual(r.load_key(path), KEY)

    @unittest.skipUnless(os.name == "posix", "POSIX permission check")
    def test_public_key_permissions_rejected(self):
        path = self.base / "key"
        path.write_bytes(KEY)
        path.chmod(0o644)
        with self.assertRaisesRegex(r.ReleaseError, "owner-only"):
            r.load_key(path)

    def test_cli_plan_approve_check(self):
        request = self.build()
        expected = self.plan(request)
        files = {}
        for name, value in (("manifest", self.manifest), ("policy", self.policy), ("request", request)):
            files[name] = self.base / (name + ".json")
            files[name].write_text(json.dumps(value), encoding="utf-8")
        key = self.base / "key"
        key.write_bytes(KEY)
        if os.name == "posix":
            key.chmod(0o600)
        approval_file = self.base / "approval.json"

        def run(action, extra=()):
            command = [sys.executable, "-m", "core.release.planner", action, "--store", str(self.store_dir)]
            for name, file in files.items():
                command.extend(("--" + name, str(file)))
            process = subprocess.run(command + list(extra), cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(process.returncode, 0, process.stderr)
            return json.loads(process.stdout)

        self.assertEqual(run("plan")["plan_id"], expected["plan_id"])
        approval_file.write_text(json.dumps(run("approve", ("--expected-plan-id", expected["plan_id"],
            "--key-file", str(key), "--actor", "test-operator", "--ttl-seconds", "600"))), encoding="utf-8")
        result = run("check", ("--approval", str(approval_file), "--key-file", str(key)))
        self.assertTrue(result["local_plan_review_verified"])
        self.assertFalse(result["execution_authorized"])

    def test_legacy_pages_workflow_has_no_publish_path(self):
        workflow = (ROOT / ".github/workflows/deploy-pages.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        for forbidden in ("push:", "pull_request_target:", "pages: write", "contents: write",
                          "id-token: write", "actions/deploy-pages@", "git push", "upload-pages-artifact"):
            self.assertNotIn(forbidden, workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("ref: ${{ github.sha }}", workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
