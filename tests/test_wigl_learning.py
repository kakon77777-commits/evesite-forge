"""WIGL-09 cross-site synthetic policy lifecycle regression."""
import copy
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import learning
from core.infrastructure_governance.baseline import digest
from core.registry.model import normalize

ROOT=Path(__file__).resolve().parents[1]
REG=json.loads((ROOT/"examples/registry/synthetic-registry.json").read_text())

def scenario():
    policy={"metric":"lcp_p75","unit":"milliseconds","min_samples":100,
            "min_improvement":10,"max_error_increase":0,"max_age_seconds":86400}
    proposal={"proposal_id":"candidate-1","source_site":"research-a","target_site":"research-b",
              "rule_ref":"cache-rule-a","cohort_ref":"mobile-route-a",
              "registry_sha256":digest(normalize(REG)),"policy_sha256":digest(policy),
              "baseline_sha256":"a"*64,"candidate_sha256":"b"*64,
              "created_at":"2026-12-19T00:00:00Z","expires_at":"2026-12-20T00:00:00Z"}
    measure={"sample_count":100,"baseline_value":200,"candidate_value":170,
             "baseline_errors":1,"candidate_errors":1,"cohort_ref":"mobile-route-a",
             "metric":"lcp_p75","unit":"milliseconds","complete":True}
    receipts=[]
    for i,(stage,payload) in enumerate([
        ("source",measure),("synthetic",measure),("canary",measure),
        ("review",{"accepted":True}),("approval",{"accepted":True,"scope":"offline-rehearsal"}),
        ("rollback",{"restored_sha256":"a"*64,"started_sha256":"b"*64,"verified":True})
    ]):
        receipts.append({"receipt_ref":f"receipt-{i}","stage":stage,"actor_ref":f"actor-{i}",
                         "site_id":"research-a" if i==0 else "research-b",
                         "recorded_at":f"2026-12-19T00:0{i+1}:00Z","mode":"synthetic",
                         "payload":copy.deepcopy(payload)})
    case={"policy":policy,"proposal":proposal,"receipts":receipts,"as_of":"2026-12-19T01:00:00Z"}
    return rebind(case)

def rebind(case):
    prior=digest(case["proposal"])
    for r in case["receipts"]:
        r["proposal_sha256"]=digest(case["proposal"])
        r["previous_sha256"]=prior
        prior=digest(r)
    return case

def audit(case=None,registry=REG):
    return learning.evaluate(registry=registry,**(scenario() if case is None else case))

class LearningTests(unittest.TestCase):
    def test_complete(self):
        r=audit()
        self.assertEqual(r["state"],"rollback-rehearsed")
        self.assertEqual(r["verified_stages"],6)
        self.assertFalse(r["external_execution_authorized"])
        self.assertFalse(r["production_enabled"])

    def test_every_prefix(self):
        expected=["proposed","source-supported","synthetic-passed","canary-simulated","reviewed","offline-approved","rollback-rehearsed"]
        for n,state in enumerate(expected):
            c=scenario();c["receipts"]=c["receipts"][:n]
            self.assertEqual(audit(c)["state"],state)

    def test_bad_measure(self):
        for stage in range(3):
            for patch in ({"sample_count":99},{"candidate_value":195},{"candidate_errors":2},{"complete":False}):
                c=scenario();c["receipts"]=c["receipts"][:stage+1];c["receipts"][-1]["payload"].update(patch)
                self.assertEqual(audit(rebind(c))["state"],"blocked")

    def test_no_advancement_after_failure(self):
        c=scenario();c["receipts"][1]["payload"]["candidate_value"]=300
        with self.assertRaises(ValueError):audit(rebind(c))

    def test_no_skips_or_reordering(self):
        for index in (0,2,3,4):
            c=scenario();del c["receipts"][index]
            with self.assertRaises(ValueError):audit(rebind(c))

    def test_tampered_chain(self):
        c=scenario();c["receipts"][0]["payload"]["candidate_value"]=171
        with self.assertRaises(ValueError):audit(c)

    def test_wrong_binding(self):
        c=scenario();c["receipts"][0]["proposal_sha256"]="f"*64
        with self.assertRaises(ValueError):audit(c)

    def test_scope_exact(self):
        for field,value in (("site_id","research-a"),("mode","production"),("actor_ref","actor-2")):
            c=scenario();c["receipts"][3][field]=value
            with self.assertRaises(ValueError):audit(rebind(c))

    def test_policy_changed(self):
        c=scenario();c["policy"]["min_samples"]=1
        with self.assertRaises(ValueError):audit(c)

    def test_registry_changed(self):
        registry=copy.deepcopy(REG);registry["as_of"]="2026-12-16T00:00:00Z"
        with self.assertRaises(ValueError):audit(registry=registry)

    def test_cross_site_compat(self):
        for site in ("old-a","research-a","product-c","unknown"):
            c=scenario();c["proposal"]["target_site"]=site
            with self.assertRaises(ValueError):audit(rebind(c))

    def test_cohort_metric_units(self):
        for patch in ({"cohort_ref":"other"},{"metric":"fcp_p75"},{"unit":"count"}):
            c=scenario();c["receipts"][0]["payload"].update(patch)
            with self.assertRaises(ValueError):audit(rebind(c))

    def test_receipt_time(self):
        for time in ("2026-12-19T00:01:00Z","2026-12-20T00:00:00Z"):
            c=scenario();c["receipts"][1]["recorded_at"]=time
            with self.assertRaises(ValueError):audit(rebind(c))

    def test_expired_candidate(self):
        c=scenario();c["as_of"]="2026-12-20T00:00:00Z"
        self.assertEqual(audit(c)["state"],"expired")

    def test_review_declined(self):
        c=scenario();c["receipts"]=c["receipts"][:4];c["receipts"][-1]["payload"]["accepted"]=False
        self.assertEqual(audit(rebind(c))["state"],"blocked")

    def test_approval_scope(self):
        c=scenario();c["receipts"][4]["payload"]["scope"]="production"
        with self.assertRaises(ValueError):audit(rebind(c))

    def test_rollback_mismatch(self):
        for patch in ({"restored_sha256":"c"*64},{"started_sha256":"c"*64},{"verified":False}):
            c=scenario();c["receipts"][5]["payload"].update(patch)
            self.assertEqual(audit(rebind(c))["state"],"blocked")

    def test_invalid_counts(self):
        for patch in ({"sample_count":True},{"baseline_errors":101},{"candidate_value":-1}):
            c=scenario();c["receipts"][0]["payload"].update(patch)
            with self.assertRaises(ValueError):audit(rebind(c))

    def test_duplicate_receipt(self):
        c=scenario();c["receipts"][1]["receipt_ref"]=c["receipts"][0]["receipt_ref"]
        with self.assertRaises(ValueError):audit(rebind(c))

    def test_noop_candidate(self):
        c=scenario();c["proposal"]["candidate_sha256"]=c["proposal"]["baseline_sha256"]
        with self.assertRaises(ValueError):audit(rebind(c))

    def test_extra_fields(self):
        c=scenario();c["receipts"][0]["payload"]["private_blob"]="not-allowed"
        with self.assertRaises(ValueError):audit(rebind(c))

    def test_deterministic_and_no_mutation(self):
        c=scenario();before=copy.deepcopy(c)
        self.assertEqual(audit(c),audit(c));self.assertEqual(c,before)

    def test_checked_in_fixture(self):
        case=json.loads((ROOT/"examples/infrastructure-governance/synthetic-learning.json").read_text())
        self.assertEqual(case,scenario())
        self.assertEqual(audit(case)["state"],"rollback-rehearsed")

    def test_non_synthetic_registry(self):
        registry=copy.deepcopy(REG);registry["provenance"]["kind"]="imported"
        c=scenario();c["proposal"]["registry_sha256"]=digest(normalize(registry))
        with self.assertRaises(ValueError):audit(rebind(c),registry)

    def test_declined_offline_approval(self):
        c=scenario();c["receipts"]=c["receipts"][:5];c["receipts"][-1]["payload"]["accepted"]=False
        self.assertEqual(audit(rebind(c))["state"],"blocked")

    def test_future_receipt(self):
        c=scenario();c["as_of"]="2026-12-19T00:03:30Z"
        with self.assertRaises(ValueError):audit(c)
