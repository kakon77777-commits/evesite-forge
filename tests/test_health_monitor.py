from copy import deepcopy
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.health import probe as h, ledger as l
from core.manifest.contract import load_json

REGISTRY = ROOT / "examples/registry/synthetic-registry.json"
SCOPE = ROOT / "examples/health/synthetic-scope.json"
AT = "2026-12-15T01:00:00Z"
NEXT = "2026-12-15T01:01:00Z"
STALE = "2026-12-15T01:05:00Z"


class FakeProbe:
    def __init__(self, results=None):
        self.calls = []
        self.results = iter(results if results is not None else [h.result("http-success", 200), h.result("http-server-error", 503)])

    def probe(self, url, timeout_seconds):
        self.calls.append((url, timeout_seconds))
        value = next(self.results)
        if isinstance(value, Exception):
            raise value
        return value


class ScopeAndTransport(unittest.TestCase):
    def setUp(self):
        self.snapshot = load_json(REGISTRY)
        self.scope = load_json(SCOPE)

    def plan(self):
        return h.make_plan(self.snapshot, self.scope)

    def test_plan_exact_registered_scope(self):
        plan = self.plan()
        self.assertEqual(plan["method"], "HEAD")
        self.assertFalse(plan["redirects"])
        self.assertFalse(plan["grants_management_or_release_authority"])
        self.assertEqual(len(plan["scope"]["endpoints"]), 2)
        self.assertEqual(self.plan(), plan)

    def test_scope_order_canonical(self):
        first = self.plan()
        self.scope["endpoints"].reverse()
        self.assertEqual(self.plan(), first)

    def test_unregistered_url_rejected(self):
        self.scope["endpoints"][0]["url"] = "https://example.com/unknown/"
        with self.assertRaisesRegex(h.HealthError, "outside registered"):
            self.plan()

    def test_wrong_site_rejected(self):
        self.scope["endpoints"][0]["site_id"] = "research-b"
        with self.assertRaisesRegex(h.HealthError, "outside registered"):
            self.plan()

    def test_private_preview_rejected(self):
        self.scope["endpoints"][0]["url"] = "https://preview.example.com/a/"
        with self.assertRaisesRegex(h.HealthError, "nonpublic"):
            self.plan()

    def test_public_preview_still_rejected(self):
        self.scope["endpoints"][0]["url"] = "https://preview.example.com/a/"
        self.snapshot["endpoints"][2]["audience"] = "public"
        with self.assertRaisesRegex(h.HealthError, "preview endpoint"):
            self.plan()

    def test_candidate_lifecycle_rejected(self):
        self.snapshot["sites"][0]["manifest"]["lifecycle"] = "candidate"
        with self.assertRaisesRegex(h.HealthError, "lifecycle"):
            self.plan()

    def test_duplicate_normalized_url_rejected(self):
        self.scope["endpoints"].append({"site_id":"research-a","url":"HTTPS://EXAMPLE.COM:443/a/"})
        with self.assertRaisesRegex(h.HealthError, "duplicate"):
            self.plan()

    def test_scope_lifetime_and_timeout_bounds(self):
        for field, value in (("timeout_seconds", 11), ("timeout_seconds", True),
                             ("min_interval_seconds", 0), ("max_age_seconds", 86401),
                             ("expires_at", "2027-02-01T00:00:00Z")):
            with self.subTest(field=field):
                scope = deepcopy(self.scope)
                scope[field] = value
                with self.assertRaises(h.HealthError):
                    h.normalize_scope(scope)

    def test_scope_active_expiry_exclusive(self):
        scope = h.normalize_scope(self.scope)
        self.assertTrue(h.active(scope, AT))
        self.assertFalse(h.active(scope, scope["expires_at"]))

    def test_special_url_rejected_before_dns(self):
        for url in ("http://example.com/", "https://example.com:8443/",
                    "https://host.local/", "https://host.home.arpa/", "https://host.internal/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                h.scoped_url(url)

    def test_ip_policy(self):
        for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1",
                   "192.0.0.9", "198.18.0.1", "224.0.0.1", "0.0.0.0", "::1",
                   "::ffff:8.8.8.8", "64:ff9b::808:808", "2002:808:808::1", "fc00::1", "ff02::1"):
            with self.subTest(ip=ip), self.assertRaises(h.HealthError):
                h.public_address(ip)
        self.assertEqual(str(h.public_address("8.8.8.8")), "8.8.8.8")
        self.assertEqual(str(h.public_address("2606:4700:4700::1111")), "2606:4700:4700::1111")

    def dns_row(self, ip):
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip,443))

    def test_mixed_public_private_dns_fails_closed(self):
        with self.assertRaisesRegex(h.HealthError, "nonpublic"):
            h.resolve_public("example.com", lambda *args: [self.dns_row("8.8.8.8"), self.dns_row("127.0.0.1")])

    def test_resolution_absolute_name_and_deterministic_address(self):
        calls = []
        def resolver(*args):
            calls.append(args)
            return [self.dns_row("8.8.8.8"), self.dns_row("1.1.1.1")]
        self.assertEqual(str(h.resolve_public("example.com", resolver)), "1.1.1.1")
        self.assertEqual(calls[0][0:2], ("example.com.",443))

    def test_dns_count_limit(self):
        with self.assertRaisesRegex(h.HealthError, "count"):
            h.resolve_public("example.com", lambda *args: [self.dns_row("8.8.8.8")] * 17)

    def test_dns_block_prevents_connection(self):
        with patch.object(h, "resolve_public", side_effect=h.HealthError("blocked")), patch.object(h, "request_head") as head:
            self.assertEqual(h.HTTPSProbe().probe("https://example.com/", 3), h.result("address-policy-blocked"))
            head.assert_not_called()

    def test_transport_one_pinned_attempt_no_redirect(self):
        ip = ipaddress.ip_address("8.8.8.8")
        with patch.object(h, "resolve_public", return_value=ip), patch.object(h, "request_head", return_value=302) as head:
            value = h.HTTPSProbe().probe("https://example.com/a/", 3)
            self.assertEqual(value, h.result("http-redirect", 302))
            self.assertEqual(head.call_count, 1)
            self.assertEqual(head.call_args.args[:3], ("example.com", "/a/", ip))

    def test_transport_error_classes(self):
        for error, outcome in ((ssl.SSLError("TLS"), "tls-error"), (TimeoutError(), "timeout"),
                               (OSError("network"), "network-error"), (h.HealthError("header"), "protocol-error")):
            with self.subTest(outcome=outcome), patch.object(h, "resolve_public", return_value=ipaddress.ip_address("8.8.8.8")), patch.object(h, "request_head", side_effect=error):
                self.assertEqual(h.HTTPSProbe().probe("https://example.com/", 3), h.result(outcome))
        with patch.object(h, "resolve_public", side_effect=socket.gaierror()):
            self.assertEqual(h.HTTPSProbe().probe("https://example.com/", 3), h.result("dns-error"))

    def test_http_outcome_classes(self):
        for code, outcome in ((200,"http-success"), (204,"http-success"), (301,"http-redirect"),
                              (403,"http-restricted"), (404,"http-not-found"), (429,"http-rate-limited"),
                              (405,"head-unsupported"), (501,"head-unsupported"), (503,"http-server-error"),
                              (418,"http-other-error")):
            self.assertEqual(h.classify(code), outcome)
        with self.assertRaises(h.HealthError):
            h.result("http-success", 503)

    def test_header_parser_ignores_location_and_body(self):
        self.assertEqual(h.parse_headers(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1/\r\n\r\n"), 302)
        for raw in (b"HTTP/1.1 100 Continue\r\n\r\n", b"HTTP/1.1 200 OK\r\n", b"not HTTP\r\n\r\n"):
            with self.subTest(raw=raw), self.assertRaises(h.HealthError):
                h.parse_headers(raw)

    def test_socket_direct_address_tls_hostname_and_head(self):
        from unittest.mock import MagicMock
        raw, secure, context = MagicMock(), MagicMock(), MagicMock()
        raw.__enter__.return_value = raw
        raw.getpeername.return_value = ("8.8.8.8",443)
        secure.__enter__.return_value = secure
        secure.recv.return_value = b"HTTP/1.1 204 No Content\r\n\r\n"
        context.wrap_socket.return_value = secure
        with patch.object(h.socket, "socket", return_value=raw), patch.object(h.ssl, "create_default_context", return_value=context), patch.object(h, "remaining", return_value=2):
            self.assertEqual(h.request_head("example.com", "/a/", ipaddress.ip_address("8.8.8.8"), 0), 204)
        raw.connect.assert_called_once_with(("8.8.8.8",443))
        context.wrap_socket.assert_called_once_with(raw, server_hostname="example.com")
        message = secure.sendall.call_args.args[0]
        self.assertIn(b"HEAD /a/ HTTP/1.1\r\nHost: example.com\r\n", message)
        self.assertNotIn(b"Authorization:", message)

    def test_peer_mismatch_refused_before_tls(self):
        from unittest.mock import MagicMock
        raw = MagicMock()
        raw.__enter__.return_value = raw
        raw.getpeername.return_value = ("127.0.0.1",443)
        with patch.object(h.socket, "socket", return_value=raw), patch.object(h, "remaining", return_value=2), patch.object(h.ssl,"create_default_context") as tls:
            with self.assertRaisesRegex(h.HealthError, "peer address"):
                h.request_head("example.com", "/", ipaddress.ip_address("8.8.8.8"), 0)
            tls.assert_not_called()


class HealthPersistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "health.sqlite3"
        self.ledger = l.HealthLedger(self.path, create=True)
        self.addCleanup(self.ledger.close)
        self.snapshot = load_json(REGISTRY)
        self.scope = load_json(SCOPE)

    def run_probe(self, at=AT, transport=None):
        return self.ledger.run(self.snapshot, self.scope, execute=True,
                               transport=transport or FakeProbe(), clock=lambda: at)

    def test_explicit_execute_required(self):
        fake = FakeProbe()
        with self.assertRaisesRegex(h.HealthError, "execution flag"):
            self.ledger.run(self.snapshot, self.scope, transport=fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.ledger.history(), [])

    def test_full_scope_preflight_before_any_probe(self):
        self.scope["endpoints"][1]["url"] = "https://example.org/unknown/"
        fake = FakeProbe()
        with self.assertRaises(h.HealthError):
            self.run_probe(transport=fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.ledger.history(), [])

    def test_expired_scope_rejected(self):
        with self.assertRaisesRegex(h.HealthError, "not active"):
            self.run_probe("2026-12-16T00:00:00Z")
        self.assertEqual(self.ledger.history(), [])

    def test_completed_run_observations_persist(self):
        record = self.run_probe()
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["observed_counts"], {"http-server-error":1,"http-success":1})
        self.assertIsNone(record["verified_live_websites"])
        with l.HealthLedger(self.path) as other:
            self.assertEqual(other.get_run(record["run_id"]), record)
        for row in record["observations"]:
            self.assertIsNone(row["verified_service_health"])
            self.assertIsNone(row["verified_deployed_version"])

    def test_cooldown_shared_across_scope_and_connections(self):
        self.run_probe()
        self.scope["scope_id"] = "other-scope"
        fake = FakeProbe()
        with l.HealthLedger(self.path) as other, self.assertRaisesRegex(h.HealthError, "cooldown"):
            other.run(self.snapshot, self.scope, execute=True, transport=fake, clock=lambda:"2026-12-15T01:00:10Z")
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(self.ledger.history()), 1)

    def test_cooldown_allows_later_run(self):
        self.run_probe()
        second = self.run_probe(NEXT, FakeProbe([h.result("timeout"),h.result("http-success",200)]))
        self.assertEqual(second["observed_counts"], {"http-success":1,"timeout":1})
        self.assertEqual(len(self.ledger.history()), 2)

    def test_freshness_and_unknown(self):
        self.assertEqual(self.ledger.summary(self.snapshot,self.scope,as_of=AT)["freshness_counts"], {"unobserved":2})
        self.run_probe()
        fresh = self.ledger.summary(self.snapshot,self.scope,as_of=AT)
        self.assertEqual(fresh["freshness_counts"], {"fresh":2})
        self.assertEqual(fresh["fresh_outcome_counts"], {"http-server-error":1,"http-success":1})
        stale = self.ledger.summary(self.snapshot,self.scope,as_of=STALE)
        self.assertEqual(stale["freshness_counts"], {"stale":2})
        self.assertEqual(stale["fresh_outcome_counts"], {})
        self.assertTrue(all(v["current_observed_outcome"] is None for v in stale["endpoints"]))
        self.assertIsNone(stale["verified_live_websites"])

    def test_snapshot_and_scope_change_invalidate_current_view(self):
        self.run_probe()
        changed = deepcopy(self.snapshot)
        changed["as_of"] = NEXT
        self.assertEqual(self.ledger.summary(changed,self.scope,as_of=AT)["freshness_counts"], {"unobserved":2})
        self.scope["vantage_id"] = "other-vantage"
        self.assertEqual(self.ledger.summary(self.snapshot,self.scope,as_of=AT)["freshness_counts"], {"unobserved":2})

    def test_as_of_does_not_use_future_observation(self):
        self.run_probe()
        self.assertEqual(self.ledger.summary(self.snapshot,self.scope,as_of="2026-12-15T00:59:59Z")["freshness_counts"],
                         {"unobserved":2})

    def test_scope_expiry_mid_batch_no_second_request(self):
        end = self.scope["expires_at"]
        clock = iter([AT, AT, AT, end, end])
        fake = FakeProbe([h.result("http-success",200)])
        result = self.ledger.run(self.snapshot,self.scope,execute=True,transport=fake,clock=lambda:next(clock))
        self.assertEqual(len(fake.calls),1)
        self.assertEqual(result["observed_counts"], {"http-success":1,"scope-expired":1})
        self.assertFalse(result["observations"][1]["attempted"])

    def test_incomplete_run_keeps_observed_evidence(self):
        fake = FakeProbe([h.result("http-success",200),RuntimeError("simulated interruption")])
        with self.assertRaises(RuntimeError):
            self.run_probe(transport=fake)
        row = self.ledger.history()[0]
        result = self.ledger.get_run(row["run_id"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(len(result["observations"]),1)
        self.assertEqual(self.ledger.summary(self.snapshot,self.scope,as_of=AT)["freshness_counts"],
                         {"fresh":1,"unobserved":1})

    def test_integrity_tamper_detected(self):
        record = self.run_probe()
        self.ledger.db.execute("UPDATE observations SET body='{}' WHERE run_id=?", (record["run_id"],))
        with self.assertRaises(h.HealthError):
            self.ledger.get_run(record["run_id"])

    def test_no_production_claim_or_remediation(self):
        self.run_probe()
        result = self.ledger.summary(self.snapshot,self.scope,as_of=AT)
        self.assertFalse(result["automatic_remediation_enabled"])
        self.assertIsNone(result["verified_deployed_version"])

    def test_database_inside_checkout_rejected(self):
        with self.assertRaisesRegex(ValueError, "outside the source"):
            l.HealthLedger(ROOT / "forbidden-k10.sqlite3", create=True)

    def test_cli_plan_summary_no_network(self):
        for command in ("plan","summary"):
            args = [sys.executable,"-m","core.health.ledger","--db",str(self.path),command,
                    "--registry",str(REGISTRY),"--scope",str(SCOPE)]
            if command == "summary":
                args += ["--as-of",AT]
            proc = subprocess.run(args,cwd=ROOT,capture_output=True,text=True,timeout=30)
            self.assertEqual(proc.returncode,0,proc.stderr)
            value = json.loads(proc.stdout)
            self.assertIn("plan_id",value)
        self.assertEqual(self.ledger.history(),[])


if __name__ == "__main__":
    unittest.main(verbosity=2)
