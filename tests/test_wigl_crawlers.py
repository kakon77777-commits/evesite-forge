"""Offline crawler identity, dedup, revisit and locale exposure acceptance."""
import copy
import json
import unittest
from pathlib import Path
from core.infrastructure_governance import crawlers

ROOT=Path(__file__).resolve().parents[1]
REG=json.loads((ROOT/"examples/registry/synthetic-registry.json").read_text())
CASE=json.loads((ROOT/"examples/infrastructure-governance/synthetic-crawlers.json").read_text())


def evaluate(case=None):
    return crawlers.evaluate(registry=REG,**copy.deepcopy(CASE if case is None else case))


def group(r, locale="en"):
    return next(x for x in r["cohorts"] if x["product_id"]=="synthetic-search" and x["locale"]==locale)


class CrawlerTests(unittest.TestCase):
    def test_fixture(self):
        r=evaluate()
        self.assertEqual(r["raw_rows"],9)
        self.assertEqual(r["unique_requests"],8)
        self.assertEqual(r["duplicate_rows"],1)
        self.assertEqual(r["identity_counts"]["network-match"],5)
        self.assertEqual(r["identity_counts"]["network-mismatch"],1)
        self.assertEqual(r["identity_counts"]["untrusted-address"],1)
        self.assertEqual(r["identity_counts"]["unclaimed"],1)
        en=group(r)
        self.assertEqual(en["successful_gets"],4)
        self.assertEqual(en["unique_content_fetched"],1)
        self.assertEqual(en["repeat_gets"],3)
        self.assertEqual(en["same_representation_revisits"],1)
        self.assertEqual(en["changed_representation_revisits"],1)
        self.assertEqual(en["unknown_representation_revisits"],1)
        self.assertEqual(en["coverage_bps"],5000)
        self.assertEqual(group(r,"zh-TW")["coverage_bps"],10000)
        self.assertIsNone(r["unique_humans"])
        self.assertIsNone(r["metered_requests"])
        self.assertFalse(r["external_execution_authorized"])

    def test_duplicate_conflict_rejected(self):
        case=copy.deepcopy(CASE)
        case["events"][-1]["status"]=429
        with self.assertRaises(ValueError): evaluate(case)

    def test_untrusted_proxy_address(self):
        case=copy.deepcopy(CASE)
        case["events"][0]["source_ip_trusted"]=False
        case["events"][-1]["source_ip_trusted"]=False
        r=evaluate(case)
        self.assertEqual(r["identity_counts"]["network-match"],4)

    def test_expired_or_unapproved_rule(self):
        for update in ({"valid_until":"2026-12-19T12:00:00Z"},{"authoritative":False}):
            case=copy.deepcopy(CASE)
            case["rules"][0].update(update)
            self.assertEqual(evaluate(case)["identity_counts"]["no-active-rule"],6)

    def test_shared_network_ambiguous(self):
        case=copy.deepcopy(CASE)
        case["rules"][1]["cidrs"]=case["rules"][0]["cidrs"]
        r=evaluate(case)
        self.assertEqual(r["identity_counts"]["ambiguous-network"],5)
        self.assertEqual(group(r)["successful_gets"],0)

    def test_ipv6(self):
        case=copy.deepcopy(CASE)
        case["rules"][0]["cidrs"]=["2001:db8::/32"]
        case["events"][0]["source_ip"]="2001:db8::1"
        case["events"][-1]["source_ip"]="2001:db8::1"
        self.assertEqual(evaluate(case)["identity_counts"]["network-match"],1)

    def test_no_claim_and_unknown_claim(self):
        case=copy.deepcopy(CASE)
        case["events"][0]["bot_claim"]="unrecognized-product"
        case["events"][-1]["bot_claim"]="unrecognized-product"
        self.assertEqual(evaluate(case)["identity_counts"]["unknown-claim"],1)

    def test_incomplete_capture_or_inventory(self):
        for target in ("capture","inventory"):
            case=copy.deepcopy(CASE)
            if target=="capture":case["capture"]["complete"]=False
            else:case["inventory"][0]["complete"]=False
            self.assertIsNone(group(evaluate(case))["coverage_bps"])

    def test_304_not_body_fetch(self):
        case=copy.deepcopy(CASE)
        # Make third event a 304; separate from successful body observations.
        case["events"][2].update(status=304,representation_sha256=None)
        r=group(evaluate(case))
        self.assertEqual(r["not_modified_responses"],1)
        self.assertEqual(r["successful_gets"],3)

    def test_head_not_body_fetch(self):
        case=copy.deepcopy(CASE)
        case["events"][1].update(method="HEAD",representation_sha256=None)
        self.assertEqual(group(evaluate(case))["successful_gets"],3)

    def test_tied_timestamp_unknown_order(self):
        case=copy.deepcopy(CASE)
        case["events"][1]["observed_at"]=case["events"][0]["observed_at"]
        r=group(evaluate(case))
        self.assertEqual(r["ambiguous_order_groups"],1)
        self.assertEqual(r["same_representation_revisits"],0)

    def test_distinct_ids_not_dedup_by_similarity(self):
        case=copy.deepcopy(CASE)
        case["events"][-1]["request_ref"]="different-request"
        self.assertEqual(evaluate(case)["unique_requests"],9)

    def test_reject_bad_address_or_cidr(self):
        for address in ("192.0.2.999","192.0.2.1:80","fe80::1%eth0","::ffff:192.0.2.1"):
            case=copy.deepcopy(CASE)
            case["events"][0]["source_ip"]=address
            with self.assertRaises(ValueError): evaluate(case)
        case=copy.deepcopy(CASE)
        case["rules"][0]["cidrs"]=["192.0.2.1/24"]
        with self.assertRaises(ValueError): evaluate(case)

    def test_out_of_scope_locale_content_time(self):
        for field,value in (("site_id","old-a"),("locale","ZH-tw"),("content_id","unlisted"),
                            ("observed_at","2026-12-20T00:00:00Z"),("source_ip_trusted",1)):
            case=copy.deepcopy(CASE)
            case["events"][0][field]=value
            with self.assertRaises(ValueError): evaluate(case)

    def test_privacy_and_determinism(self):
        r=evaluate()
        serialized=json.dumps(r)
        for value in ("192.0.2.","198.51.100.","request-1","a"*64):
            self.assertNotIn(value,serialized)
        case=copy.deepcopy(CASE)
        case["events"].reverse()
        case["inventory"].reverse()
        case["rules"].reverse()
        self.assertEqual(r,evaluate(case))

    def test_duplicate_inventory_and_rule(self):
        for key in ("inventory","rules"):
            case=copy.deepcopy(CASE)
            case[key].append(copy.deepcopy(case[key][0]))
            with self.assertRaises(ValueError): evaluate(case)

    def test_no_bot_claim_not_human(self):
        r=evaluate()
        self.assertIsNone(r["unique_humans"])
        self.assertEqual(r["identity_counts"]["unclaimed"],1)

    def test_coverage_zero_not_missing_and_unknown_locale(self):
        r=evaluate()
        training=next(x for x in r["cohorts"] if x["product_id"]=="synthetic-training" and x["locale"]=="en")
        self.assertEqual(training["coverage_bps"],0)
        case=copy.deepcopy(CASE)
        case["inventory"][0]["locale"]="und"
        for e in case["events"]:
            if e["locale"]=="en":
                e["locale"]="und"
        self.assertIsNone(group(evaluate(case),"und")["coverage_bps"])

    def test_status_and_hash_strict(self):
        for patch in ({"status":True},{"status":304},{"representation_sha256":"bad"},{"method":"HEAD"},{"source_ip":None}):
            case=copy.deepcopy(CASE)
            case["events"][0].update(patch)
            with self.assertRaises(ValueError): evaluate(case)

    def test_mixed_unknown_digest_does_not_bridge(self):
        case=copy.deepcopy(CASE)
        case["events"][1]["representation_sha256"]=None
        r=group(evaluate(case))
        self.assertEqual(r["unknown_representation_revisits"],3)
        self.assertEqual(r["changed_representation_revisits"],0)

    def test_partition_and_conservation(self):
        r=evaluate()
        self.assertEqual(sum(r["identity_counts"].values()),r["unique_requests"])
        self.assertEqual(sum(x["matched_requests"] for x in r["cohorts"]),r["identity_counts"]["network-match"])
        for g in r["cohorts"]:
            self.assertEqual(g["repeat_gets"],g["same_representation_revisits"]+
                             g["changed_representation_revisits"]+g["unknown_representation_revisits"])

    def test_rule_ipv6_and_wide_range_rejection(self):
        for n in ("0.0.0.0/0","::/0","::ffff:192.0.2.0/120"):
            case=copy.deepcopy(CASE)
            case["rules"][0]["cidrs"]=[n]
            with self.assertRaises(ValueError): evaluate(case)
