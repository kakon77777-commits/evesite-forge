"""WIGL-02: offline account-level Workers metering, quota and cost scenarios.

Only imported, operator-asserted complete UTC-day meters. No provider I/O,
credentials, billing mutation, invoice creation, scheduling or authority.
"""
from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction
import re

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest

VERSION = "evesite-forge/wigl-workers-cost/v1"
MAX_USAGE = 10**12
NANO_PER_CENT = 10_000_000
METERS = ("metered_requests", "cpu_ms")
CONTEXT = ("http_requests", "worker_invocations", "cache_hits")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def day_value(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value),
            "canonical UTC date required")
    return date.fromisoformat(value)


def integer(value, limit=MAX_USAGE):
    require(type(value) is int and 0 <= value <= limit, "invalid nonnegative integer")
    return value


def nullable(value):
    return None if value is None else integer(value)


def shape(value, keys, optional=()):
    require(type(value) is dict and set(keys) <= set(value) <= set(keys) | set(optional),
            "missing or extra fields")


def normalize_tariff(tariff, start, end):
    shape(tariff, ("version","tariff_id","plan","currency","source_ref","valid_from","valid_until",
                    "base_usd_minor","included_requests","included_cpu_ms","request_nano_usd",
                    "cpu_ms_nano_usd","daily_request_limit"))
    require(tariff["version"] == "wigl-workers-tariff/v1" and tariff["currency"] == "USD",
            "unsupported tariff version/currency")
    identity(tariff["tariff_id"], "tariff_id")
    identity(tariff["source_ref"], "source_ref")
    require(tariff["plan"] in ("free","paid"), "unsupported plan")
    require(day_value(tariff["valid_from"]) <= start < end <= day_value(tariff["valid_until"]),
            "tariff must cover whole explicit cycle")
    fields = ("base_usd_minor","included_requests","included_cpu_ms","request_nano_usd","cpu_ms_nano_usd")
    for field in fields:
        integer(tariff[field])
    if tariff["plan"] == "free":
        require(all(tariff[field]==0 for field in fields), "free tariff cannot simulate paid overage")
        require(integer(tariff["daily_request_limit"]) > 0, "free daily limit must be positive")
    else:
        require(tariff["daily_request_limit"] is None, "paid tariff has no modeled daily quota")
    return dict(tariff)


def _charge(tariff, requests, cpu_ms):
    return (tariff["base_usd_minor"] * NANO_PER_CENT +
            max(0, requests-tariff["included_requests"]) * tariff["request_nano_usd"] +
            max(0, cpu_ms-tariff["included_cpu_ms"]) * tariff["cpu_ms_nano_usd"])


def _ceil(value):
    return -(-value.numerator // value.denominator)


def _daily(row, scope):
    shape(row, ("day","meter_ref","complete_account_day",*METERS,*CONTEXT), ("site_usage",))
    require(row["complete_account_day"] is True, "account-wide complete day required")
    day_value(row["day"])
    identity(row["meter_ref"], "meter_ref")
    item = {"day":row["day"],"meter_ref":row["meter_ref"],"complete_account_day":True,
            **{k:nullable(row[k]) for k in (*METERS,*CONTEXT)}}
    partitions = row.get("site_usage",[])
    require(type(partitions) is list and len(partitions) <= len(scope), "invalid site partitions")
    seen = set()
    sites = []
    for part in partitions:
        shape(part, ("site_id",*METERS))
        sid = identity(part["site_id"], "site_id")
        require(sid in scope and sid not in seen, "duplicate or unscoped site partition")
        seen.add(sid)
        sites.append({"site_id":sid, **{k:nullable(part[k]) for k in METERS}})
    item["site_usage"] = sorted(sites,key=lambda p:p["site_id"])
    for key in METERS:
        subtotal = sum(p[key] for p in sites if p[key] is not None)
        require(item[key] is None or subtotal <= item[key], "site usage exceeds account meter")
    return item


def evaluate(*, registry, site_ids, account_ref, cycle_start, cycle_end, as_of,
             tariff, days, budget_usd_minor=None):
    """Evaluate an account once; never allocate shared allowance or fee per site."""
    identity(account_ref, "account_ref")
    reg = normalize(registry)
    require(type(site_ids) is list and 0 < len(site_ids) <= len(reg["sites"]), "invalid site scope")
    scope = {identity(s, "site_id") for s in site_ids}
    require(len(scope)==len(site_ids) and scope <= {x["manifest"]["site_id"] for x in reg["sites"]},
            "scope must contain unique canonical registered IDs")
    start,end,now = map(day_value,(cycle_start,cycle_end,as_of))
    require(28 <= (end-start).days <= 31 and start <= now <= end and
            reg["as_of"] <= as_of+"T00:00:00Z", "invalid cycle or registry chronology")
    price = normalize_tariff(tariff,start,end)
    if budget_usd_minor is not None:
        integer(budget_usd_minor)
    require(type(days) is list and len(days)<=93, "bounded daily captures required")
    by_day = {}
    for raw in days:
        row = _daily(raw,scope)
        require(start <= day_value(row["day"]) < now, "day outside completed cycle prefix")
        previous = by_day.get(row["day"])
        require(previous is None or previous == row, "conflicting daily meter records")
        by_day[row["day"]] = row
    records = [by_day[k] for k in sorted(by_day)]
    require(len({r["meter_ref"] for r in records}) <= 1,"mixed meter sources")
    elapsed = (now-start).days
    remaining = (end-now).days
    expected_days = [(start+timedelta(days=i)).isoformat() for i in range(elapsed)]
    missing = [d for d in expected_days if d not in by_day]
    known = {k:sum(r[k] for r in records if r[k] is not None) for k in (*METERS,*CONTEXT)}
    known_days = {k:sum(r[k] is not None for r in records) for k in (*METERS,*CONTEXT)}
    coverage = {"elapsed_days":elapsed,"remaining_days":remaining,"missing_days":missing,
                **{k+"_known_days":v for k,v in known_days.items()}}
    complete = elapsed > 0 and all(known_days[k]==elapsed for k in METERS)
    quotas = []
    projection = None
    bound = None
    budget_status = None
    if price["plan"] == "free":
        for d in expected_days:
            n = by_day.get(d,{}).get("metered_requests")
            limit = price["daily_request_limit"]
            quotas.append({"day":d,"metered_requests":n,"limit":limit,
                           "status":"unknown" if n is None else ("exceeded" if n>limit else "within")})
    else:
        actual = _charge(price,known["metered_requests"],known["cpu_ms"])
        bound = str(actual)
        if complete:
            quantities = {}
            for key in METERS:
                values = [r[key] for r in records]
                quantities[key] = {
                    "low":known[key]+remaining*min(values),
                    "expected":known[key]+_ceil(Fraction(remaining*known[key],elapsed)),
                    "high":known[key]+remaining*max(values)}
            projection = {f"{scenario}_nano_usd":str(_charge(price,quantities["metered_requests"][scenario],
                                                          quantities["cpu_ms"][scenario]))
                          for scenario in ("low","expected","high")}
            projection["usage"] = quantities
            projection["method"] = "observed-prefix plus daily min/ceil-mean/max scenarios; not statistical bounds"
        if budget_usd_minor is not None:
            budget = budget_usd_minor*NANO_PER_CENT
            if actual>budget:
                budget_status="observed-over"
            elif projection is None:
                budget_status="unknown"
            elif int(projection["expected_nano_usd"])>budget:
                budget_status="projected-over"
            elif int(projection["high_nano_usd"])>budget:
                budget_status="scenario-risk"
            else:
                budget_status="within-scenarios"
    attribution = []
    for r in records:
        residual = {}
        for key, label in (("metered_requests","unattributed_requests"),("cpu_ms","unattributed_cpu_ms")):
            # Null partition is not a declared zero; residual includes all
            # unassigned/unknown consumption when the account total is known.
            residual[label] = (None if r[key] is None else
                               r[key]-sum(x[key] for x in r["site_usage"] if x[key] is not None))
        attribution.append({"day":r["day"],"site_usage":r["site_usage"],**residual})
    body = {"schema_version":VERSION,"account_ref":account_ref,"registry_sha256":digest(reg),
            "site_ids":sorted(scope),"cycle_start":cycle_start,"cycle_end":cycle_end,"as_of":as_of,
            "tariff":price,"tariff_sha256":digest(price),"daily_records":records,
            "coverage":coverage,"known_usage":known,"daily_quota":quotas,
            "daily_attribution":attribution,"observed_lower_bound_nano_usd":bound,
            "projection":projection,"budget_usd_minor":budget_usd_minor,"budget_status":budget_status,
            "cost_basis":"conditional Workers request/CPU/subscription estimate, not invoice",
            "external_execution_authorized":False}
    return {**body,"report_sha256":digest(body)}
