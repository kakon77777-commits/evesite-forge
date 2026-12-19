"""WIGL-05 offline exact-URL search and migration evidence audit."""
from __future__ import annotations

import re
from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import _utc
from core.infrastructure_governance.cost import require, shape, integer

VERSION = "evesite-forge/wigl-search-migration/v1"
REDIRECTS = (301, 302, 303, 307, 308)
PERMANENT = (301, 308)
URL = re.compile(r"https?://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)(/(?:[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*/?)?)", re.ASCII)
CONTROL = ("scope_verified", "content_equivalent", "rollback_verified")


def _url(value):
    require(isinstance(value,str) and len(value)<=2048,"bounded exact URL required")
    match=URL.fullmatch(value)
    require(match is not None and len(match[1])<=253 and
            not any(x in (".","..") for x in match[2].split("/")), "unsupported exact URL")
    return match[1]


def _optional_url(value):
    if value is not None:
        _url(value)


def _bool(value):
    require(type(value) is bool,"boolean assertion required")


def _policy(raw):
    shape(raw,("max_age_seconds","max_skew_seconds","max_hops"))
    integer(raw["max_age_seconds"],31_536_000)
    integer(raw["max_skew_seconds"],31_536_000)
    require(1<=integer(raw["max_hops"],10),"positive hop limit required")
    return dict(raw)


def _capture(raw, kind, now, policy, receipts):
    if raw is None:
        return {"state":"missing","record":None}
    fields={"fetch":("profile_ref","status","location","robots","noindex","canonical_state","canonical"),
            "sitemap":("listed",),
            "inspection":("state","selected_canonical","reason_ref","reason_class")}[kind]
    shape(raw,("receipt_ref","source_ref","observed_at","complete",*fields))
    for k in ("receipt_ref","source_ref"):
        identity(raw[k],k)
    require(raw["receipt_ref"] not in receipts,"duplicate evidence receipt")
    receipts.add(raw["receipt_ref"])
    observed=_utc(raw["observed_at"])
    require(observed<=now,"future evidence")
    _bool(raw["complete"])
    if kind=="fetch":
        identity(raw["profile_ref"],"profile_ref")
        status=raw["status"]
        if status is not None:
            require(100<=integer(status,599),"invalid HTTP status")
        _optional_url(raw["location"])
        require(raw["location"] is None or status in REDIRECTS,"location only for modeled redirects")
        require(raw["robots"] in ("allowed","blocked","unknown"),"invalid robots state")
        require(raw["noindex"] is None or type(raw["noindex"]) is bool,"invalid noindex state")
        require(raw["canonical_state"] in ("present","absent","unknown","conflict"),"invalid canonical state")
        _optional_url(raw["canonical"])
        require((raw["canonical_state"]=="present")== (raw["canonical"] is not None),"canonical state mismatch")
    elif kind=="sitemap":
        require(raw["listed"] is None or type(raw["listed"]) is bool,"invalid sitemap membership")
    else:
        require(raw["state"] in ("indexed","not-indexed","unknown"),"invalid inspection state")
        require(raw["reason_class"] in ("none","unknown","duplicate","crawled-not-indexed","discovered-not-indexed",
                   "robots-blocked","noindex","redirect","not-found","server-error","other"),"invalid exclusion class")
        require(raw["state"]=="not-indexed" or raw["reason_class"] in ("none","unknown"),
                "exclusion class requires reported not-indexed state")
        _optional_url(raw["selected_canonical"])
        if raw["reason_ref"] is not None:
            identity(raw["reason_ref"],"reason_ref")
        require(raw["state"]!="unknown" or raw["selected_canonical"] is None,"unknown inspection cannot assert canonical")
    state=("unknown" if not raw["complete"] else
           "stale" if (now-observed).total_seconds()>policy["max_age_seconds"] else "observed")
    return {"state":state,"record":dict(raw)}


def _observed(page, key):
    cell=page[key]
    return cell["record"] if cell["state"]=="observed" else None


def _page(raw, sites, domains, now, policy, receipts):
    shape(raw,("site_id","url","intent","fetch","sitemap","inspection"))
    sid=identity(raw["site_id"],"site_id")
    host=_url(raw["url"])
    require(sid in sites and sid in domains.get(host,()),"URL not in canonical K02 domain/site scope")
    require(raw["intent"] in ("index","redirect","exclude","unknown"),"invalid page intent")
    return {"site_id":sid,"url":raw["url"],"intent":raw["intent"],
            "public_site":sites[sid]=="public",
            **{k:_capture(raw[k],k,now,policy,receipts) for k in ("fetch","sitemap","inspection")}}


def _technical(page):
    f=_observed(page,"fetch")
    if not page["public_site"] or page["intent"]!="index":
        return "not-target"
    if f is None:
        return "unknown"
    if f["status"] is not None and f["status"]!=200 or f["robots"]=="blocked" or f["noindex"] is True:
        return "blocked"
    if f["canonical_state"]=="conflict" or f["canonical_state"]=="present" and f["canonical"]!=page["url"]:
        return "blocked"
    if f["status"] is None or f["robots"]=="unknown" or f["noindex"] is None or f["canonical_state"]!="present":
        return "unknown"
    return "candidate"


def _canonical_check(page, pages, limit):
    seen={page["url"]}
    current=page
    for _ in range(limit):
        f=_observed(current,"fetch")
        if f is None or f["canonical_state"]!="present":
            return "canonical-target-unverified"
        target=f["canonical"]
        if target==current["url"]:
            return "canonical-self" if current is page else "canonical-other"
        if target in seen:
            return "canonical-loop"
        seen.add(target)
        current=pages.get(target)
        if current is None:
            return "canonical-target-unverified"
        tf=_observed(current,"fetch")
        if tf is None:
            return "canonical-target-unverified"
        if tf["status"] in REDIRECTS:
            return "canonical-target-redirect"
        if (tf["status"] is not None and tf["status"]!=200) or tf["robots"]=="blocked" or tf["noindex"] is True:
            return "canonical-target-blocked"
        if tf["status"] is None or tf["robots"]=="unknown" or tf["noindex"] is None:
            return "canonical-target-unverified"
    return "canonical-hop-limit"


def _findings(page,pages,policy):
    f,s,i=(_observed(page,k) for k in ("fetch","sitemap","inspection"))
    findings=[]
    if page["intent"]=="index" and not page["public_site"]:
        findings.append("private-site-index-intent")
    if f is not None:
        if f["canonical_state"]=="present":
            canonical=_canonical_check(page,pages,policy["max_hops"])
            if canonical!="canonical-self":
                findings.append(canonical)
        elif f["canonical_state"]=="conflict":
            findings.append("canonical-conflict")
        if s is not None and s["listed"] is True:
            if f["noindex"] is True: findings.append("listed-noindex")
            if f["robots"]=="blocked": findings.append("listed-robots-blocked")
            if f["status"] in REDIRECTS: findings.append("listed-redirect")
            elif f["status"] is not None and f["status"]!=200: findings.append("listed-non-200")
            if f["canonical_state"]=="present" and f["canonical"]!=page["url"]:
                findings.append("listed-noncanonical")
    if i is not None:
        if i["state"]=="not-indexed": findings.append("reported-not-indexed")
        if i["state"]=="indexed" and i["selected_canonical"] is not None and f is not None and f["canonical_state"]=="present" and f["canonical"]!=i["selected_canonical"]:
            findings.append("reported-canonical-mismatch")
    return {**page,"index_state":i["state"] if i is not None else "unknown",
            "inspection_state":page["inspection"]["state"],
            "reported_exclusion_class":i["reason_class"] if i is not None else "unknown",
            "technical_index_candidate":_technical(page),"findings":sorted(findings)}


def _chain(old, new, pages, policy):
    path=[old]
    captures=[]
    for _ in range(policy["max_hops"]+1):
        page=pages.get(path[-1])
        if page is None:
            return "unobserved-target",path,captures
        f=_observed(page,"fetch")
        if f is None or f["status"] is None or f["robots"]=="unknown":
            return "unverified-hop",path,captures
        captures.append(f)
        if not page["public_site"] or f["robots"]=="blocked":
            return "protected-hop",path,captures
        if f["status"] not in REDIRECTS:
            if page["url"]!=new:
                return "wrong-target",path,captures
            return ("matched" if f["status"]==200 else "target-non-200"),path,captures
        if f["status"] not in PERMANENT:
            return "temporary-redirect",path,captures
        nxt=f["location"]
        if nxt is None:
            return "unverified-hop",path,captures
        if nxt in path:
            return "loop",path+[nxt],captures
        if len(path)-1 >= policy["max_hops"]:
            return "hop-limit",path,captures
        path.append(nxt)
    raise AssertionError("unreachable")


def _migration(raw,pages,policy):
    shape(raw,("migration_id","old_url","new_url","controls"))
    identity(raw["migration_id"],"migration_id")
    old,new=raw["old_url"],raw["new_url"]
    _url(old); _url(new)
    require(old!=new and old in pages and new in pages,"migration endpoints must be distinct scoped inventory")
    controls=raw["controls"]
    shape(controls,("evidence_ref",*CONTROL))
    identity(controls["evidence_ref"],"evidence_ref")
    for k in CONTROL:
        _bool(controls[k])
    chain,path,captures=_chain(old,new,pages,policy)
    target=pages[new]
    sitemap=_observed(target,"sitemap")
    if chain in ("unobserved-target","unverified-hop"):
        decision,reason="insufficient-evidence",chain
    elif chain!="matched":
        decision,reason="blocked",chain
    elif pages[old]["intent"]!="redirect" or target["intent"]!="index" or _technical(target)=="blocked":
        decision,reason="blocked","intent-or-indexability-conflict"
    elif not all(controls[k] for k in CONTROL) or _technical(target)!="candidate" or sitemap is None or sitemap["listed"] is not True:
        decision,reason="insufficient-evidence","missing-target-or-control-evidence"
    else:
        times=[_utc(x["observed_at"]) for x in captures]+[_utc(sitemap["observed_at"])]
        comparable=(len({(x["source_ref"],x["profile_ref"]) for x in captures})==1 and
                    (max(times)-min(times)).total_seconds()<=policy["max_skew_seconds"])
        if not comparable:
            decision,reason="insufficient-evidence","mixed-profile-or-capture-time"
        elif "reported-canonical-mismatch" in target["findings"]:
            decision,reason="blocked","reported-canonical-mismatch"
        else:
            decision,reason="candidate-only","technical-evidence-matched"
    return {**raw,"chain_state":chain,"chain":path,"hops":len(path)-1,"decision":decision,
            "reason":reason,"external_execution_authorized":False,"search_migration_confirmed":None}


def evaluate(*,registry,as_of,policy,pages,migrations):
    reg=normalize(registry)
    now=_utc(as_of)
    require(_utc(reg["as_of"])<=now,"registry newer than evaluation")
    policy=_policy(policy)
    sites={r["manifest"]["site_id"]:r["manifest"]["classification"]["audience"] for r in reg["sites"]}
    domains={r["domain_name"]:r["site_ids"] for r in reg["domains"]}
    require(type(pages) is list and 0<len(pages)<=10000,"bounded inventory required")
    require(type(migrations) is list and len(migrations)<=10000,"bounded migration list required")
    receipts,by_url=set(),{}
    for raw in pages:
        p=_page(raw,sites,domains,now,policy,receipts)
        require(p["url"] not in by_url,"duplicate URL ownership or evidence")
        by_url[p["url"]]=p
    checked={url:_findings(p,by_url,policy) for url,p in by_url.items()}
    ids,old_urls,new_urls=set(),set(),set()
    moves=[]
    for raw in migrations:
        m=_migration(raw,checked,policy)
        require(m["migration_id"] not in ids and m["old_url"] not in old_urls and m["new_url"] not in new_urls,
                "duplicate or non-one-to-one mapping")
        ids.add(m["migration_id"]);old_urls.add(m["old_url"]);new_urls.add(m["new_url"])
        moves.append(m)
    require(not old_urls & new_urls,"overlapping migration endpoint roles")
    report={"schema_version":VERSION,"as_of":as_of,"registry_sha256":digest(reg),"policy":policy,
            "pages":[checked[k] for k in sorted(checked)],"migrations":sorted(moves,key=lambda x:x["migration_id"]),
            "production":"HOLD","external_execution_authorized":False,"fleet_index_coverage":None}
    return {**report,"report_sha256":digest(report)}
