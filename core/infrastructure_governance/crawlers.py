"""WIGL-06 offline network evidence and aggregate crawler cohorts."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
import ipaddress
import re

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import _utc
from core.infrastructure_governance.cost import require, shape, integer

VERSION="evesite-forge/wigl-crawlers/v1"
STATES=("network-match","network-mismatch","ambiguous-network","unknown-claim",
        "untrusted-address","no-active-rule","unclaimed")
CATEGORIES=("search","training","user-triggered","monitoring","other")
LOCALE=re.compile(r"[a-z]{2,3}(?:-[A-Z]{2})?",re.ASCII)


def _bool(v):
    require(type(v) is bool,"explicit boolean required")


def _locale(v):
    require(isinstance(v,str) and LOCALE.fullmatch(v) and not v.startswith("und-"),"unsupported canonical locale")
    return v


def _address(v):
    if v is None:
        return None
    require(isinstance(v,str) and len(v)<=45 and "%" not in v,"invalid IP address")
    a=ipaddress.ip_address(v)
    require(not (a.version==6 and a.ipv4_mapped is not None),"mapped IPv6 must be normalized privately")
    return a


def _rules(raw,start,end):
    require(type(raw) is list and 0<len(raw)<=64,"bounded product rules required")
    products={}
    total=0
    for row in raw:
        shape(row,("product_id","category","source_ref","valid_from","valid_until","authoritative","cidrs"))
        pid=identity(row["product_id"],"product_id")
        require(pid not in products,"duplicate product rule")
        identity(row["source_ref"],"source_ref")
        require(row["category"] in CATEGORIES,"invalid product category")
        _bool(row["authoritative"])
        a,b=_utc(row["valid_from"]),_utc(row["valid_until"])
        require(a<b,"invalid rule validity")
        nets=row["cidrs"]
        require(type(nets) is list and 0<len(nets)<=256,"bounded CIDR list required")
        total+=len(nets)
        require(total<=1024,"CIDR budget exceeded")
        parsed=[]
        for n in nets:
            require(isinstance(n,str) and len(n)<=49 and "/" in n and "%" not in n,"CIDR required")
            net=ipaddress.ip_network(n,strict=True)
            require(net.prefixlen>0 and not (net.version==6 and net.overlaps(ipaddress.ip_network("::ffff:0:0/96"))),
                    "universal or mapped network unsupported")
            parsed.append(net)
        require(len(set(parsed))==len(parsed),"duplicate CIDR")
        # An asserted product-specific rule must cover the complete capture.
        active=row["authoritative"] and a<=start and end<=b
        products[pid]={"product_id":pid,"category":row["category"],"source_ref":row["source_ref"],
                       "valid_from":row["valid_from"],"valid_until":row["valid_until"],"active":active,
                       "_networks":tuple(parsed)}
    return products


def _inventory(raw,sites):
    require(type(raw) is list and 0<len(raw)<=2000,"bounded locale inventory required")
    result={}
    total=0
    for row in raw:
        shape(row,("site_id","locale","complete","content_ids"))
        site=identity(row["site_id"],"site_id")
        require(site in sites,"canonical K02 site required")
        locale=_locale(row["locale"])
        _bool(row["complete"])
        content=row["content_ids"]
        require(type(content) is list and len(content)<=100000,"bounded content inventory required")
        ids={identity(c,"content_id") for c in content}
        total+=len(content)
        require(total<=200000 and len(ids)==len(content),"inventory budget or duplicate content")
        key=site,locale
        require(key not in result,"duplicate locale inventory")
        result[key]=(ids,row["complete"])
    return result


def _event(raw,start,end,inventory):
    shape(raw,("site_id","locale","content_id","request_ref","observed_at","bot_claim",
               "source_ip","source_ip_trusted","method","status","representation_sha256"))
    site=identity(raw["site_id"],"site_id")
    locale=_locale(raw["locale"])
    content=identity(raw["content_id"],"content_id")
    identity(raw["request_ref"],"request_ref")
    require((site,locale) in inventory and content in inventory[site,locale][0],"event outside declared inventory")
    require(start<=_utc(raw["observed_at"])<end,"event outside half-open capture")
    if raw["bot_claim"] is not None:
        identity(raw["bot_claim"],"bot_claim")
    address=_address(raw["source_ip"])
    _bool(raw["source_ip_trusted"])
    require(not raw["source_ip_trusted"] or address is not None,"trusted address is missing")
    require(raw["method"] in ("GET","HEAD","POST","PUT","PATCH","DELETE","OPTIONS","other"),"invalid method class")
    status=raw["status"]
    if status is not None:
        require(100<=integer(status,599),"invalid HTTP status")
    h=raw["representation_sha256"]
    require(h is None or (raw["method"]=="GET" and status==200 and isinstance(h,str) and re.fullmatch(r"[0-9a-f]{64}",h)),
            "representation hash only for complete GET 200 body")
    return {**raw,"source_ip":str(address) if address is not None else None}


def _identity_classifier(products):
    @lru_cache(maxsize=8192)
    def matches(address):
        a=_address(address)
        return frozenset(pid for pid,r in products.items() if r["active"] and
                         any(a.version==n.version and a in n for n in r["_networks"]))
    def classify(event):
        pid=event["bot_claim"]
        if pid is None:
            return "unclaimed"
        if pid not in products:
            return "unknown-claim"
        if not event["source_ip_trusted"]:
            return "untrusted-address"
        if not products[pid]["active"]:
            return "no-active-rule"
        matched=matches(event["source_ip"])
        if pid not in matched:
            return "network-mismatch"
        return "network-match" if len(matched)==1 else "ambiguous-network"
    return classify


def _revisits(events):
    # Group body observations by exact UTC second. Equal timestamps do not
    # establish order; all transitions involving such groups remain unknown.
    times=defaultdict(list)
    for e in events:
        times[e["observed_at"]].append(e["representation_sha256"])
    prev=None
    same=changed=unknown=ambiguous=0
    for t in sorted(times):
        group=times[t]
        if len(group)>1:
            ambiguous+=1
            unknown+=len(group)-1
        if prev is not None:
            if len(prev)!=1 or len(group)!=1 or prev[0] is None or group[0] is None:
                unknown+=1
            elif prev[0]==group[0]:
                same+=1
            else:
                changed+=1
        prev=group
    return same,changed,unknown,ambiguous


def evaluate(*,registry,capture,rules,inventory,events):
    reg=normalize(registry)
    shape(capture,("source_ref","window_start","window_end","as_of","complete"))
    identity(capture["source_ref"],"source_ref")
    start,end,now=map(_utc,(capture["window_start"],capture["window_end"],capture["as_of"]))
    require(start<end<=now and (end-start).total_seconds()<=31*86400 and _utc(reg["as_of"])<=now,
            "invalid bounded capture chronology")
    _bool(capture["complete"])
    products=_rules(rules,start,end)
    inv=_inventory(inventory,{r["manifest"]["site_id"] for r in reg["sites"]})
    require(len(products)*len(inv)<=20000,"cohort budget exceeded")
    require(type(events) is list and len(events)<=100000,"bounded imported request list required")
    unique={}
    for raw in events:
        e=_event(raw,start,end,inv)
        key=e["site_id"],e["request_ref"]
        require(key not in unique or unique[key]==e,"conflicting request receipt")
        unique[key]=e
    classify=_identity_classifier(products)
    counts=Counter()
    grouped=defaultdict(list)
    for e in unique.values():
        state=classify(e)
        counts[state]+=1
        if state=="network-match":
            grouped[e["bot_claim"],e["site_id"],e["locale"]].append(e)
    rows=[]
    for pid,rule in sorted(products.items()):
        for (site,locale),(ids,complete) in sorted(inv.items()):
            matched=grouped[pid,site,locale]
            bodies=defaultdict(list)
            for e in matched:
                if e["method"]=="GET" and e["status"]==200:
                    bodies[e["content_id"]].append(e)
            total=sum(len(es) for es in bodies.values())
            same=changed=unknown=ambiguous=0
            for es in bodies.values():
                s,c,u,a=_revisits(es)
                same+=s;changed+=c;unknown+=u;ambiguous+=a
            eligible=len(ids)
            usable=capture["complete"] and complete and rule["active"] and locale!="und" and eligible>0
            rows.append({"product_id":pid,"category":rule["category"],"site_id":site,"locale":locale,
                         "capture_complete":capture["complete"],"inventory_complete":complete,
                         "active_rule":rule["active"],"eligible_content_count":eligible,
                         "matched_requests":len(matched),"successful_gets":total,
                         "unique_content_fetched":len(bodies),"repeat_gets":total-len(bodies),
                         "same_representation_revisits":same,"changed_representation_revisits":changed,
                         "unknown_representation_revisits":unknown,"ambiguous_order_groups":ambiguous,
                         "not_modified_responses":sum(e["status"]==304 for e in matched),
                         "throttled_responses":sum(e["status"]==429 for e in matched),
                         "unknown_status":sum(e["status"] is None for e in matched),
                         "coverage_bps":len(bodies)*10000//eligible if usable else None,
                         "requests_per_eligible_content":{"numerator":len(matched),"denominator":eligible} if usable else None})
    report={"schema_version":VERSION,"capture":dict(capture),"registry_sha256":digest(reg),
            "rule_metadata":[{k:v for k,v in r.items() if k!="_networks"} for _,r in sorted(products.items())],
            "raw_rows":len(events),"unique_requests":len(unique),"duplicate_rows":len(events)-len(unique),
            "identity_counts":{k:counts[k] for k in STATES},"cohorts":rows,
            "unique_humans":None,"metered_requests":None,"training_use_confirmed":None,
            "production":"HOLD","external_execution_authorized":False}
    return {**report,"report_sha256":digest(report)}
