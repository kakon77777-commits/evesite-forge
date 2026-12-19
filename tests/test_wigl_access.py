"""WIGL-08 offline admission and metering reference tests."""
import copy
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import access

ROOT=Path(__file__).resolve().parents[1]
REG=json.loads((ROOT/"examples/registry/synthetic-registry.json").read_text())
CASE=json.loads((ROOT/"examples/infrastructure-governance/synthetic-access.json").read_text())


def audit(case=None):
    return access.evaluate(registry=REG,**copy.deepcopy(CASE if case is None else case))


def decision(r,ref):
    return next(x for x in r["decisions"] if x["request_ref"]==ref)


def rebind(event):
    h=access.request_digest(event["request"])
    if event["authorization"] is not None:event["authorization"]["request_sha256"]=h
    if event["usage"] is not None:event["usage"]["request_sha256"]=h


class AccessTests(unittest.TestCase):
    def test_demo(self):
        r=audit()
        self.assertEqual(r["raw_rows"],6)
        self.assertEqual(r["unique_requests"],5)
        self.assertEqual(r["duplicate_rows"],1)
        self.assertEqual(r["admitted"],2)
        self.assertEqual(decision(r,"req-3")["decision"],"rate-limited")
        self.assertEqual(decision(r,"req-4")["decision"],"denied")
        self.assertEqual(decision(r,"req-5")["decision"],"quota-exceeded")
        self.assertEqual(r["usage"]["known_subtotal"]["metered_requests"],5)
        self.assertEqual(r["usage"]["known_subtotal"]["cpu_ms"],100)
        self.assertEqual(r["usage"]["conditional_cost_nano_usd"],"3550")
        self.assertFalse(r["external_execution_authorized"])
        self.assertFalse(r["payment_enabled"])

    def test_auth_exact_binding_and_audience(self):
        for patch in ({"request_sha256":"a"*64},{"audience_ref":"other-service"},
                      {"host_verified":False},{"revoked":True},{"principal_id":"other"}):
            case=copy.deepcopy(CASE)
            case["events"][0]["authorization"].update(patch)
            case["events"][-1]=copy.deepcopy(case["events"][0])
            self.assertEqual(decision(audit(case),"req-1")["decision"],"denied")

    def test_expiry_exclusive_and_not_yet_valid(self):
        for patch in ({"expires_at":"2026-12-19T00:00:01Z"},{"valid_from":"2026-12-19T00:00:02Z"}):
            case=copy.deepcopy(CASE)
            case["events"][0]["authorization"].update(patch)
            case["events"][-1]=copy.deepcopy(case["events"][0])
            self.assertEqual(decision(audit(case),"req-1")["decision"],"denied")

    def test_missing_authorization(self):
        case=copy.deepcopy(CASE)
        case["events"][0]["authorization"]=None
        case["events"][-1]=copy.deepcopy(case["events"][0])
        self.assertEqual(decision(audit(case),"req-1")["decision"],"denied")

    def test_grant_receipt_reuse_rejected(self):
        case=copy.deepcopy(CASE)
        case["events"][1]["authorization"]["receipt_ref"]=case["events"][0]["authorization"]["receipt_ref"]
        with self.assertRaises(ValueError):audit(case)

    def test_read_only_rollback_and_abuse(self):
        for patch in ({"read_only":False},{"rollback_verified":False},{"abuse_controls_verified":False}):
            case=copy.deepcopy(CASE)
            case["services"][0].update(patch)
            self.assertEqual(decision(audit(case),"req-1")["decision"],"service-hold")

    def test_request_size_and_per_call_ceiling(self):
        for patch in ({"request_bytes":1001},{"reserve_cpu_ms":101},{"reserve_egress_bytes":1001}):
            case=copy.deepcopy(CASE)
            case["events"][0]["request"].update(patch)
            rebind(case["events"][0]);case["events"][-1]=copy.deepcopy(case["events"][0])
            self.assertEqual(decision(audit(case),"req-1")["decision"],"resource-limit")

    def test_denied_attempt_meter_not_dropped(self):
        r=audit()
        self.assertEqual(r["usage"]["known_subtotal"]["metered_requests"],5)
        case=copy.deepcopy(CASE)
        case["events"][3]["usage"]["handler_executed"]=True
        self.assertIn("handler-executed-despite-model-denial",decision(audit(case),"req-4")["findings"])

    def test_actual_overrun_does_not_refund(self):
        case=copy.deepcopy(CASE)
        case["events"][0]["usage"]["cpu_ms"]=101
        case["events"][-1]=copy.deepcopy(case["events"][0])
        r=audit(case)
        self.assertIn("cpu-reservation-overrun",decision(r,"req-1")["findings"])
        self.assertEqual(decision(r,"req-5")["decision"],"quota-exceeded")

    def test_unknown_meter_and_incomplete_capture(self):
        for patch in ({"cpu_ms":None},{"complete":False}):
            case=copy.deepcopy(CASE)
            case["events"][0]["usage"].update(patch)
            case["events"][-1]=copy.deepcopy(case["events"][0])
            self.assertIsNone(audit(case)["usage"]["conditional_cost_nano_usd"])
        case=copy.deepcopy(CASE)
        case["capture"]["complete"]=False
        r=audit(case)
        self.assertEqual(r["admitted"],0)
        self.assertEqual(decision(r,"req-1")["decision"],"insufficient-history")
        self.assertIsNone(r["usage"]["conditional_cost_nano_usd"])

    def test_meter_binding_mismatch_rejected(self):
        case=copy.deepcopy(CASE)
        case["events"][1]["usage"]["request_sha256"]="a"*64
        with self.assertRaises(ValueError):audit(case)

    def test_conflict_and_sequence(self):
        case=copy.deepcopy(CASE)
        case["events"][-1]["usage"]["cpu_ms"]=1
        with self.assertRaises(ValueError):audit(case)
        case=copy.deepcopy(CASE)
        case["events"][1]["request"]["sequence"]=1
        rebind(case["events"][1])
        with self.assertRaises(ValueError):audit(case)

    def test_invalid_types_and_unknown_service(self):
        for patch in ({"request_bytes":True},{"reserve_cpu_ms":-1},{"service_id":"unregistered"},{"extra":"x"}):
            case=copy.deepcopy(CASE)
            case["events"][0]["request"].update(patch)
            case["events"][-1]=copy.deepcopy(case["events"][0])
            with self.assertRaises(ValueError):audit(case)

    def test_unknown_site_and_duplicate_service(self):
        case=copy.deepcopy(CASE)
        case["services"][0]["site_id"]="old-a"
        with self.assertRaises(ValueError):audit(case)
        case=copy.deepcopy(CASE)
        case["services"].append(copy.deepcopy(case["services"][0]))
        with self.assertRaises(ValueError):audit(case)

    def test_report_deterministic_and_no_receipt_ids(self):
        case=copy.deepcopy(CASE)
        case["events"].reverse()
        self.assertEqual(audit(case),audit())
        raw=json.dumps(audit())
        self.assertNotIn("auth-receipt-1",raw)
        self.assertNotIn("meter-receipt-1",raw)

    def test_minute_boundary_and_principal_quota(self):
        case=copy.deepcopy(CASE)
        case["principals"][0]["max_calls"]=10
        case["services"][0]["max_calls"]=10
        case["services"][0]["max_cpu_ms"]=1000
        case["principals"][0]["max_cpu_ms"]=1000
        # req-5 is in the next UTC minute.
        self.assertEqual(decision(audit(case),"req-5")["decision"],"admitted-simulation")

    def test_service_usage_reconciles(self):
        r=audit()
        g=r["service_usage"][0]
        self.assertEqual(g["attempts"],5)
        self.assertEqual(g["peak_attempts_per_utc_minute"],4)
        self.assertEqual(g["known_subtotal"],r["usage"]["known_subtotal"])
        self.assertEqual(g["conditional_cost_nano_usd"],r["usage"]["conditional_cost_nano_usd"])

    def test_principal_limits_span_api_and_mcp(self):
        case=copy.deepcopy(CASE)
        other=dict(case["services"][0],service_id="synthetic-api",audience_ref="api-resource",transport="api")
        case["services"].append(other)
        case["principals"][0]["allowed_services"].append("synthetic-api")
        e=case["events"][4]
        e["request"]["service_id"]="synthetic-api"
        e["authorization"]["audience_ref"]="api-resource"
        rebind(e)
        self.assertEqual(decision(audit(case),"req-5")["decision"],"quota-exceeded")

    def test_service_limits_span_principals(self):
        case=copy.deepcopy(CASE)
        other=dict(case["principals"][0],principal_id="principal-b")
        case["principals"].append(other)
        e=case["events"][4]
        e["request"]["principal_id"]="principal-b"
        e["authorization"]["principal_id"]="principal-b"
        rebind(e)
        self.assertEqual(decision(audit(case),"req-5")["decision"],"quota-exceeded")

    def test_operation_and_site_binding(self):
        case=copy.deepcopy(CASE)
        case["events"][0]["request"]["operation_ref"]="write-article"
        rebind(case["events"][0]);case["events"][-1]=copy.deepcopy(case["events"][0])
        self.assertEqual(decision(audit(case),"req-1")["decision"],"denied")
        case=copy.deepcopy(CASE)
        case["events"][0]["request"]["site_id"]="research-b"
        rebind(case["events"][0]);case["events"][-1]=copy.deepcopy(case["events"][0])
        with self.assertRaises(ValueError):audit(case)

    def test_missing_meter_and_receipt_reuse(self):
        case=copy.deepcopy(CASE)
        case["events"][1]["usage"]=None
        self.assertIsNone(audit(case)["usage"]["conditional_cost_nano_usd"])
        case=copy.deepcopy(CASE)
        case["events"][1]["usage"]["receipt_ref"]=case["events"][0]["usage"]["receipt_ref"]
        with self.assertRaises(ValueError):audit(case)

    def test_unknown_scope_and_zero_limit(self):
        case=copy.deepcopy(CASE)
        case["principals"][0]["allowed_services"]=[]
        self.assertEqual(audit(case)["admitted"],0)
        case=copy.deepcopy(CASE)
        case["principals"][0]["max_calls"]=0
        self.assertEqual(decision(audit(case),"req-1")["decision"],"quota-exceeded")

    def test_policy_and_event_chronology(self):
        for field,value in (("max_calls_per_minute",True),("max_cpu_ms",-1)):
            case=copy.deepcopy(CASE)
            case["services"][0][field]=value
            with self.assertRaises(ValueError):audit(case)
        case=copy.deepcopy(CASE)
        case["events"][1]["request"]["observed_at"]="2026-12-19T00:00:00Z"
        rebind(case["events"][1])
        with self.assertRaises(ValueError):audit(case)

    def test_price_and_meter_scope(self):
        case=copy.deepcopy(CASE)
        case["rates"]["cpu_ms"]=-1
        with self.assertRaises(ValueError):audit(case)
        case=copy.deepcopy(CASE)
        case["events"][1]["usage"]["meter_ref"]="other-meter"
        with self.assertRaises(ValueError):audit(case)
