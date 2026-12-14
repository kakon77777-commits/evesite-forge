"""K11 resource inventory and read-only evidence-based summaries.

All imported evidence is unattested. No DNS/TLS/registrar/billing network calls,
renewals, purchases, DNS writes, certificate issuance, or payment authority.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from fractions import Fraction
import ipaddress
import re
from urllib.parse import urlsplit

from core.discovery.engine import digest
from core.health.probe import instant, utc_now
from core.registry.model import endpoint_url, hostname, identity, normalize

VERSION = "evesite-forge/resource-snapshot/v1"
SUMMARY = "evesite-forge/resource-summary/v1"
CURRENCIES = {"TWD": 2, "USD": 2, "EUR": 2, "GBP": 2, "JPY": 0, "CNY": 2,
              "HKD": 2, "CAD": 2, "AUD": 2, "SGD": 2, "KRW": 0, "CHF": 2}
MAX_ROWS = 5000
MAX_MINOR = 10**12
TYPES = {"A", "AAAA", "CNAME", "NS", "MX"}
HEX = re.compile(r"[0-9a-f]{64}")


class ResourceError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise ResourceError(reason)


def shape(value, keys, where):
    check(isinstance(value, dict) and set(value) == set(keys.split()),
          f"{where}: missing or unknown fields")


def rows(value, where, maximum=MAX_ROWS):
    check(isinstance(value, list) and len(value) <= maximum, f"{where}: bounded array required")
    return value


def integer(value, low, high, where):
    check(type(value) is int and low <= value <= high, f"{where}: integer outside bounds")
    return value


def enum(value, values, where):
    check(isinstance(value, str) and value in values, f"{where}: invalid enum")
    return value


def evidence(value, as_of):
    shape(value, "source_kind source_ref observed_at", "evidence")
    enum(value["source_kind"], {"manual", "registrar-export", "dns-export", "tls-export", "billing-export",
                               "local-observation", "synthetic"}, "evidence.source_kind")
    identity(value["source_ref"], "evidence.source_ref")
    check(instant(value["observed_at"]) <= instant(as_of), "evidence cannot postdate snapshot")
    return dict(value)


def unique(table, key, value, where):
    check(key not in table, f"{where}: duplicate identity")
    table[key] = value


def registry_refs(snapshot):
    reg = normalize(snapshot)
    sites = {row["manifest"]["site_id"] for row in reg["sites"]}
    domains = {row["domain_name"] for row in reg["domains"]}
    deployments = {row["deployment_id"] for row in reg["deployments"]}
    hosts, tls_hosts = set(domains), set()
    for row in reg["endpoints"]:
        _, host = endpoint_url(row["url"])
        hosts.add(host)
        url = urlsplit(row["url"])
        if url.scheme == "https" and url.port is None:
            tls_hosts.add(host)
    return reg, {"site": sites, "domain": domains, "deployment": deployments}, hosts, tls_hosts


def normalize_dns_values(kind, value):
    result = set()
    for raw in rows(value, "DNS values", 64):
        check(isinstance(raw, str) and 0 < len(raw) <= 300, "invalid DNS value")
        if kind in ("A", "AAAA"):
            check("%" not in raw, "scoped IP not allowed")
            try:
                addr = ipaddress.ip_address(raw)
            except ValueError:
                raise ResourceError("invalid DNS address") from None
            check(addr.version == (4 if kind == "A" else 6), "DNS address family mismatch")
            item = str(addr)
        elif kind == "MX":
            fields = raw.split(" ")
            check(len(fields) == 2 and re.fullmatch(r"[0-9]{1,5}", fields[0]), "invalid MX value")
            priority = integer(int(fields[0]), 0, 65535, "MX priority")
            # Null MX is intentionally outside v1.
            item = f"{priority} {hostname(fields[1])}"
        else:
            item = hostname(raw)
        check(item not in result, "duplicate DNS value")
        result.add(item)
    if kind == "CNAME":
        check(len(result) <= 1, "CNAME allows at most one target")
    return sorted(result)


def normalize_resources(registry, value):
    """Canonical resource snapshot tied to one exact registry revision."""
    reg, refs, hosts, tls_hosts = registry_refs(registry)
    shape(value, "schema_version registry_sha256 as_of domains dns tls costs", "resources")
    check(value["schema_version"] == VERSION, "unsupported resource snapshot")
    check(value["registry_sha256"] == digest(reg), "resource registry fingerprint mismatch")
    as_of = value["as_of"]
    check(instant(as_of) >= instant(reg["as_of"]), "resource snapshot predates registry")
    domain_rows, dns_rows, tls_rows, costs, bills = {}, {}, {}, {}, set()
    for row in rows(value["domains"], "domains"):
        shape(row, "domain_name registrar_ref expires_at auto_renew_declared evidence", "domain")
        domain = hostname(row["domain_name"])
        check(domain in refs["domain"], "domain not registered")
        if row["registrar_ref"] is not None:
            identity(row["registrar_ref"], "registrar_ref")
        if row["expires_at"] is not None:
            instant(row["expires_at"])
        check(row["auto_renew_declared"] is None or type(row["auto_renew_declared"]) is bool,
              "auto_renew_declared must be boolean or null")
        item = {**row, "domain_name": domain, "evidence": evidence(row["evidence"], as_of)}
        unique(domain_rows, domain, item, "domain")

    for row in rows(value["dns"], "dns"):
        shape(row, "hostname record_type expected observed", "DNS")
        host = hostname(row["hostname"])
        check(host in hosts, "DNS hostname outside registry")
        kind = enum(row["record_type"], TYPES, "DNS record type")
        expected = row["expected"]
        if expected is not None:
            expected = normalize_dns_values(kind, expected)
        observed = row["observed"]
        if observed is not None:
            shape(observed, "status values evidence", "DNS observation")
            status = enum(observed["status"], {"answer", "no-data", "error"}, "DNS observation status")
            vals = normalize_dns_values(kind, observed["values"])
            check((status == "answer") == bool(vals), "DNS observation status/value mismatch")
            observed = {"status": status, "values": vals, "evidence": evidence(observed["evidence"], as_of)}
        item = {"hostname": host, "record_type": kind, "expected": expected, "observed": observed}
        unique(dns_rows, (host, kind), item, "DNS")

    for row in rows(value["tls"], "tls"):
        shape(row, "hostname observation", "TLS")
        host = hostname(row["hostname"])
        check(host in tls_hosts, "TLS hostname outside registered HTTPS:443 endpoints")
        obs = row["observation"]
        if obs is not None:
            shape(obs, "status fingerprint_sha256 not_before not_after evidence", "TLS observation")
            status = enum(obs["status"], {"certificate-reported", "connection-error", "verification-error"},
                          "TLS status")
            if status == "certificate-reported":
                check(isinstance(obs["fingerprint_sha256"], str) and HEX.fullmatch(obs["fingerprint_sha256"]),
                      "invalid certificate fingerprint")
                start, end = instant(obs["not_before"]), instant(obs["not_after"])
                check(start < end, "invalid certificate validity window")
            else:
                check(all(obs[k] is None for k in ("fingerprint_sha256", "not_before", "not_after")),
                      "TLS failure cannot assert certificate facts")
            obs = {**obs, "evidence": evidence(obs["evidence"], as_of)}
        unique(tls_rows, host, {"hostname": host, "observation": obs}, "TLS")

    for row in rows(value["costs"], "costs"):
        shape(row, "cost_id provider_ref billing_ref category cadence basis currency amount_minor resource_refs evidence", "cost")
        cid = identity(row["cost_id"], "cost_id")
        provider = identity(row["provider_ref"], "provider_ref")
        bill = identity(row["billing_ref"], "billing_ref")
        check((provider, bill) not in bills, "duplicate billing identity")
        bills.add((provider, bill))
        enum(row["category"], {"domain", "hosting", "cdn", "certificate", "storage", "service", "other"}, "cost category")
        enum(row["cadence"], {"monthly", "annual", "one-time"}, "cost cadence")
        basis = enum(row["basis"], {"declared-fixed", "estimate", "unknown"}, "cost basis")
        currency = row["currency"]
        check(isinstance(currency, str) and currency in CURRENCIES, "unsupported currency")
        amount = row["amount_minor"]
        if basis == "unknown":
            check(amount is None, "unknown cost amount must be null")
        else:
            integer(amount, 0, MAX_MINOR, "amount_minor")
        links = set()
        for link in rows(row["resource_refs"], "resource links", 500):
            shape(link, "kind id", "resource link")
            kind = enum(link["kind"], refs, "resource kind")
            rid = hostname(link["id"]) if kind == "domain" else identity(link["id"], "resource id")
            check(rid in refs[kind], "cost resource outside registry")
            check((kind, rid) not in links, "duplicate cost resource link")
            links.add((kind, rid))
        check(bool(links), "cost requires resource links")
        item = {**row, "resource_refs": [{"kind": k, "id": rid} for k, rid in sorted(links)],
                "evidence": evidence(row["evidence"], as_of)}
        unique(costs, cid, item, "cost")

    return {"schema_version": VERSION, "registry_sha256": value["registry_sha256"], "as_of": as_of,
            "domains": [domain_rows[k] for k in sorted(domain_rows)],
            "dns": [dns_rows[k] for k in sorted(dns_rows)],
            "tls": [tls_rows[k] for k in sorted(tls_rows)],
            "costs": [costs[k] for k in sorted(costs)]}


def freshness(ev, now, max_age):
    if ev is None:
        return "unobserved"
    age = (now - instant(ev["observed_at"])).total_seconds()
    return "fresh" if 0 <= age < max_age else "stale"


def expiry_status(expires, now, warning_days):
    if expires is None:
        return "unknown", None
    seconds = int((instant(expires) - now).total_seconds())
    if seconds <= 0:
        return "expired", seconds
    return ("due-soon" if seconds <= warning_days * 86400 else "not-due"), seconds


def fraction_json(value):
    return {"numerator_minor": value.numerator, "denominator": value.denominator}


def summarize(registry, value, *, as_of=None, warning_days=30, max_age_seconds=86400):
    value = normalize_resources(registry, value)
    _, refs, hosts, tls_hosts = registry_refs(registry)
    as_of = as_of if as_of is not None else utc_now()
    now = instant(as_of)
    check(now >= instant(value["as_of"]), "summary predates resource snapshot")
    integer(warning_days, 1, 365, "warning_days")
    integer(max_age_seconds, 60, 366*86400, "max_age_seconds")
    domains, dns, tls, costs = [], [], [], []
    domain_map = {d["domain_name"]: d for d in value["domains"]}
    for name in sorted(refs["domain"]):
        row = domain_map.get(name)
        fresh = freshness(row["evidence"] if row else None, now, max_age_seconds)
        expiry, seconds = expiry_status(row["expires_at"] if row else None, now, warning_days)
        domains.append({"domain_name": name, "freshness": fresh, "reported": row,
                        "reported_expiry_status": expiry, "seconds_to_reported_expiry": seconds,
                        "current_expiry_status": expiry if fresh == "fresh" else "unknown"})

    for row in value["dns"]:
        obs, expected = row["observed"], row["expected"]
        fresh = freshness(obs["evidence"] if obs else None, now, max_age_seconds)
        if obs is None or obs["status"] == "error" or expected is None:
            comparison = "unknown"
        else:
            comparison = "match" if obs["values"] == expected else "drift"
        dns.append({**row, "freshness": fresh, "reported_comparison": comparison,
                    "current_comparison": comparison if fresh == "fresh" else "unknown"})

    tls_map = {row["hostname"]: row["observation"] for row in value["tls"]}
    for host in sorted(tls_hosts):
        obs = tls_map.get(host)
        fresh = freshness(obs["evidence"] if obs else None, now, max_age_seconds)
        expiry, seconds = expiry_status(obs["not_after"] if obs else None, now, warning_days)
        if obs and obs["status"] == "certificate-reported" and now < instant(obs["not_before"]):
            expiry = "not-yet-valid"
        tls.append({"hostname": host, "freshness": fresh, "reported": obs,
                    "reported_expiry_status": expiry, "seconds_to_reported_expiry": seconds,
                    "current_expiry_status": expiry if fresh == "fresh" else "unknown",
                    "verified_tls_health": None})

    totals = defaultdict(lambda: {"fixed_monthly": Fraction(0), "estimated_monthly": Fraction(0),
                                  "fixed_one_time": 0, "estimated_one_time": 0,
                                  "unknown_items": 0, "stale_items": 0, "fresh_items": 0})
    covered = set()
    for row in value["costs"]:
        fresh = freshness(row["evidence"], now, max_age_seconds)
        currency, basis, cadence = row["currency"], row["basis"], row["cadence"]
        group = totals[currency]
        for link in row["resource_refs"]:
            covered.add((link["kind"], link["id"]))
        # Stale figures remain visible in details but not fresh subtotal.
        if fresh != "fresh":
            group["stale_items"] += 1
        else:
            group["fresh_items"] += 1
            if basis == "unknown":
                group["unknown_items"] += 1
            elif cadence == "one-time":
                key = "fixed_one_time" if basis == "declared-fixed" else "estimated_one_time"
                group[key] += row["amount_minor"]
            else:
                key = "fixed_monthly" if basis == "declared-fixed" else "estimated_monthly"
                group[key] += Fraction(row["amount_minor"], 12 if cadence == "annual" else 1)
        costs.append({**row, "freshness": fresh})
    amounts = {}
    for currency, group in sorted(totals.items()):
        amounts[currency] = {
            "minor_unit_digits": CURRENCIES[currency],
            "fixed_monthly_equivalent": fraction_json(group["fixed_monthly"]),
            "estimated_monthly_equivalent": fraction_json(group["estimated_monthly"]),
            "fixed_one_time_minor": group["fixed_one_time"],
            "estimated_one_time_minor": group["estimated_one_time"],
            "unknown_fresh_items": group["unknown_items"], "stale_items": group["stale_items"],
            "fresh_items": group["fresh_items"],
        }
    all_refs = {(kind, rid) for kind, ids in refs.items() for rid in ids}
    return {"schema_version": SUMMARY, "as_of": as_of, "snapshot_sha256": digest(value),
            "registry_sha256": value["registry_sha256"], "warning_days": warning_days,
            "max_age_seconds": max_age_seconds, "trust": "unattested-resource-intake",
            "domains": domains, "dns": dns, "tls": tls, "costs": costs,
            "coverage": {"registered_domains": len(refs["domain"]), "domain_records": len(domain_map),
                         "dns_eligible_hostnames": len(hosts), "dns_recordsets": len(dns),
                         "dns_hostnames_without_records": sorted(hosts - {r["hostname"] for r in dns}),
                         "registered_https_hostnames": len(tls_hosts), "tls_records": len(tls_map),
                         "billing_items": len(costs), "linked_resources": len(covered),
                         "resources_without_cost_link": [{"kind": k, "id": rid} for k, rid in sorted(all_refs-covered)]},
            "cost_by_currency": amounts, "verified_total_cost": None, "cost_completeness": "unknown",
            "verified_domain_ownership": None, "verified_dns_state": None, "verified_tls_health": None,
            "grants_management_or_payment_authority": False}
