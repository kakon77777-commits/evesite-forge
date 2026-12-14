from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.manifest.contract import load_json
from core.registry.model import (RegistryError, endpoint_url, hostname, legacy_snapshot,
                                 normalize, resolve, statistics)

FIXTURE = ROOT / "examples/registry/synthetic-registry.json"


class RegistryContract(unittest.TestCase):
    def setUp(self):
        self.data = load_json(FIXTURE)

    def reject(self, fragment):
        with self.assertRaisesRegex(RegistryError, fragment):
            normalize(self.data)

    def test_dimensions(self):
        stats = statistics(self.data)
        self.assertEqual(stats["counts"], {
            "websites": 3, "endpoints": 4, "hostnames": 3, "registered_domains": 3,
            "repositories": 2, "deployment_instances": 2, "git_revisions": 2,
            "source_bundles": 0, "site_aliases": 1, "deployment_site_links": 3,
            "domain_site_links": 3,
        })
        self.assertEqual(stats["by"]["lifecycle_declared"], {"candidate": 1, "operating": 2})
        self.assertIsNone(stats["verified_live_websites"])
        self.assertIsNone(stats["verified_production_deployments"])
        self.assertEqual(stats["inventory_completeness"], "unknown")

    def test_shared_deployment_counts_once(self):
        prod = next(x for x in normalize(self.data)["deployments"] if x["deployment_id"] == "shared-prod")
        self.assertEqual(prod["site_ids"], ["research-a", "research-b"])
        self.assertEqual(statistics(self.data)["by"]["deployment_environment_declared"]["production"], 1)

    def test_deterministic_normalization_no_mutation(self):
        original = deepcopy(self.data)
        canonical = normalize(self.data)
        self.assertEqual(self.data, original)
        self.assertEqual(normalize(canonical), canonical)
        for key in ("sites", "endpoints", "domains", "deployments"):
            self.data[key].reverse()
        self.assertEqual(normalize(self.data), canonical)

    def test_empty_inventory_is_not_global_zero(self):
        for key in ("sites", "endpoints", "domains", "deployments"):
            self.data[key] = []
        stats = statistics(self.data)
        self.assertTrue(all(v == 0 for v in stats["counts"].values()))
        self.assertIsNone(stats["verified_live_websites"])

    def test_alias_resolution(self):
        self.assertEqual(resolve(self.data, "old-a"), "research-a")
        self.assertEqual(resolve(self.data, "research-b"), "research-b")
        with self.assertRaisesRegex(RegistryError, "unknown identity"):
            resolve(self.data, "missing")

    def test_duplicate_site(self):
        self.data["sites"].append(deepcopy(self.data["sites"][0]))
        self.reject("duplicate identity")

    def test_alias_collision_with_later_site(self):
        self.data["sites"][0]["aliases"].append("research-b")
        self.reject("collision")

    def test_alias_collision_with_alias(self):
        self.data["sites"][1]["aliases"].append("old-a")
        self.reject("collision")

    def test_invalid_manifest(self):
        self.data["sites"][0]["manifest"]["source"]["revision"] = "main"
        self.reject("invalid K01")

    def test_unknown_top_field(self):
        self.data["live_count"] = 100
        self.reject("unknown fields")

    def test_unknown_record_field(self):
        self.data["endpoints"][0]["token"] = "synthetic"
        self.reject("unknown fields")

    def test_time_provenance(self):
        self.data["as_of"] = "2026-02-30T00:00:00Z"
        self.reject("invalid UTC")
        self.data["as_of"] = "2026-12-15"
        self.reject("UTC timestamp required")

    def test_url_canonicalization(self):
        self.assertEqual(endpoint_url("HTTPS://EXAMPLE.COM.:443"), ("https://example.com/", "example.com"))
        self.assertEqual(endpoint_url("http://example.com:080/a"), ("http://example.com/a", "example.com"))
        self.assertEqual(endpoint_url("https://example.com:8443/a/"), ("https://example.com:8443/a/", "example.com"))
        self.assertNotEqual(endpoint_url("https://example.com/a"), endpoint_url("https://example.com/a/"))

    def test_rejected_urls(self):
        for url in ("https://user@example.com/", "https://example.com/a?x=1", "https://example.com/#a",
                    "https://example.com/../x", "https://example.com/%2e%2e", "https://example.com/a//b",
                    "https://127.0.0.1/", "https://[::1]/", "https://example.com:0/",
                    "https://example.com:65536/", "https://example.com:/", "https://exa_mple.com/",
                    "https://example.com/a\\b", " https://example.com/", "ftp://example.com/", "https://localhost/"):
            with self.subTest(url=url), self.assertRaises(RegistryError):
                endpoint_url(url)

    def test_endpoint_collision(self):
        duplicate = deepcopy(self.data["endpoints"][0])
        duplicate.update(url="https://example.com/a/", kind="alias")
        self.data["endpoints"].append(duplicate)
        self.reject("duplicate identity")

    def test_endpoint_unknown_site(self):
        self.data["endpoints"][0]["site_id"] = "missing"
        self.reject("unknown site")

    def test_multiple_canonical(self):
        self.data["endpoints"][-1]["kind"] = "canonical"
        self.reject("multiple canonical")

    def test_endpoint_wrong_deployment_link(self):
        self.data["endpoints"][1]["deployment_id"] = "a-preview"
        self.reject("deployment not linked")

    def test_endpoint_unknown_deployment(self):
        self.data["endpoints"][0]["deployment_id"] = "missing"
        self.reject("deployment not linked")

    def test_duplicate_deployment_id(self):
        other = deepcopy(self.data["deployments"][0])
        other["target_id"] = "different"
        self.data["deployments"].append(other)
        self.reject("duplicate identity")

    def test_duplicate_deployment_slot(self):
        other = deepcopy(self.data["deployments"][0])
        other["deployment_id"] = "new-id"
        self.data["deployments"].append(other)
        self.reject("duplicate identity")

    def test_deployment_site_links(self):
        self.data["deployments"][0]["site_ids"] = ["research-a", "research-a"]
        self.reject("duplicate site link")
        self.data["deployments"][0]["site_ids"] = ["missing"]
        self.reject("unknown or duplicate")

    def test_local_production_rejected(self):
        self.data["deployments"][0]["provider"] = "local"
        self.reject("local production")

    def test_domain_normalization_and_unassigned(self):
        self.assertEqual(hostname("EXAMPLE.COM."), "example.com")
        self.assertEqual(normalize(self.data)["domains"][-1]["site_ids"], [])
        self.data["domains"].append({"domain_name": "EXAMPLE.COM.", "site_ids": []})
        self.reject("collision")

    def test_domain_link_requires_site(self):
        self.data["domains"][0]["site_ids"] = ["missing"]
        self.reject("unknown or duplicate")

    def test_shared_source_casefold_and_revision(self):
        self.assertEqual(statistics(self.data)["counts"]["repositories"], 2)
        self.data["sites"][1]["manifest"]["source"]["revision"] = "c" * 40
        counts = statistics(self.data)["counts"]
        self.assertEqual(counts["repositories"], 2)
        self.assertEqual(counts["git_revisions"], 3)

    def test_bundle_not_a_repository(self):
        self.data["sites"][2]["manifest"]["source"].update(
            kind="bundle", repository=None, revision=None, bundle_sha256="f" * 64)
        counts = statistics(self.data)["counts"]
        self.assertEqual(counts["repositories"], 1)
        self.assertEqual(counts["source_bundles"], 1)

    def test_legacy_inert_import(self):
        legacy = legacy_snapshot("2026-12-15T00:00:00Z")
        self.assertEqual([s["manifest"]["site_id"] for s in legacy["sites"]], ["gwsm", "theory-interface"])
        self.assertEqual(legacy["endpoints"], [])
        self.assertEqual(legacy["deployments"], [])
        self.assertEqual(statistics(legacy)["counts"]["websites"], 2)
        self.assertEqual(statistics(legacy)["counts"]["repositories"], 1)
        self.assertIsNone(statistics(legacy)["verified_live_websites"])

    def test_cli_stats_and_resolve(self):
        for action, args in (("stats", []), ("resolve", ["old-a"])):
            result = subprocess.run([sys.executable, "-m", "core.registry.model", action, str(FIXTURE), *args],
                                    cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            if action == "stats":
                self.assertEqual(data["counts"]["websites"], 3)
            else:
                self.assertEqual(data, {"site_id": "research-a"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
