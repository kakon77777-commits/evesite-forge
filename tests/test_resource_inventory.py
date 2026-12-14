from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.discovery.engine import digest
from core.manifest.contract import load_json
from core.registry.model import normalize
from core.resources import model as m, ledger as l

REGISTRY = ROOT / "examples/registry/synthetic-registry.json"
FIXTURE = ROOT / "examples/resources/synthetic-resource-template.json"
AT = "2026-12-15T01:00:00Z"
LATER = "2026-12-15T02:00:00Z"
STALE = "2026-12-16T00:00:00Z"


class Resources(unittest.TestCase):
    def setUp(self):
        self.registry = load_json(REGISTRY)
        self.data = load_json(FIXTURE)
        self.data["registry_sha256"] = digest(normalize(self.registry))

    def normalize(self):
        return m.normalize_resources(self.registry, self.data)

    def summary(self, **kwargs):
        return m.summarize(self.registry, self.data, as_of=kwargs.pop("as_of", AT), **kwargs)

    def reject(self, fragment):
        with self.assertRaisesRegex(ValueError, fragment):
            self.normalize()

    def test_normalization_deterministic(self):
        original = deepcopy(self.data)
        canonical = self.normalize()
        self.assertEqual(original, self.data)
        self.assertEqual(m.normalize_resources(self.registry, canonical), canonical)
        for field in ("domains", "dns", "tls", "costs"):
            self.data[field].reverse()
        self.assertEqual(self.normalize(), canonical)

    def test_registry_digest_binding(self):
        self.data["registry_sha256"] = "f"*64
        self.reject("fingerprint mismatch")

    def test_snapshot_predates_registry(self):
        self.data["as_of"] = "2026-12-14T00:00:00Z"
        self.reject("predates registry")

    def test_future_evidence_rejected(self):
        self.data["domains"][0]["evidence"]["observed_at"] = LATER
        self.reject("postdate snapshot")

    def test_duplicate_domain_after_normalization(self):
        row = deepcopy(self.data["domains"][0])
        row["domain_name"] = "example.com"
        self.data["domains"].append(row)
        self.reject("duplicate identity")

    def test_unregistered_domain_rejected(self):
        self.data["domains"][0]["domain_name"] = "other.example"
        self.reject("domain not registered")

    def test_auto_renew_no_implicit_authority(self):
        self.data["domains"][0]["auto_renew_declared"] = True
        summary = self.summary()
        self.assertFalse(summary["grants_management_or_payment_authority"])
        self.assertIsNone(summary["verified_domain_ownership"])

    def test_expiry_and_missing_domain(self):
        summary = self.summary()
        by = {r["domain_name"]: r for r in summary["domains"]}
        self.assertEqual(by["example.com"]["current_expiry_status"], "due-soon")
        self.assertEqual(by["example.net"]["current_expiry_status"], "unknown")
        self.assertEqual(by["example.org"]["freshness"], "unobserved")
        self.assertEqual(summary["coverage"]["registered_domains"], 3)

    def test_expiry_boundary_and_freshness(self):
        self.data["domains"][0]["expires_at"] = AT
        summary = self.summary()
        self.assertEqual(summary["domains"][0]["current_expiry_status"], "expired")
        stale = self.summary(as_of=STALE)
        self.assertEqual(stale["domains"][0]["reported_expiry_status"], "expired")
        self.assertEqual(stale["domains"][0]["current_expiry_status"], "unknown")

    def test_summary_before_snapshot_rejected(self):
        with self.assertRaisesRegex(m.ResourceError, "predates"):
            self.summary(as_of="2026-12-15T00:00:00Z")

    def test_dns_match_drift_error_distinction(self):
        by = {r["hostname"]: r for r in self.summary()["dns"]}
        self.assertEqual(by["example.com"]["current_comparison"], "match")
        self.assertEqual(by["preview.example.com"]["current_comparison"], "drift")
        self.assertEqual(by["example.net"]["current_comparison"], "unknown")

    def test_dns_no_data_vs_unknown_expected(self):
        row = self.data["dns"][0]
        row["expected"] = []
        row["observed"].update(status="no-data", values=[])
        self.assertEqual(self.summary()["dns"][0]["current_comparison"], "match")
        row["expected"] = None
        self.assertEqual(self.summary()["dns"][0]["current_comparison"], "unknown")

    def test_dns_stale_not_current(self):
        row = self.summary(as_of=STALE)["dns"][0]
        self.assertEqual(row["reported_comparison"], "match")
        self.assertEqual(row["current_comparison"], "unknown")

    def test_dns_record_normalization(self):
        self.assertEqual(m.normalize_dns_values("AAAA", ["2001:0db8::1"]), ["2001:db8::1"])
        self.assertEqual(m.normalize_dns_values("MX", ["010 MAIL.EXAMPLE.COM."]), ["10 mail.example.com"])
        self.assertEqual(m.normalize_dns_values("NS", ["NS.EXAMPLE.COM."]), ["ns.example.com"])

    def test_dns_invalid_values(self):
        for kind, value in (("A", ["::1"]), ("AAAA", ["1.2.3.4"]), ("AAAA", ["fe80::1%1"]),
                            ("MX", ["invalid"]), ("CNAME", ["example.com", "example.net"]),
                            ("A", ["192.0.2.1","192.0.2.1"])):
            with self.subTest(kind=kind,value=value), self.assertRaises(ValueError):
                m.normalize_dns_values(kind, value)

    def test_dns_outside_registry_and_txt_rejected(self):
        self.data["dns"][0]["hostname"] = "other.example.com"
        self.reject("outside registry")
        self.data["dns"][0]["hostname"] = "example.com"
        self.data["dns"][0]["record_type"] = "TXT"
        self.reject("invalid enum")

    def test_dns_error_cannot_claim_answer(self):
        self.data["dns"][0]["observed"]["status"] = "error"
        self.reject("status/value mismatch")

    def test_tls_expiry_and_failure_and_missing(self):
        by = {r["hostname"]:r for r in self.summary()["tls"]}
        self.assertEqual(by["example.com"]["current_expiry_status"], "due-soon")
        self.assertEqual(by["example.net"]["current_expiry_status"], "unknown")
        self.assertEqual(by["preview.example.com"]["freshness"], "unobserved")
        self.assertIsNone(by["example.com"]["verified_tls_health"])

    def test_tls_future_certificate(self):
        self.data["tls"][0]["observation"]["not_before"] = LATER
        self.assertEqual(self.summary()["tls"][0]["current_expiry_status"], "not-yet-valid")

    def test_tls_certificate_window_invalid(self):
        self.data["tls"][0]["observation"]["not_after"] = "2026-01-01T00:00:00Z"
        self.reject("validity window")

    def test_tls_failure_cannot_assert_expiry(self):
        self.data["tls"][1]["observation"]["not_after"] = LATER
        self.reject("cannot assert certificate facts")

    def test_tls_only_registered_https_hosts(self):
        self.data["tls"][0]["hostname"] = "example.org"
        self.reject("outside registered HTTPS")

    def test_cost_exact_fraction_and_shared_count_once(self):
        summary = self.summary()
        usd = summary["cost_by_currency"]["USD"]
        self.assertEqual(usd["fixed_monthly_equivalent"], {"numerator_minor":1750,"denominator":3})
        self.assertEqual(usd["fixed_one_time_minor"],2000)
        self.assertEqual(usd["unknown_fresh_items"],1)
        self.assertEqual(summary["cost_by_currency"]["TWD"]["estimated_monthly_equivalent"],
                         {"numerator_minor":15000,"denominator":1})
        self.assertIsNone(summary["verified_total_cost"])
        self.assertEqual(summary["cost_completeness"], "unknown")

    def test_duplicate_bill_different_id_rejected(self):
        row = deepcopy(self.data["costs"][0])
        row["cost_id"] = "duplicate-plan"
        self.data["costs"].append(row)
        self.reject("duplicate billing identity")

    def test_cost_outside_registry_and_duplicate_links(self):
        row = self.data["costs"][0]
        row["resource_refs"].append({"kind":"site","id":"missing"})
        self.reject("outside registry")
        row["resource_refs"].pop()
        row["resource_refs"].append(deepcopy(row["resource_refs"][0]))
        self.reject("duplicate cost resource")

    def test_unknown_cost_not_zero(self):
        row = next(r for r in self.data["costs"] if r["basis"] == "unknown")
        row["amount_minor"] = 0
        self.reject("must be null")

    def test_invalid_cost_minor_units(self):
        for value in (-1, 5.5, True, 10**12+1):
            with self.subTest(value=value):
                self.data["costs"][0]["amount_minor"] = value
                self.reject("outside bounds")

    def test_stale_cost_excluded_from_fresh_subtotals(self):
        result = self.summary(as_of=STALE)
        usd = result["cost_by_currency"]["USD"]
        self.assertEqual(usd["fixed_monthly_equivalent"], {"numerator_minor":0,"denominator":1})
        self.assertEqual(usd["stale_items"],4)
        self.assertEqual(usd["fresh_items"],0)
        self.assertIsNone(result["verified_total_cost"])

    def test_empty_resources_does_not_claim_zero_company_cost(self):
        for field in ("domains","dns","tls","costs"):
            self.data[field]=[]
        summary=self.summary()
        self.assertEqual(summary["cost_by_currency"],{})
        self.assertIsNone(summary["verified_total_cost"])
        self.assertEqual(summary["coverage"]["linked_resources"],0)
        self.assertTrue(summary["coverage"]["resources_without_cost_link"])

    def test_unknown_fields_rejected(self):
        self.data["costs"][0]["payment_token"]="synthetic"
        self.reject("unknown fields")


class ResourcePersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "resources.sqlite3"
        self.store = l.ResourceLedger(self.path, create=True)
        self.addCleanup(self.store.close)
        self.registry=load_json(REGISTRY)
        self.data=load_json(FIXTURE)
        self.data["registry_sha256"]=digest(normalize(self.registry))

    def save(self, expected=0):
        return self.store.save(self.registry,self.data,expected_revision=expected,actor_ref="test-operator")

    def test_empty_and_persistence(self):
        self.assertIsNone(self.store.summary(self.registry)["summary"])
        self.save()
        with l.ResourceLedger(self.path) as other:
            self.assertEqual(other.summary(self.registry,as_of=AT)["revision"],1)
            self.assertEqual(other.export()["trust"],"unattested-resource-intake")

    def test_idempotence_cas_history(self):
        first=self.save()
        second=self.save(1)
        self.assertFalse(second["created"])
        self.assertEqual(first["resource_sha256"],second["resource_sha256"])
        self.data["as_of"]=LATER
        self.save(1)
        self.assertEqual([r["revision"] for r in self.store.history()],[2,1])
        self.assertEqual(self.store.export(1)["resources"]["as_of"],AT)
        with self.assertRaisesRegex(m.ResourceError,"stale resource"):
            self.save(1)

    def test_registry_change_requires_intake(self):
        self.save()
        changed=deepcopy(self.registry)
        changed["as_of"]=LATER
        with self.assertRaisesRegex(m.ResourceError,"does not match"):
            self.store.summary(changed,as_of=LATER)

    def test_snapshot_time_regression_rejected(self):
        self.data["as_of"]=LATER
        self.save()
        self.data["as_of"]=AT
        with self.assertRaisesRegex(m.ResourceError,"time regression"):
            self.save(1)
        self.assertEqual(len(self.store.history()),1)

    def test_invalid_save_atomic(self):
        self.save()
        self.data["costs"][0]["amount_minor"]=-1
        with self.assertRaises(m.ResourceError):
            self.save(1)
        self.assertEqual(len(self.store.history()),1)

    def test_tamper_detection(self):
        self.save()
        self.store.db.execute("UPDATE snapshots SET resource_sha256=?",("f"*64,))
        with self.assertRaisesRegex(m.ResourceError,"integrity mismatch"):
            self.store.export()

    def test_checkout_database_refused(self):
        with self.assertRaisesRegex(ValueError,"outside the source"):
            l.ResourceLedger(ROOT/"forbidden-k11.sqlite3",create=True)

    def test_cli(self):
        resources=Path(self.tmp.name)/"synthetic.json"
        resources.write_text(json.dumps(self.data),encoding="utf-8")
        for command in (["save","--registry",str(REGISTRY),"--resources",str(resources),
                         "--expected-revision","0","--actor","test-operator"],
                        ["summary","--registry",str(REGISTRY),"--as-of",AT]):
            proc=subprocess.run([sys.executable,"-m","core.resources.ledger","--db",str(self.path),*command],
                                cwd=ROOT,capture_output=True,text=True,timeout=30)
            self.assertEqual(proc.returncode,0,proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["revision"],1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
