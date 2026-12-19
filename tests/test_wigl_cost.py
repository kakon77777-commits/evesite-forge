"""Offline account-level usage and cost acceptance, no provider I/O."""
import copy
import json
import unittest
from pathlib import Path

from core.infrastructure_governance import cost

ROOT = Path(__file__).resolve().parents[1]
REG = json.loads((ROOT / "examples/registry/synthetic-registry.json").read_text())


def tariff(plan="paid"):
    return dict(version="wigl-workers-tariff/v1", tariff_id="synthetic-standard",
                plan=plan, currency="USD", source_ref="synthetic-rate",
                valid_from="2027-01-01", valid_until="2027-02-01",
                base_usd_minor=500 if plan=="paid" else 0,
                included_requests=10_000_000 if plan=="paid" else 0,
                included_cpu_ms=30_000_000 if plan=="paid" else 0,
                request_nano_usd=300 if plan=="paid" else 0,
                cpu_ms_nano_usd=20 if plan=="paid" else 0,
                daily_request_limit=None if plan=="paid" else 100_000)


def day(date="2027-01-01", **kw):
    return {"day":date,"meter_ref":"provider-meter","complete_account_day":True,
            "metered_requests":500_000,"cpu_ms":3_500_000,"http_requests":900_000,
            "worker_invocations":400_000,"cache_hits":500_000,**kw}



def evaluate(rows, **kw):
    args = dict(account_ref="account-a", registry=REG, site_ids=["research-a","research-b"],
                cycle_start="2027-01-01", cycle_end="2027-02-01",
                as_of="2027-01-03", tariff=tariff(), budget_usd_minor=800)
    args.update(kw)
    return cost.evaluate(days=rows, **args)


class CostTests(unittest.TestCase):
    def test_committed_synthetic_case(self):
        case=json.loads((ROOT/"examples/infrastructure-governance/synthetic-workers-cost.json").read_text())
        report=cost.evaluate(registry=REG,**case)
        self.assertEqual(report["projection"]["expected_nano_usd"],"8220000000")

    def test_budget_threshold_and_missing_free_day(self):
        paid=evaluate([day(),day("2027-01-02")],budget_usd_minor=499)
        self.assertEqual(paid["budget_status"],"observed-over")
        free=evaluate([day(metered_requests=100_000)],tariff=tariff("free"))
        self.assertEqual([x["status"] for x in free["daily_quota"]],["within","unknown"])

    def test_account_level_paid_estimate(self):
        result = evaluate([day(),day("2027-01-02")])
        self.assertEqual(result["known_usage"]["metered_requests"], 1_000_000)
        self.assertEqual(result["known_usage"]["cpu_ms"], 7_000_000)
        self.assertEqual(result["observed_lower_bound_nano_usd"], "5000000000")
        self.assertEqual(result["projection"]["expected_nano_usd"], "8220000000")
        self.assertEqual(result["budget_status"], "projected-over")
        self.assertFalse(result["external_execution_authorized"])

    def test_missing_is_not_zero_or_forecast(self):
        result = evaluate([day()])
        self.assertEqual(result["coverage"]["missing_days"], ["2027-01-02"])
        self.assertIsNone(result["projection"])
        self.assertEqual(result["budget_status"], "unknown")

    def test_null_cpu_and_zero(self):
        result = evaluate([day(cpu_ms=None),day("2027-01-02", cpu_ms=0)])
        self.assertEqual(result["known_usage"]["cpu_ms"], 0)
        self.assertEqual(result["coverage"]["cpu_ms_known_days"], 1)
        self.assertIsNone(result["projection"])

    def test_context_is_not_meter(self):
        result = evaluate([day(metered_requests=None),day("2027-01-02",metered_requests=None)])
        self.assertEqual(result["known_usage"]["metered_requests"], 0)
        self.assertIsNone(result["projection"])

    def test_paid_full_cycle_example(self):
        rows = [day(f"2027-01-{i:02d}", metered_requests=500_000, cpu_ms=3_500_000)
                for i in range(1,32)]
        result = evaluate(rows, as_of="2027-02-01")
        self.assertEqual(result["projection"]["expected_nano_usd"], "8220000000")
        self.assertEqual(result["observed_lower_bound_nano_usd"], "8220000000")
        self.assertEqual(result["coverage"]["missing_days"], [])

    def test_free_limits_daily_not_monthly(self):
        result = evaluate([day(metered_requests=100_001), day("2027-01-02",metered_requests=99_999)],
                          tariff=tariff("free"))
        self.assertEqual([x["status"] for x in result["daily_quota"]], ["exceeded","within"])
        self.assertIsNone(result["projection"])
        self.assertIsNone(result["budget_status"])

    def test_duplicate_conflict_and_order(self):
        a,b = day(),day("2027-01-02")
        self.assertEqual(evaluate([a,b,a]),evaluate([b,a]))
        with self.assertRaises(ValueError):
            evaluate([a,day(metered_requests=1),b])

    def test_reject_outside_cycle_invalid_tariff_or_identity(self):
        cases = [([day("2027-01-03")], {}), ([day("2026-12-31")], {}),
                 ([day(metered_requests=True)], {}), ([day()], {"site_ids":["old-a"]}),
                 ([day()], {"tariff":dict(tariff(),valid_until="2027-01-31")}),
                 ([day()], {"tariff":dict(tariff(),plan="enterprise")}),
                 ([day()], {"budget_usd_minor":True}),
                 ([day()], {"cycle_end":"2027-01-01"})]
        for rows, args in cases:
            with self.subTest(rows=rows,args=args),self.assertRaises(ValueError):
                evaluate(rows,**args)

    def test_partial_account_day_rejected(self):
        with self.assertRaises(ValueError):
            evaluate([day(complete_account_day=False)])

    def test_future_or_mixed_meter_rejected(self):
        with self.assertRaises(ValueError):
            evaluate([day(),day("2027-01-02",meter_ref="other-meter")])

    def test_scope_and_attribution_no_double_count(self):
        p={"site_id":"research-a","metered_requests":1,"cpu_ms":1}
        with self.assertRaises(ValueError):
            evaluate([dict(day(),site_usage=[p,p])])

    def test_site_attribution_never_rebills_allowance(self):
        data = [dict(day(),site_usage=[{"site_id":"research-a","metered_requests":300_000,"cpu_ms":1_000_000},
                                       {"site_id":"research-b","metered_requests":100_000,"cpu_ms":500_000}])]
        result = evaluate(data)
        self.assertEqual(result["daily_attribution"][0]["unattributed_requests"],100_000)
        self.assertEqual(result["daily_attribution"][0]["unattributed_cpu_ms"],2_000_000)
        self.assertNotIn("site_costs",result)

    def test_reject_overattribution(self):
        with self.assertRaises(ValueError):
            evaluate([dict(day(),site_usage=[{"site_id":"research-a","metered_requests":500_001,"cpu_ms":0}])])

    def test_scenarios_isolate_variation(self):
        result = evaluate([day(metered_requests=100_000,cpu_ms=1_000_000),
                           day("2027-01-02",metered_requests=1_000_000,cpu_ms=10_000_000)])
        p=result["projection"]
        self.assertLess(int(p["low_nano_usd"]),int(p["expected_nano_usd"]))
        self.assertLess(int(p["expected_nano_usd"]),int(p["high_nano_usd"]))

    def test_snapshot_digest_and_immutability(self):
        row=day()
        old=copy.deepcopy(row)
        a=evaluate([row]); b=evaluate([day(metered_requests=1)])
        self.assertEqual(row,old)
        self.assertNotEqual(a["report_sha256"],b["report_sha256"])


if __name__ == "__main__":
    unittest.main()
