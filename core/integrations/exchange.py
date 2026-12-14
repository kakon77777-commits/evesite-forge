"""K14 minimized, offline exchange contracts. All upstream claims are unattested.

No source retrieval, external code import, automatic registration, or release
permission. Only trusted operator configures the exchange policy.
"""
from __future__ import annotations

from collections import defaultdict
import re

from core.discovery.engine import digest, repository, registry_index
from core.registry.model import endpoint_url, identity, normalize
from core.release import planner
from core.health.probe import instant, utc_now

POLICY = "evesite-forge/exchange-policy/v1"
PACKET = "evesite-forge/exchange-packet/v1"
HANDOFF = "evesite-forge/exchange-handoff/v1"
CATALOG = "evemisslab-project-catalog/v0.1"
ROLES = {
    "asset-catalog": "website-candidate",
    "research-publication": "artifact-reference",
    "software-release": "artifact-reference",
    "design-library": "artifact-reference",
    "capability-library": "artifact-reference",
    "compliance-review": "release-review",
    "security-review": "release-review",
}
REVIEWS = {"compliance-review", "security-review"}
HEX = re.compile(r"[0-9a-f]{64}")
MAX_RECORDS = 1000


class ExchangeError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise ExchangeError(reason)


def shape(value, keys, where):
    check(isinstance(value, dict) and set(value) == set(keys.split()),
          f"{where}: missing or unknown fields")


def bounded(value, where, cap=MAX_RECORDS):
    check(isinstance(value, list) and len(value) <= cap, f"{where}: bounded array required")
    return value


def sha(value, where):
    check(isinstance(value, str) and HEX.fullmatch(value), f"{where}: invalid SHA-256")
    return value


def policy_for(registry, value):
    registry = normalize(registry)
    sites = {r["manifest"]["site_id"] for r in registry["sites"]}
    shape(value, "schema_version policy_id issuers", "exchange policy")
    check(value["schema_version"] == POLICY, "unsupported exchange policy")
    identity(value["policy_id"], "policy_id")
    issuers = {}
    for row in bounded(value["issuers"], "issuers", 100):
        shape(row, "issuer_id role site_ids repositories", "issuer")
        iid = identity(row["issuer_id"], "issuer_id")
        role = row["role"]
        check(isinstance(role, str) and role in ROLES, "unknown issuer role")
        names = [identity(s, "site_id") for s in bounded(row["site_ids"], "site scope", 500)]
        repos = [repository(s) for s in bounded(row["repositories"], "repository scope", 500)]
        check(len(set(names)) == len(names) and len(set(repos)) == len(repos), "duplicate issuer scope")
        check(set(names) <= sites, "issuer site outside registry")
        if role == "asset-catalog":
            check(bool(repos) and not names, "catalog requires repository-only scope")
        else:
            check(bool(names) and not repos, "noncatalog role requires exact site-only scope")
        check(iid not in issuers, "duplicate issuer identity")
        issuers[iid] = {**row, "site_ids": sorted(names), "repositories": sorted(repos)}
    return registry, {"schema_version": POLICY, "policy_id": value["policy_id"],
                      "issuers": [issuers[k] for k in sorted(issuers)]}


def get_issuer(policy, iid):
    identity(iid, "issuer_id")
    row = next((r for r in policy["issuers"] if r["issuer_id"] == iid), None)
    check(row is not None, "unknown issuer")
    return row


def record_for(issuer, value):
    check(isinstance(value, dict) and value.get("kind") == ROLES[issuer["role"]],
          "record outside issuer role")
    kind = value["kind"]
    if kind == "website-candidate":
        shape(value, "kind repository url", "website candidate")
        repo = repository(value["repository"])
        check(repo in issuer["repositories"], "repository outside issuer scope")
        url, _ = endpoint_url(value["url"])
        return {"kind":kind, "repository":repo, "url":url}, (repo, url)
    if kind == "artifact-reference":
        shape(value, "kind site_id reference_id artifact_sha256 disposition", "artifact reference")
        check(value["disposition"] in ("candidate","reviewed","held","unknown"), "invalid reference disposition")
    else:
        shape(value, "kind site_id reference_id artifact_sha256 plan_id disposition", "release review")
        sha(value["plan_id"], "plan_id")
        check(value["disposition"] in ("clear","hold","deny","unknown"), "invalid review disposition")
    site = identity(value["site_id"], "site_id")
    check(site in issuer["site_ids"], "site outside issuer scope")
    identity(value["reference_id"], "reference_id")
    sha(value["artifact_sha256"], "artifact_sha256")
    key = ((site, value["reference_id"], value["artifact_sha256"]) if kind == "artifact-reference"
           else (site, value["plan_id"], value["artifact_sha256"]))
    return dict(value), key


def packet_for(registry, policy, packet):
    registry, policy = policy_for(registry, policy)
    shape(packet, "schema_version issuer_id registry_sha256 policy_sha256 source_sha256 observed_at records", "exchange packet")
    check(packet["schema_version"] == PACKET, "unsupported packet")
    check(packet["registry_sha256"] == digest(registry), "registry fingerprint mismatch")
    check(packet["policy_sha256"] == digest(policy), "policy fingerprint mismatch")
    sha(packet["source_sha256"], "source_sha256")
    check(instant(packet["observed_at"]) >= instant(registry["as_of"]), "packet predates registry")
    issuer = get_issuer(policy, packet["issuer_id"])
    entries = {}
    for row in bounded(packet["records"], "records"):
        value, key = record_for(issuer, row)
        check(key not in entries, "duplicate or conflicting record")
        entries[key] = value
    return {**packet, "records": [entries[k] for k in sorted(entries)]}


def packet_header(registry, policy, issuer_id, source_sha256, observed_at):
    return {"schema_version": PACKET, "issuer_id":issuer_id,
            "registry_sha256":digest(registry), "policy_sha256":digest(policy),
            "source_sha256":source_sha256, "observed_at":observed_at}


def adapt_catalog(registry, policy, issuer_id, catalog, *, observed_at):
    """Allowlisted projection of the public project-catalog v0.1 shape.

    Ignore description, maintainer, license, family, status and all other fields.
    Catalog canonical_website is a hint, never site ownership or live evidence.
    """
    registry, policy = policy_for(registry, policy)
    issuer = get_issuer(policy, issuer_id)
    check(issuer["role"] == "asset-catalog", "catalog role required")
    check(isinstance(catalog, dict) and catalog.get("schema") == CATALOG, "unsupported catalog schema")
    rows = bounded(catalog.get("repositories"), "catalog repositories", 5000)
    records, seen = [], set()
    skipped = {"outside_scope":0,"missing_url":0,"unsupported_url":0}
    for raw in rows:
        check(isinstance(raw, dict), "invalid catalog row")
        name = repository(raw.get("full_name"))
        if name not in issuer["repositories"]:
            skipped["outside_scope"] += 1
            continue
        check(name not in seen, "duplicate scoped catalog repository")
        seen.add(name)
        url = raw.get("canonical_website")
        if url is None or url == "":
            skipped["missing_url"] += 1
            continue
        try:
            url, _ = endpoint_url(url)
        except ValueError:
            skipped["unsupported_url"] += 1
            continue
        records.append({"kind":"website-candidate","repository":name,"url":url})
    value = packet_for(registry, policy, {**packet_header(registry, policy, issuer_id, digest(catalog), observed_at),
                                          "records":records})
    return {"packet":value,"skipped_counts":skipped,"trust":"unattested-catalog-projection",
            "automatic_registration":False}


def verified_plan(registry, plan):
    pid = planner.plan_digest(plan)
    req = planner.normalize_request(plan["request"])
    site = next((r["manifest"] for r in registry["sites"] if r["manifest"]["site_id"] == req["site_id"]), None)
    check(site is not None, "release site outside registry")
    check(plan["manifest_sha256"] == digest(site), "release manifest differs from registered site")
    sha(plan["artifact_sha256"], "artifact_sha256")
    return pid, site


def handoff(registry, policy, issuer_id, site_id, *, plan=None):
    """Minimal outbound projection. Does not disclose URLs, paths or source bytes."""
    registry, policy = policy_for(registry, policy)
    issuer = get_issuer(policy, issuer_id)
    identity(site_id, "site_id")
    check(site_id in issuer["site_ids"], "site outside recipient scope")
    site = next(r["manifest"] for r in registry["sites"] if r["manifest"]["site_id"] == site_id)
    review = None
    if issuer["role"] in REVIEWS:
        check(plan is not None, "exact release plan required")
        pid, subject = verified_plan(registry, plan)
        check(subject["site_id"] == site_id, "release site mismatch")
        review = {"plan_id":pid,"artifact_sha256":plan["artifact_sha256"],
                  "target_id":plan["request"]["target_id"],
                  "environment":plan["target"]["environment"],"provider":plan["target"]["provider"]}
    else:
        check(plan is None, "release plan not needed by recipient role")
    body = {"schema_version":HANDOFF,"recipient_id":issuer_id,"recipient_role":issuer["role"],
            "registry_sha256":digest(registry),"policy_sha256":digest(policy),
            "site":{"site_id":site_id,"site_type":site["site_type"],
                    "audience_declared":site["classification"]["audience"],
                    "lifecycle_declared":site["lifecycle"]},
            "review_subject":review,"grants_authority":False}
    return {**body,"handoff_id":digest(body)}


def freshness(packet, as_of, max_age_seconds):
    check(type(max_age_seconds) is int and 60 <= max_age_seconds <= 86400*30, "invalid freshness bound")
    age = (instant(as_of)-instant(packet["observed_at"])).total_seconds()
    return "future" if age < 0 else "fresh" if age < max_age_seconds else "stale"


def relevant(registry, policy, packets, as_of, max_age_seconds):
    for value in packets:
        packet = packet_for(registry,policy,value)
        if freshness(packet,as_of,max_age_seconds) == "fresh":
            yield digest(packet),packet


def candidates(registry, policy, packets, *, as_of=None,max_age_seconds=86400):
    registry, policy = policy_for(registry,policy)
    as_of=as_of or utc_now()
    instant(as_of)
    sources,endpoints=registry_index(registry)
    groups, claims = defaultdict(set), defaultdict(set)
    for pid,packet in relevant(registry,policy,packets,as_of,max_age_seconds):
        for row in packet["records"]:
            if row["kind"]=="website-candidate":
                key=(row["repository"],row["url"])
                groups[key].add(pid)
                claims[row["url"]].add(row["repository"])
    result=[]
    for (repo,url),pids in sorted(groups.items()):
        result.append({"repository":repo,"url":url,"packet_ids":sorted(pids),
                       "source_site_hints":sorted(sources.get(repo,set())),
                       "endpoint_site_hints":sorted(endpoints.get(url,set())),
                       "conflicting_repository_claims":sorted(claims[url]-{repo}),
                       "status":"needs-review"})
    return {"as_of":as_of,"candidates":result,"trust":"unattested-exchange",
            "verified_live_sites":None,"automatic_registration":False,"grants_authority":False}


def review_summary(registry, policy, packets, plan, *, as_of=None,max_age_seconds=86400):
    registry,policy=policy_for(registry,policy)
    as_of=as_of or utc_now()
    instant(as_of)
    pid,site=verified_plan(registry,plan)
    sid=site["site_id"]
    artifact=plan["artifact_sha256"]
    expected=[i for i in policy["issuers"] if i["role"] in REVIEWS and sid in i["site_ids"]]
    seen=defaultdict(list)
    for packet_id,packet in relevant(registry,policy,packets,as_of,max_age_seconds):
        for row in packet["records"]:
            if row["kind"]=="release-review" and (row["site_id"],row["plan_id"],row["artifact_sha256"])==(sid,pid,artifact):
                seen[packet["issuer_id"]].append((packet["observed_at"],row["disposition"],packet_id))
    views=[]
    for issuer in expected:
        rows=seen[issuer["issuer_id"]]
        if not rows:
            state,ids="missing",[]
        else:
            newest=max(x[0] for x in rows)
            latest=[x for x in rows if x[0]==newest]
            dispositions={x[1] for x in latest}
            state=next(iter(dispositions)) if len(dispositions)==1 else "conflict"
            ids=sorted({x[2] for x in latest})
        views.append({"issuer_id":issuer["issuer_id"],"role":issuer["role"],"reported_disposition":state,
                      "packet_ids":ids,"trust":"unattested-exchange"})
    missing_roles=sorted(REVIEWS-{x["role"] for x in expected})
    blockers=["upstream-claims-not-authenticated","production-execution-disabled"]
    blockers.extend("missing-role:"+role for role in missing_roles)
    blockers.extend("review-"+v["reported_disposition"]+":"+v["issuer_id"] for v in views if v["reported_disposition"]!="clear")
    return {"site_id":sid,"plan_id":pid,"artifact_sha256":artifact,"as_of":as_of,
            "reviews":views,"missing_roles":missing_roles,"blockers":sorted(blockers),
            "status":"hold","execution_authorized":False,"verified_deployed":None}
