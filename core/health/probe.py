"""K10 scoped, credential-free HTTPS HEAD observation.

Trusted local operator only. No redirects, proxies, arbitrary ports, private IPs,
payload downloads, or website mutation. A response is not a health attestation.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import urlsplit

from core.discovery.engine import digest
from core.registry.model import endpoint_url, identity, normalize, timestamp

SCOPE = "evesite-forge/health-scope/v1"
PLAN = "evesite-forge/health-plan/v1"
MAX_ENDPOINTS = 50
MAX_PER_HOST = 4
MAX_ADDRESSES = 16
MAX_HEADER = 16384
MAX_SCOPE_SECONDS = 30 * 86400
V6_GLOBAL = ipaddress.ip_network("2000::/3")
BLOCK_V6 = tuple(ipaddress.ip_network(x) for x in ("2001::/23", "2001:db8::/32", "2002::/16", "3fff::/20"))
BLOCK_V4 = tuple(ipaddress.ip_network(x) for x in ("192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15"))
STATUS_LINE = re.compile(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [\x20-\x7e]*)?")


class HealthError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise HealthError(reason)


def shape(value, keys, where):
    check(isinstance(value, dict) and set(value) == set(keys.split()),
          f"{where}: missing or unknown fields")


def bounded(value, low, high, where):
    check(type(value) is int and low <= value <= high, f"{where}: integer outside bounds")
    return value


def instant(value):
    timestamp(value, "health time")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scoped_url(raw):
    url, host = endpoint_url(raw)
    parts = urlsplit(url)
    check(parts.scheme == "https" and parts.port is None, "only HTTPS on port 443 supported")
    check(not any(host == suffix or host.endswith("." + suffix)
                  for suffix in ("localhost", "local", "internal", "home.arpa", "onion", "invalid", "test")),
          "special-use hostname forbidden")
    return url, host, parts.path


def normalize_scope(value):
    shape(value, "schema_version scope_id vantage_id valid_from expires_at timeout_seconds min_interval_seconds max_age_seconds endpoints", "scope")
    check(value["schema_version"] == SCOPE, "unsupported health scope")
    identity(value["scope_id"], "scope_id")
    identity(value["vantage_id"], "vantage_id")
    start, end = instant(value["valid_from"]), instant(value["expires_at"])
    check(timedelta(0) < end - start <= timedelta(seconds=MAX_SCOPE_SECONDS), "scope lifetime outside bounds")
    bounded(value["timeout_seconds"], 1, 10, "timeout_seconds")
    bounded(value["min_interval_seconds"], 30, 3600, "min_interval_seconds")
    bounded(value["max_age_seconds"], 30, 86400, "max_age_seconds")
    endpoints = value["endpoints"]
    check(isinstance(endpoints, list) and 1 <= len(endpoints) <= MAX_ENDPOINTS, "bounded endpoint scope required")
    seen, counts, result = set(), Counter(), []
    for row in endpoints:
        shape(row, "site_id url", "endpoint scope")
        sid = identity(row["site_id"], "site_id")
        url, host, _ = scoped_url(row["url"])
        check(url not in seen, "duplicate scoped endpoint")
        seen.add(url)
        counts[host] += 1
        check(counts[host] <= MAX_PER_HOST, "per-host endpoint cap exceeded")
        result.append({"site_id": sid, "url": url})
    return {**value, "endpoints": sorted(result, key=lambda x: x["url"])}


def active(scope, now):
    current = instant(now)
    return instant(scope["valid_from"]) <= current < instant(scope["expires_at"])


def make_plan(snapshot, scope):
    """Validate full scope against exact K02 registry endpoints, before any DNS."""
    registry, scope = normalize(snapshot), normalize_scope(scope)
    sites = {r["manifest"]["site_id"]: r["manifest"] for r in registry["sites"]}
    endpoints = {r["url"]: r for r in registry["endpoints"]}
    for row in scope["endpoints"]:
        record = endpoints.get(row["url"])
        check(record is not None and record["site_id"] == row["site_id"], "endpoint outside registered site scope")
        manifest = sites[row["site_id"]]
        check(record["audience"] == "public" and manifest["classification"]["audience"] == "public",
              "nonpublic endpoint/site forbidden")
        check(record["kind"] in ("canonical", "alias", "service"), "preview endpoint forbidden")
        check(manifest["lifecycle"] in ("reference", "operating", "maintenance"),
              "site lifecycle outside monitoring scope")
    body = {"schema_version": PLAN, "scope": scope, "scope_sha256": digest(scope),
            "registry_sha256": digest(registry), "method": "HEAD", "redirects": False,
            "scope_is_operator_declaration": True, "grants_management_or_release_authority": False}
    return {**body, "plan_id": digest(body)}


def public_address(value):
    """Conservative global-unicast policy. Deny special and transition ranges."""
    try:
        addr = ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise HealthError("invalid DNS address") from None
    check(addr.is_global and not (addr.is_private or addr.is_loopback or addr.is_link_local
          or addr.is_multicast or addr.is_unspecified or addr.is_reserved),
          "nonpublic address forbidden")
    if addr.version == 4:
        check(not any(addr in net for net in BLOCK_V4), "special IPv4 range forbidden")
    else:
        check(addr in V6_GLOBAL and not any(addr in net for net in BLOCK_V6)
              and addr.ipv4_mapped is None and getattr(addr, "scope_id", None) is None,
              "special IPv6 range forbidden")
    return addr


def resolve_public(host, resolver=None):
    resolver = resolver or socket.getaddrinfo
    # Absolute name: do not expand via DNS search suffixes.
    rows = resolver(host + ".", 443, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    check(isinstance(rows, (list, tuple)) and 1 <= len(rows) <= MAX_ADDRESSES, "DNS address count outside bounds")
    addresses = set()
    for family, socktype, proto, _, sockaddr in rows:
        check(family in (socket.AF_INET, socket.AF_INET6) and socktype == socket.SOCK_STREAM
              and proto == socket.IPPROTO_TCP, "unsupported DNS response")
        check(sockaddr[1] == 443, "unexpected DNS port")
        if family == socket.AF_INET6:
            check(len(sockaddr) == 4 and sockaddr[2:] == (0, 0), "scoped IPv6 forbidden")
        addr = public_address(sockaddr[0])
        check(addr.version == (4 if family == socket.AF_INET else 6), "DNS address family mismatch")
        addresses.add(addr)
    # One deterministic attempt, no address fallback or retries.
    return sorted(addresses, key=lambda a: (a.version, int(a)))[0]


def remaining(deadline):
    duration = deadline - time.monotonic()
    if duration <= 0:
        raise TimeoutError("probe deadline")
    return duration


def parse_headers(raw):
    check(b"\r\n\r\n" in raw, "incomplete HTTP headers")
    head = raw.split(b"\r\n\r\n", 1)[0]
    lines = head.split(b"\r\n")
    match = STATUS_LINE.fullmatch(lines[0])
    check(match is not None, "invalid HTTP response status")
    status = int(match[1])
    check(200 <= status <= 599, "interim HTTP response unsupported")
    # No header value is interpreted, returned or stored, including Location.
    return status


def request_head(host, path, address, deadline):
    """Connect directly to one checked numeric address; TLS verifies original host."""
    address = public_address(address)
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    sockaddr = (str(address), 443) if address.version == 4 else (str(address), 443, 0, 0)
    with socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP) as raw:
        raw.settimeout(remaining(deadline))
        raw.connect(sockaddr)
        check(ipaddress.ip_address(raw.getpeername()[0]) == address, "peer address mismatch")
        context = ssl.create_default_context()
        raw.settimeout(remaining(deadline))
        with context.wrap_socket(raw, server_hostname=host) as secure:
            message = (f"HEAD {path} HTTP/1.1\r\nHost: {host}\r\n"
                       "User-Agent: EveSite-Forge-Health-K10\r\n"
                       "Accept: */*\r\nConnection: close\r\n\r\n").encode("ascii")
            secure.settimeout(remaining(deadline))
            secure.sendall(message)
            data = bytearray()
            while b"\r\n\r\n" not in data:
                check(len(data) < MAX_HEADER, "HTTP header budget exceeded")
                secure.settimeout(remaining(deadline))
                chunk = secure.recv(min(4096, MAX_HEADER - len(data)))
                check(bool(chunk), "incomplete HTTP response")
                data.extend(chunk)
            return parse_headers(bytes(data))


def classify(status):
    check(type(status) is int and 200 <= status <= 599, "invalid final HTTP status")
    if 200 <= status < 300:
        return "http-success"
    if 300 <= status < 400:
        return "http-redirect"
    if status in (401, 403):
        return "http-restricted"
    if status in (404, 410):
        return "http-not-found"
    if status == 429:
        return "http-rate-limited"
    if status in (405, 501):
        return "head-unsupported"
    if 500 <= status < 600:
        return "http-server-error"
    return "http-other-error"


FAILURES = {"dns-error", "address-policy-blocked", "tls-error", "timeout",
            "network-error", "protocol-error", "scope-expired"}


def result(outcome, status=None):
    if status is None:
        check(isinstance(outcome, str) and outcome in FAILURES, "invalid probe outcome")
    else:
        check(outcome == classify(status), "outcome/status mismatch")
    return {"outcome": outcome, "http_status": status}


class HTTPSProbe:
    """Only use after make_plan and active() checks at the operator boundary."""
    def probe(self, url, timeout_seconds):
        _, host, path = scoped_url(url)
        bounded(timeout_seconds, 1, 10, "timeout_seconds")
        deadline = time.monotonic() + timeout_seconds
        try:
            address = resolve_public(host)
        except socket.gaierror:
            return result("dns-error")
        except TimeoutError:
            return result("timeout")
        except HealthError:
            return result("address-policy-blocked")
        except OSError:
            return result("dns-error")
        try:
            status = request_head(host, path, address, deadline)
            return result(classify(status), status)
        except ssl.SSLError:
            return result("tls-error")
        except TimeoutError:
            return result("timeout")
        except HealthError:
            return result("protocol-error")
        except OSError:
            return result("network-error")
