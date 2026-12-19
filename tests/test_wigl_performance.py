"""Offline p75 cohort monitoring and regression tripwires."""
import copy
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import performance

ROOT = Path(__file__).resolve().parents[1]
REG = json.loads((ROOT / "examples/registry/synthetic-registry.json").read_text())
CASE = json.loads((ROOT / "examples/infrastructure-governance/synthetic-performance.json").read_text())


def evaluate(case=None):
    return performance.evaluate(registry=REG, **copy.deepcopy(CASE if case is None else case))


def row(report, metric="lcp_p75"):
    return next(x for x in report["cohorts"] if x["cohort"]["metric"] == metric)


class PerformanceTests(unittest.TestCase):
    def test_demo(self):
        r = evaluate()
        lcp = row(r)
        self.assertEqual(lcp["baseline"]["p75_ms"], 2400)
        self.assertEqual(lcp["current"]["p75_ms"], 4200)
        self.assertEqual(lcp["delta_ms"], 1800)
        self.assertEqual(lcp["decision"], "regression")
        self.assertEqual(row(r, "fcp_p75")["decision"], "improvement")
        self.assertEqual(row(r, "ttfb_p75")["decision"], "insufficient-evidence")
        self.assertEqual(r["production"], "HOLD")
        self.assertFalse(r["external_execution_authorized"])

    def test_quantile_exact_rank_not_average(self):
        self.assertEqual(performance.p75([[100, 3], [900, 1]]), 100)
        self.assertEqual(performance.p75([[100, 2], [900, 1]]), 900)
        self.assertIsNone(performance.p75([]))

    def test_threshold_boundaries(self):
        for metric, good, poor in (("lcp_p75", 2500, 4000), ("fcp_p75", 1800, 3000), ("ttfb_p75", 800, 1800)):
            self.assertEqual(performance.band(metric, good), "good")
            self.assertEqual(performance.band(metric, good+1), "needs-improvement")
            self.assertEqual(performance.band(metric, poor), "needs-improvement")
            self.assertEqual(performance.band(metric, poor+1), "poor")

    def test_missing_and_empty_not_zero(self):
        for current in (None, dict(CASE["cohorts"][0]["current"], histogram=[], eligible_count=100)):
            case = copy.deepcopy(CASE)
            case["cohorts"][0]["current"] = current
            r = row(evaluate(case))
            self.assertEqual(r["decision"], "insufficient-evidence")
            self.assertIsNone(r["delta_ms"])

    def test_incomplete_and_low_coverage(self):
        for update in ({"complete": False}, {"eligible_count": 2000}, {"histogram": [[4200, 2]]}):
            case = copy.deepcopy(CASE)
            case["cohorts"][0]["current"].update(update)
            self.assertIsNone(row(evaluate(case))["delta_ms"])

    def test_profile_or_source_change(self):
        for field in ("source_ref", "profile_ref"):
            case = copy.deepcopy(CASE)
            case["cohorts"][0]["current"][field] = "different"
            self.assertEqual(row(evaluate(case))["decision"], "not-comparable")

    def test_overlapping_or_unequal_windows(self):
        for update in ({"window_start": "2026-12-17T12:00:00Z"},
                       {"window_start":"2026-12-18T01:00:00Z"}):
            case=copy.deepcopy(CASE)
            case["cohorts"][0]["current"].update(update)
            self.assertEqual(row(evaluate(case))["decision"], "not-comparable")

    def test_stale_and_gap(self):
        case=copy.deepcopy(CASE)
        case["policy"]["max_age_seconds"]=1
        self.assertEqual(row(evaluate(case))["current"]["state"],"stale")
        case=copy.deepcopy(CASE)
        case["policy"]["max_gap_seconds"]=0
        # Fixture windows are contiguous, introduce one day gap.
        case["cohorts"][0]["baseline"].update(window_start="2026-12-16T00:00:00Z",window_end="2026-12-17T00:00:00Z")
        self.assertEqual(row(evaluate(case))["decision"],"not-comparable")

    def test_invalid_histogram(self):
        for hist in ([[100, True]], [[100, 0]], [[-1, 1]], [[100, 101]], [[100, 1],[100,1]], [[100.1, 1]], [[100,1,2]]):
            case=copy.deepcopy(CASE)
            case["cohorts"][0]["current"]["histogram"]=hist
            with self.assertRaises(ValueError): evaluate(case)

    def test_order_and_hash(self):
        case=copy.deepcopy(CASE)
        case["cohorts"].reverse()
        case["cohorts"][-1]["current"]["histogram"].reverse()
        self.assertEqual(evaluate(case),evaluate())
        case["cohorts"][-1]["cohort"]["route_ref"]="other-route"
        self.assertNotEqual(evaluate(case)["report_sha256"],evaluate()["report_sha256"])

    def test_no_cross_cohort_pooling(self):
        case=copy.deepcopy(CASE)
        extra=copy.deepcopy(case["cohorts"][0])
        extra["cohort"]["device"]="desktop"
        extra["current"]["receipt_ref"]="desktop-current"
        extra["baseline"]["receipt_ref"]="desktop-before"
        case["cohorts"].append(extra)
        report=evaluate(case)
        self.assertEqual(len(report["cohorts"]),4)
        self.assertIsNone(report["fleet_p75"])

    def test_duplicate_scope_or_receipt(self):
        case=copy.deepcopy(CASE)
        case["cohorts"].append(copy.deepcopy(case["cohorts"][0]))
        with self.assertRaises(ValueError): evaluate(case)
        case["cohorts"][-1]["cohort"]["device"]="desktop"
        with self.assertRaises(ValueError): evaluate(case)

    def test_policy_tripwire_and_zero_base(self):
        case=copy.deepcopy(CASE)
        case["cohorts"][0]["baseline"]["histogram"]=[[0,100]]
        case["cohorts"][0]["current"]["histogram"]=[[100,100]]
        r=row(evaluate(case))
        self.assertIsNone(r["relative_change_bps"])
        self.assertEqual(r["decision"],"regression")
        case["cohorts"][0]["current"]["histogram"]=[[99,100]]
        self.assertEqual(row(evaluate(case))["decision"],"stable-within-policy")

    def test_band_deterioration_even_below_tripwire(self):
        case=copy.deepcopy(CASE)
        case["cohorts"][0]["baseline"]["histogram"]=[[2500,100]]
        case["cohorts"][0]["current"]["histogram"]=[[2501,100]]
        self.assertEqual(row(evaluate(case))["decision"],"regression")

    def test_alias_future_and_extra_fields(self):
        for target, field, val in (("cohort","site_id","old-a"),("current","window_end","2027-01-01T00:00:00Z"),("current","token","secret")):
            case=copy.deepcopy(CASE)
            case["cohorts"][0][target][field]=val
            with self.assertRaises(ValueError): evaluate(case)

    def test_lab_not_field_claim(self):
        case=copy.deepcopy(CASE)
        case["cohorts"][0]["cohort"]["mode"]="lab"
        self.assertEqual(row(evaluate(case))["interpretation"],"lab-diagnostic-only")

    def test_coverage_shift(self):
        case=copy.deepcopy(CASE)
        case["cohorts"][0]["current"]["eligible_count"]=120
        self.assertEqual(row(evaluate(case))["decision"],"not-comparable")

    def test_unknown_denominator_and_missing_histogram(self):
        for field in ("eligible_count","histogram"):
            case=copy.deepcopy(CASE)
            case["cohorts"][0]["current"][field]=None
            r=row(evaluate(case))
            self.assertEqual(r["current"]["state"],"unknown")
            self.assertIsNone(r["current"]["p75_ms"])

    def test_absolute_and_relative_both_required(self):
        case=copy.deepcopy(CASE)
        case["cohorts"][0]["baseline"]["histogram"]=[[2000,100]]
        case["cohorts"][0]["current"]["histogram"]=[[2100,100]]
        self.assertEqual(row(evaluate(case))["decision"],"stable-within-policy")
        case["cohorts"][0]["current"]["histogram"]=[[2200,100]]
        self.assertEqual(row(evaluate(case))["decision"],"regression")

    def test_multiple_sites_not_pooled(self):
        case=copy.deepcopy(CASE)
        extra=copy.deepcopy(case["cohorts"][0])
        extra["cohort"]["site_id"]="research-b"
        extra["baseline"]["receipt_ref"]="site-b-before"
        extra["current"]["receipt_ref"]="site-b-after"
        extra["current"]["histogram"]=[[1200,100]]
        case["cohorts"].append(extra)
        r=evaluate(case)
        self.assertEqual([x["decision"] for x in r["cohorts"] if x["cohort"]["metric"]=="lcp_p75"],
                         ["regression","improvement"])
        self.assertIsNone(r["fleet_p75"])

    def test_invalid_policy(self):
        for k,v in (("min_samples",True),("min_coverage_bps",0),("absolute_delta_ms",0),
                    ("max_coverage_delta_bps",10001),("max_age_seconds",-1)):
            case=copy.deepcopy(CASE)
            case["policy"][k]=v
            with self.assertRaises(ValueError): evaluate(case)
