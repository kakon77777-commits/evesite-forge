from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.manifest.contract import load_json
from core.registry.model import RegistryError
from core.discovery.engine import (DiscoveryError, GitHubReader, NoRedirect, ReadError,
                                   import_capture, import_urls, scan, scope_check)

FIXTURE = ROOT / "examples/discovery/synthetic-github-capture.json"
URL_FIXTURE = ROOT / "examples/discovery/synthetic-url-intake.json"
REGISTRY = ROOT / "examples/registry/synthetic-registry.json"
AT = "2026-12-15T00:00:00Z"


class FakeReader:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, params))
        if not self.responses:
            raise AssertionError("unexpected network call")
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return deepcopy(value)


class DiscoveryContract(unittest.TestCase):
    def setUp(self):
        self.capture = load_json(FIXTURE)
        self.registry = load_json(REGISTRY)

    def report(self):
        return import_capture(self.capture, self.registry)

    def test_candidate_counts_and_absence_not_live(self):
        result = self.report()
        self.assertEqual(result["counts"], {"observations": 3, "candidates": 2,
                                           "candidate_urls": 2, "url_collisions": 1})
        self.assertIsNone(result["verified_live_sites"])
        self.assertFalse(result["grants_management_or_release_authority"])
        self.assertTrue(all(c["status"] == "needs-review" for c in result["candidates"]))

    def test_exact_endpoint_and_source_matches_are_hints(self):
        result = self.report()
        first, second = result["candidates"]
        self.assertEqual(first["matches"]["source_site_ids"], ["research-a", "research-b"])
        self.assertEqual(first["matches"]["endpoint_site_ids"], ["research-a"])
        self.assertEqual(second["matches"]["source_site_ids"], ["product-c"])
        self.assertTrue(first["conflicting_url_claim"])
        self.assertTrue(second["conflicting_url_claim"])

    def test_deterministic_order_and_evidence(self):
        original = deepcopy(self.capture)
        first = self.report()
        self.assertEqual(self.capture, original)
        self.capture["repositories"].reverse()
        self.assertEqual(first, self.report())
        ids = {e["evidence_id"] for e in first["observations"]}
        self.assertTrue(all(len(eid) == 64 for eid in ids))
        self.assertTrue(all(set(c["evidence_ids"]) <= ids for c in first["candidates"]))

    def test_time_changes_evidence_id(self):
        first = self.report()
        self.capture["recorded_at"] = "2026-12-15T00:00:01Z"
        second = self.report()
        self.assertEqual([c["candidate_id"] for c in first["candidates"]],
                         [c["candidate_id"] for c in second["candidates"]])
        self.assertTrue({e["evidence_id"] for e in first["observations"]}.isdisjoint(
            {e["evidence_id"] for e in second["observations"]}))

    def test_duplicate_metadata_dedup(self):
        self.capture["repositories"].append(deepcopy(self.capture["repositories"][0]))
        self.assertEqual(self.report()["counts"]["observations"], 3)

    def test_conflicting_duplicate_rejected(self):
        row = deepcopy(self.capture["repositories"][0])
        row["homepage"] = "https://example.org/"
        self.capture["repositories"].append(row)
        with self.assertRaisesRegex(RegistryError, "conflicting duplicate"):
            self.report()

    def test_repository_name_id_conflict(self):
        row = deepcopy(self.capture["repositories"][0])
        row["id"] = 999
        self.capture["repositories"].append(row)
        with self.assertRaisesRegex(RegistryError, "name/ID conflict"):
            self.report()

    def test_out_of_scope_rejected(self):
        self.capture["repositories"][0]["full_name"] = "other-org/site-source"
        with self.assertRaisesRegex(RegistryError, "out-of-scope"):
            self.report()

    def test_exact_coverage_requires_all(self):
        self.capture["repositories"].pop()
        with self.assertRaisesRegex(RegistryError, "coverage not satisfied"):
            self.report()

    def test_private_repo_metadata_is_not_permission(self):
        second = self.report()["candidates"][1]
        self.assertEqual(second["repository"], "example-org/product-source")
        self.assertEqual(second["status"], "needs-review")

    def test_unsupported_homepage_does_not_echo(self):
        self.capture["repositories"][1]["homepage"] = "https://user:secret@example.com/?token=private"
        result = self.report()
        text = json.dumps(result)
        self.assertNotIn("secret", text)
        self.assertNotIn("token=private", text)
        self.assertIn("repository-homepage-unsupported", result["candidates"][1]["signals"])

    def test_pages_unavailable_is_not_negative(self):
        self.capture["pages"][0].update(status="unavailable", html_url=None)
        c = self.report()["candidates"][0]
        self.assertIn("github-pages-flag", c["signals"])
        self.assertNotIn("github-pages-settings", c["signals"])

    def test_pages_flag_does_not_invent_url(self):
        self.capture["repositories"][0]["homepage"] = None
        self.capture["pages"] = []
        self.assertEqual(self.report()["candidates"][0]["urls"], [])

    def test_pages_record_requires_explicit_scope(self):
        self.capture["scope"]["pages_details"] = False
        with self.assertRaisesRegex(RegistryError, "unexpected Pages record"):
            self.report()

    def test_scope_bounds_and_duplicates(self):
        scope = self.capture["scope"]
        scope["max_pages"] = 21
        with self.assertRaises(RegistryError):
            scope_check(scope)
        scope["max_pages"] = 2
        scope["repositories"].append(scope["repositories"][0].upper())
        with self.assertRaisesRegex(RegistryError, "duplicate repository"):
            scope_check(scope)

    def test_exact_scan_only_allowed_paths(self):
        rows = self.capture["repositories"]
        reader = FakeReader([rows[2], rows[1], rows[0], {"html_url": "https://example.net/research-a"}])
        result = scan(self.capture["scope"], reader, self.registry, clock=lambda: AT)
        self.assertEqual([p for p, _ in reader.calls],
                         ["/repos/example-org/empty-source", "/repos/example-org/product-source",
                          "/repos/example-org/site-source", "/repos/example-org/site-source/pages"])
        self.assertEqual(result["coverage"]["status"], "exact-complete")
        self.assertEqual(result["coverage"]["basis"], "transport")
        self.assertEqual(result["counts"]["candidates"], 2)

    def test_exact_scan_rejects_mismatched_response(self):
        reader = FakeReader([self.capture["repositories"][0]])
        with self.assertRaisesRegex(RegistryError, "identity mismatch"):
            scan(self.capture["scope"], reader, clock=lambda: AT)

    def test_read_failure_partial_without_retry(self):
        reader = FakeReader([ReadError(403)])
        report = scan(self.capture["scope"], reader, clock=lambda: AT)
        self.assertEqual(report["coverage"]["status"], "partial")
        self.assertEqual(len(reader.calls), 1)
        self.assertIsNone(report["verified_live_sites"])

    def owner_scope(self):
        return {**self.capture["scope"], "mode": "owner", "owner": "example-org",
                "owner_type": "organization", "repositories": [], "pages_details": False,
                "page_size": 2, "max_pages": 2}

    def test_owner_scan_exhaustion(self):
        rows = self.capture["repositories"]
        reader = FakeReader([rows[:2], rows[2:]])
        result = scan(self.owner_scope(), reader, clock=lambda: AT)
        self.assertEqual(result["coverage"]["status"], "listing-exhausted")
        self.assertEqual(reader.calls[1], ("/orgs/example-org/repos", {"type": "all", "per_page": 2, "page": 2}))
        self.assertEqual(result["coverage"]["visibility_completeness"], "unknown")

    def test_owner_scan_cap(self):
        reader = FakeReader([self.capture["repositories"][:2]])
        result = scan({**self.owner_scope(), "max_repositories": 1}, reader, clock=lambda: AT)
        self.assertEqual(result["coverage"]["status"], "capped")
        self.assertEqual(result["coverage"]["repository_count"], 1)
        self.assertEqual(len(reader.calls), 1)

    def test_owner_scan_rejects_foreign_repo(self):
        row = deepcopy(self.capture["repositories"][0])
        row["full_name"] = "foreign-org/site-source"
        with self.assertRaisesRegex(RegistryError, "outside scope"):
            scan(self.owner_scope(), FakeReader([[row]]), clock=lambda: AT)

    def test_url_intake_dedup_and_match(self):
        result = import_urls(load_json(URL_FIXTURE), self.registry)
        self.assertEqual(result["counts"]["candidates"], 2)
        matched = next(c for c in result["candidates"] if c["urls"] == ["https://example.com/a/"])
        self.assertEqual(matched["matches"]["endpoint_site_ids"], ["research-a"])

    def test_url_intake_rejects_unlisted_host(self):
        intake = load_json(URL_FIXTURE)
        intake["urls"].append("https://sub.example.com/")
        with self.assertRaisesRegex(RegistryError, "outside explicit scope"):
            import_urls(intake)

    def test_transport_blocks_nonmetadata_routes(self):
        reader = GitHubReader("synthetic-token")
        with patch.object(reader.opener, "open") as open_mock:
            for path in ("https://evil.example/", "//evil.example/", "/repos/a/b/actions", "/user"):
                with self.subTest(path=path), self.assertRaises(RegistryError):
                    reader.get(path)
            open_mock.assert_not_called()

    def test_redirect_refused(self):
        from urllib.error import HTTPError
        from urllib.request import Request
        request = Request("https://api.github.com/repos/a/b")
        with self.assertRaises(HTTPError):
            NoRedirect().redirect_request(request, None, 302, "Found", {}, "https://evil.example/")

    def test_cli_import(self):
        result = subprocess.run([sys.executable, "-m", "core.discovery.engine", "import-github",
                                 str(FIXTURE), "--registry", str(REGISTRY)], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["counts"]["candidates"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
