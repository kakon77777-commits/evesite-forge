"""WIGL-05 offline indexing and migration evidence regression."""
import copy
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import search

ROOT=Path(__file__).resolve().parents[1]
REG=json.loads((ROOT/"examples/registry/synthetic-registry.json").read_text())
CASE=json.loads((ROOT/"examples/infrastructure-governance/synthetic-search.json").read_text())


def audit(case=None):
    return search.evaluate(registry=REG,**copy.deepcopy(CASE if case is None else case))


def page(report, suffix):
    return next(p for p in report["pages"] if p["url"].endswith(suffix))


def migration(report):
    return report["migrations"][0]


class SearchTests(unittest.TestCase):
    def test_demo(self):
        r=audit()
        self.assertEqual(migration(r)["decision"],"candidate-only")
        self.assertEqual(migration(r)["hops"],1)
        self.assertEqual(page(r,"/new")["index_state"],"not-indexed")
        self.assertIn("reported-not-indexed",page(r,"/new")["findings"])
        self.assertIn("listed-noindex",page(r,"/blocked")["findings"])
        self.assertEqual(r["production"],"HOLD")
        self.assertFalse(r["external_execution_authorized"])

    def test_missing_inspection_not_inferred(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["inspection"]=None
        r=page(audit(case),"/new")
        self.assertEqual(r["index_state"],"unknown")
        self.assertNotIn("reported-not-indexed",r["findings"])

    def test_stale_inspection_separate_from_fetch(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["inspection"]["observed_at"]="2026-12-15T00:00:00Z"
        r=audit(case)
        self.assertEqual(page(r,"/new")["inspection_state"],"stale")
        self.assertEqual(migration(r)["decision"],"candidate-only")

    def test_noindex_robots_status_and_canonical_block(self):
        for patch in ({"noindex":True},{"robots":"blocked"},{"status":404,"canonical":None},
                      {"canonical":"https://example.com/other"},{"canonical":None},
                      {"canonical_state":"unknown","canonical":None}):
            case=copy.deepcopy(CASE)
            case["pages"][1]["fetch"].update(patch)
            if patch=={"canonical":None} or patch.get("status")==404:
                case["pages"][1]["fetch"]["canonical_state"]="absent"
            self.assertNotEqual(migration(audit(case))["decision"],"candidate-only")

    def test_loop(self):
        case=copy.deepcopy(CASE)
        case["pages"][0]["fetch"]["location"]=case["pages"][0]["url"]
        self.assertEqual(migration(audit(case))["chain_state"],"loop")

    def test_temporary_redirect(self):
        case=copy.deepcopy(CASE)
        case["pages"][0]["fetch"]["status"]=302
        r=migration(audit(case))
        self.assertEqual(r["chain_state"],"temporary-redirect")
        self.assertEqual(r["decision"],"blocked")

    def test_unobserved_destination(self):
        case=copy.deepcopy(CASE)
        case["pages"][0]["fetch"]["location"]="https://outside.example/path"
        self.assertEqual(migration(audit(case))["chain_state"],"unobserved-target")

    def test_wrong_final_destination(self):
        case=copy.deepcopy(CASE)
        case["pages"][0]["fetch"]["location"]=case["pages"][2]["url"]
        self.assertEqual(migration(audit(case))["chain_state"],"wrong-target")

    def test_two_hop_chain_and_bound(self):
        case=copy.deepcopy(CASE)
        middle=copy.deepcopy(case["pages"][0])
        middle["url"]="https://example.com/intermediate"
        middle["fetch"]["receipt_ref"]="intermediate-fetch"
        middle["sitemap"]=None
        middle["inspection"]=None
        case["pages"][0]["fetch"]["location"]=middle["url"]
        case["pages"].append(middle)
        self.assertEqual(migration(audit(case))["hops"],2)
        case["policy"]["max_hops"]=1
        self.assertEqual(migration(audit(case))["chain_state"],"hop-limit")

    def test_stale_and_profile_mismatch(self):
        for patch in ({"observed_at":"2026-12-15T00:00:00Z"},{"profile_ref":"different"}):
            case=copy.deepcopy(CASE)
            case["pages"][0]["fetch"].update(patch)
            self.assertNotEqual(migration(audit(case))["decision"],"candidate-only")

    def test_sitemap_and_control_gates(self):
        for field in ("scope_verified","content_equivalent","rollback_verified"):
            case=copy.deepcopy(CASE)
            case["migrations"][0]["controls"][field]=False
            self.assertEqual(migration(audit(case))["decision"],"insufficient-evidence")
        case=copy.deepcopy(CASE)
        case["pages"][1]["sitemap"]["listed"]=None
        self.assertEqual(migration(audit(case))["decision"],"insufficient-evidence")

    def test_reported_canonical_disagreement(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["inspection"].update(state="indexed",selected_canonical="https://example.com/other",reason_class="none")
        r=page(audit(case),"/new")
        self.assertIn("reported-canonical-mismatch",r["findings"])
        self.assertEqual(r["index_state"],"indexed")

    def test_scope_and_unsafe_urls(self):
        for value in ("https://example.org/path","https://evil.example/path","https://example.com@evil.example/path",
                      "https://example.com/a?token=x","https://example.com/a#frag","https://example.com/a/../b",
                      "https://example.com/a%2fb","https://example.com:443/a"):
            case=copy.deepcopy(CASE)
            case["pages"][0]["url"]=value
            with self.assertRaises(ValueError): audit(case)

    def test_duplicate_urls_and_mapping_collisions(self):
        case=copy.deepcopy(CASE)
        case["pages"].append(copy.deepcopy(case["pages"][0]))
        with self.assertRaises(ValueError): audit(case)
        case=copy.deepcopy(CASE)
        case["migrations"].append(copy.deepcopy(case["migrations"][0]))
        with self.assertRaises(ValueError): audit(case)

    def test_future_and_bad_shapes(self):
        for patch in ({"observed_at":"2027-01-01T00:00:00Z"},{"noindex":0},{"status":True},{"extra":"x"},
                      {"location":"https://example.com/other"}):
            case=copy.deepcopy(CASE)
            case["pages"][1]["fetch"].update(patch)
            with self.assertRaises(ValueError): audit(case)

    def test_canonical_loop(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["fetch"]["canonical"]=case["pages"][2]["url"]
        case["pages"][2]["fetch"]["canonical"]=case["pages"][1]["url"]
        case["pages"][2]["fetch"]["noindex"]=False
        self.assertIn("canonical-loop",page(audit(case),"/new")["findings"])

    def test_canonical_points_to_redirect(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["fetch"]["canonical"]=case["pages"][0]["url"]
        self.assertIn("canonical-target-redirect",page(audit(case),"/new")["findings"])

    def test_deterministic(self):
        case=copy.deepcopy(CASE)
        case["pages"].reverse()
        self.assertEqual(audit(case),audit())
        case["pages"][0]["intent"]="unknown"
        self.assertNotEqual(audit(case)["report_sha256"],audit()["report_sha256"])

    def test_exclusion_reason_is_reported_not_inferred(self):
        r=page(audit(),"/new")
        self.assertEqual(r["reported_exclusion_class"],"discovered-not-indexed")
        self.assertEqual(r["technical_index_candidate"],"candidate")
        case=copy.deepcopy(CASE)
        case["pages"][1]["inspection"]["complete"]=False
        self.assertEqual(page(audit(case),"/new")["reported_exclusion_class"],"unknown")

    def test_capture_time_skew_and_stale_sitemap(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["sitemap"]["observed_at"]="2026-12-18T00:00:00Z"
        self.assertEqual(migration(audit(case))["reason"],"mixed-profile-or-capture-time")
        case["pages"][1]["sitemap"]["observed_at"]="2026-12-17T00:00:00Z"
        self.assertEqual(migration(audit(case))["decision"],"insufficient-evidence")

    def test_wrong_site_for_domain(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["site_id"]="research-b"
        with self.assertRaises(ValueError): audit(case)

    def test_incomplete_fetch_or_redirect_missing_location(self):
        for update in ({"complete":False},{"location":None},{"robots":"unknown"}):
            case=copy.deepcopy(CASE)
            case["pages"][0]["fetch"].update(update)
            self.assertEqual(migration(audit(case))["decision"],"insufficient-evidence")

    def test_candidate_not_confirmation(self):
        r=migration(audit())
        self.assertIsNone(r["search_migration_confirmed"])
        self.assertFalse(r["external_execution_authorized"])

    def test_cross_site_private_target(self):
        registry=copy.deepcopy(REG)
        registry["sites"][0]["manifest"]["classification"]["audience"]="private"
        report=search.evaluate(registry=registry,**CASE)
        self.assertEqual(migration(report)["decision"],"blocked")
        self.assertIn("private-site-index-intent",page(report,"/new")["findings"])

    def test_duplicate_receipt_rejected(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["sitemap"]["receipt_ref"]=case["pages"][0]["fetch"]["receipt_ref"]
        with self.assertRaises(ValueError): audit(case)

    def test_http_to_https_supported(self):
        case=copy.deepcopy(CASE)
        old="http://example.com/old"
        case["pages"][0]["url"]=old
        case["migrations"][0]["old_url"]=old
        self.assertEqual(migration(audit(case))["decision"],"candidate-only")

    def test_no_target_canonical_consensus(self):
        case=copy.deepcopy(CASE)
        case["pages"][1]["fetch"].update(canonical_state="conflict",canonical=None)
        r=audit(case)
        self.assertIn("canonical-conflict",page(r,"/new")["findings"])
        self.assertEqual(migration(r)["decision"],"blocked")
