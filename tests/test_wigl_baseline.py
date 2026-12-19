import copy
import json
import unittest
from pathlib import Path

from core.infrastructure_governance import baseline
from core.infrastructure_governance.contract import EvidenceError, validate

ROOT = Path(__file__).resolve().parents[1]
REG = json.loads((ROOT / "examples/registry/synthetic-registry.json").read_text())
OBS = json.loads((ROOT / "examples/infrastructure-governance/synthetic-observation.json").read_text())
START = "2026-12-15T00:00:00Z"
END = "2026-12-19T00:00:00Z"
NOW = "2026-12-20T00:00:00Z"


def observation(**kw):
    return {**OBS, "site_id": "research-a", "window_start": START, "window_end": END, **kw}


def build(rows=(), **kw):
    args = dict(window_start=START, window_end=END, as_of=NOW, max_age_seconds=86400,
                metrics=["worker_invocations", "http_requests"])
    args.update(kw)
    return baseline.snapshot(REG, list(rows), **args)


def cell(snap, site="research-a", metric="worker_invocations"):
    return next(x for x in snap["cells"] if x["site_id"] == site and x["metric"] == metric)


class TestBaseline(unittest.TestCase):
    def test_inventory_and_rectangular_matrix(self):
        snap = build([observation()])
        self.assertEqual(snap["axes"]["site_id"], sorted(x["manifest"]["site_id"] for x in REG["sites"]))
        self.assertEqual(snap["axes"]["metric"], ["http_requests", "worker_invocations"])
        self.assertEqual(len(snap["cells"]), 6)
        self.assertEqual(snap["inventory"]["counts"]["websites"], 3)
        self.assertFalse(snap["external_execution_authorized"])

    def test_declared_asset_relations(self):
        rows = {x["site_id"]: x for x in build()["inventory"]["sites"]}
        self.assertEqual(rows["research-a"]["deployment_links"], 2)
        self.assertEqual(rows["research-b"]["deployment_links"], 1)
        self.assertEqual(rows["research-a"]["domain_links"], 2)
        self.assertIsNone(rows["research-a"]["verified_live"])

    def test_missing_unknown_zero(self):
        snap = build([observation(value=0), observation(metric="http_requests", state="unknown", value=None, sample_count=0)])
        cells = {(x["site_id"], x["metric"]): x for x in snap["cells"]}
        self.assertEqual(cells["research-a", "worker_invocations"]["value"], 0)
        self.assertEqual(cells["research-a", "http_requests"]["state"], "unknown")
        self.assertEqual(cells["research-b", "http_requests"]["state"], "missing")
        self.assertIsNone(cells["research-b", "http_requests"]["value"])

    def test_scope_and_window_rejection(self):
        for row in [observation(site_id="old-a"), observation(site_id="outside"), observation(window_end=NOW)]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                build([row])

    def test_freshness_and_conflict(self):
        self.assertEqual(cell(build([observation()], max_age_seconds=86399))["state"], "stale")
        pair = [observation(), observation(value=1201, evidence_ref="synthetic-evidence/002")]
        result = cell(build(pair))
        self.assertEqual(result["state"], "conflict")
        self.assertIsNone(result["value"])
        self.assertEqual(len(result["evidence"]), 2)

    def test_duplicate_and_order(self):
        a = observation()
        b = observation(metric="http_requests")
        self.assertEqual(build([a,b,a]), build([b,a]))
        self.assertEqual(len(cell(build([a,a]))["evidence"]), 1)

    def test_diff_and_digest(self):
        a, b = build([observation()]), build([observation(value=1300)])
        result = baseline.diff(a,b)
        self.assertEqual(len(result["changes"]), 1)
        self.assertEqual(result["changes"][0]["delta"], 100)
        tampered = copy.deepcopy(a)
        cell(tampered)["value"] = 99
        with self.assertRaises(ValueError):
            baseline.diff(tampered,b)

    def test_noncomparable_source(self):
        a,b = build([observation()]),build([observation(source="different",value=1300)])
        self.assertIsNone(baseline.diff(a,b)["changes"][0]["delta"])

    def test_no_input_mutation(self):
        registry = copy.deepcopy(REG)
        row = observation()
        original = copy.deepcopy(row)
        build([row])
        self.assertEqual(REG, registry)
        self.assertEqual(row, original)

    def test_invalid_policy(self):
        for kw in [dict(as_of=START), dict(as_of="2026-12-14T00:00:00Z"), dict(metrics=["bogus"]),
                   dict(metrics=["http_requests","http_requests"]), dict(max_age_seconds=True)]:
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                build(**kw)

    def test_wigl00_malformed_metric_is_evidence_error(self):
        with self.assertRaises(EvidenceError):
            validate(observation(metric=[]))


if __name__ == "__main__":
    unittest.main()
