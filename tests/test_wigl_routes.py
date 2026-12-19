"""Synthetic route audit and provider-meter counterexamples."""
import copy
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import routes

ROOT = Path(__file__).resolve().parents[1]
REG = json.loads((ROOT / "examples/registry/synthetic-registry.json").read_text())
CASE = json.loads((ROOT / "examples/infrastructure-governance/synthetic-edge-routes.json").read_text())


def audit(case=None):
    return routes.evaluate(registry=REG, **copy.deepcopy(CASE if case is None else case))


class RouteTests(unittest.TestCase):
    def test_synthetic_receipts(self):
        result = audit()
        rows = {r["route_id"]: r for r in result["routes"]}
        self.assertEqual(rows["asset"]["decision"], "candidate-only")
        self.assertEqual(rows["asset"]["comparison"]["reductions"]["metered_requests"], 1000)
        self.assertEqual(rows["article"]["comparison"]["reductions"]["metered_requests"], 0)
        self.assertEqual(rows["article"]["comparison"]["reductions"]["cpu_ms"], 4500)
        self.assertEqual(rows["article"]["comparison"]["classification"], "cpu-only")
        self.assertEqual(rows["account"]["decision"], "retain-worker")
        self.assertFalse(result["external_execution_authorized"])
        self.assertEqual(result["production"], "HOLD")

    def test_all_sensitive_flags_fail_closed(self):
        for field in ("authorization", "cookie", "query", "personalized", "worker_required"):
            case = copy.deepcopy(CASE)
            case["routes"][0]["request_class"][field] = True
            report = audit(case)
            self.assertEqual(report["routes"][1]["route_id"], "article")
            row = next(r for r in report["routes"] if r["route_id"] == "asset")
            self.assertEqual(row["decision"], "retain-worker")
            self.assertIsNone(row["comparison"])

    def test_non_get_and_private(self):
        for field, value in (("method", "POST"), ("visibility", "private"), ("visibility", "unknown")):
            case = copy.deepcopy(CASE)
            case["routes"][0]["request_class"][field] = value
            self.assertEqual(next(r for r in audit(case)["routes"] if r["route_id"]=="asset")["decision"], "retain-worker")

    def test_missing_controls_and_receipts(self):
        case = copy.deepcopy(CASE)
        case["routes"][0]["controls"]["rollback_verified"] = False
        row = next(r for r in audit(case)["routes"] if r["route_id"]=="asset")
        self.assertEqual(row["decision"], "insufficient-evidence")
        self.assertIsNone(row["comparison"])
        case["routes"][0]["controls"]["rollback_verified"] = True
        case["routes"][0]["trial"] = None
        row = next(r for r in audit(case)["routes"] if r["route_id"]=="asset")
        self.assertEqual(row["decision"], "insufficient-evidence")

    def test_null_meter_not_inferred_from_context(self):
        case = copy.deepcopy(CASE)
        case["routes"][1]["trial"]["candidate"]["metered_requests"] = None
        row = next(r for r in audit(case)["routes"] if r["route_id"]=="article")
        self.assertIsNone(row["comparison"]["reductions"]["metered_requests"])
        self.assertEqual(row["comparison"]["classification"], "unknown")

    def test_unmatched_trial_withheld(self):
        for field, value in (("http_requests", 1001), ("workload_sha256", "f"*64),
                             ("meter_scope_ref", "other"), ("complete", False),
                             ("receipt_ref", "asset-before"), ("response_sha256", "c"*64),
                             ("window_end", "2026-12-18T02:00:00Z")):
            case=copy.deepcopy(CASE)
            case["routes"][0]["trial"]["candidate"][field]=value
            self.assertEqual(next(r for r in audit(case)["routes"] if r["route_id"]=="asset")["decision"], "insufficient-evidence")

    def test_tradeoff_not_savings(self):
        case=copy.deepcopy(CASE)
        case["routes"][1]["trial"]["candidate"]["metered_requests"]=1100
        row=next(r for r in audit(case)["routes"] if r["route_id"]=="article")
        self.assertEqual(row["comparison"]["classification"], "tradeoff")
        self.assertEqual(row["decision"], "retain-worker")

    def test_duplicate_selector_or_id(self):
        for field in ("route_id", "path"):
            case=copy.deepcopy(CASE)
            case["routes"][1][field]=case["routes"][0][field]
            with self.assertRaises(ValueError): audit(case)

    def test_reject_noncanonical_path(self):
        for path in ("/a/*", "/a/../b", "/a%2Fb", "//a", "/a?q=x", "/a#x", "/a\\b"):
            case=copy.deepcopy(CASE)
            case["routes"][0]["path"]=path
            with self.assertRaises(ValueError): audit(case)

    def test_strict_types_and_extra_fields(self):
        for field,value in (("authorization", "false"), ("cookie", 0), ("token", "secret")):
            case=copy.deepcopy(CASE)
            case["routes"][0]["request_class"][field]=value
            with self.assertRaises(ValueError): audit(case)

    def test_invalid_meters_and_context(self):
        for field,value in (("metered_requests", True), ("cpu_ms", -1), ("cache_hits", 1001)):
            case=copy.deepcopy(CASE)
            case["routes"][0]["trial"]["candidate"][field]=value
            with self.assertRaises(ValueError): audit(case)

    def test_registry_scope_and_chronology(self):
        case=copy.deepcopy(CASE)
        case["routes"][0]["site_id"]="old-a"
        with self.assertRaises(ValueError): audit(case)
        case=copy.deepcopy(CASE)
        case["as_of"]="2026-12-17T00:00:00Z"
        with self.assertRaises(ValueError): audit(case)

    def test_deterministic_order_and_hash(self):
        case=copy.deepcopy(CASE)
        case["routes"].reverse()
        self.assertEqual(audit(case),audit())
        case["routes"][0]["path"]="/account2"
        self.assertNotEqual(audit(case)["report_sha256"],audit()["report_sha256"])

    def test_no_improvement_no_candidate(self):
        case=copy.deepcopy(CASE)
        trial=case["routes"][0]["trial"]
        for k in ("metered_requests", "cpu_ms", "worker_invocations"):
            trial["candidate"][k]=trial["baseline"][k]
        self.assertEqual(next(r for r in audit(case)["routes"] if r["route_id"]=="asset")["decision"], "retain-worker")

    def test_static_to_worker_not_optimization(self):
        case=copy.deepcopy(CASE)
        case["routes"][0]["current_strategy"]="direct-static"
        with self.assertRaises(ValueError): audit(case)

    def test_nonpublic_registry_blocks_even_public_claim(self):
        registry=copy.deepcopy(REG)
        registry["sites"][0]["manifest"]["classification"]["audience"]="private"
        result=routes.evaluate(registry=registry, **CASE)
        self.assertTrue(all(r["decision"]=="retain-worker" for r in result["routes"]))

    def test_overlapping_windows_not_matched(self):
        case=copy.deepcopy(CASE)
        case["routes"][0]["trial"]["candidate"].update(
            window_start="2026-12-17T00:30:00Z", window_end="2026-12-17T01:30:00Z")
        self.assertEqual(next(r for r in audit(case)["routes"] if r["route_id"]=="asset")["decision"],
                         "insufficient-evidence")
