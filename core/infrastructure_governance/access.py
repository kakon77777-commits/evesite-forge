"""WIGL-08 offline API/MCP admission and independent usage scenarios."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import _utc
from core.infrastructure_governance.cost import require, shape, integer, nullable

VERSION="evesite-forge/wigl-access-audit/v1"
METERS=("metered_requests","cpu_ms","egress_bytes")
LIMITS=("max_calls","max_calls_per_minute","max_cpu_ms","max_egress_bytes")
PER_CALL=("max_request_bytes","max_cpu_ms_per_call","max_egress_bytes_per_call")


def _bool(v):
    require(type(v) is bool,"explicit boolean required")


def _sha(v):
    require(isinstance(v,str) and re.fullmatch(r"[0-9a-f]{64}",v),"SHA-256 required")


def _limits(raw,fields):
    for k in fields:
        integer(raw[k])


def _services(raw,sites):
    require(type(raw) is list and 0<len(raw)<=1000,"bounded service catalog required")
    result={}
    for s in raw:
        shape(s,("service_id","site_id","transport","operation_ref","audience_ref","read_only",
                 "rollback_verified","abuse_controls_verified","controls_ref",*LIMITS,*PER_CALL))
        for k in ("service_id","site_id","operation_ref","audience_ref","controls_ref"):
            identity(s[k],k)
        require(s["site_id"] in sites,"canonical K02 site required")
        require(s["transport"] in ("api","mcp"),"unsupported transport")
        for k in ("read_only","rollback_verified","abuse_controls_verified"):
            _bool(s[k])
        _limits(s,(*LIMITS,*PER_CALL))
        require(s["service_id"] not in result,"duplicate service")
        result[s["service_id"]]=dict(s)
    return result


def _principals(raw,services):
    require(type(raw) is list and 0<len(raw)<=1000,"bounded principal policy required")
    result={}
    for p in raw:
        shape(p,("principal_id","allowed_services",*LIMITS))
        pid=identity(p["principal_id"],"principal_id")
        allowed=p["allowed_services"]
        require(type(allowed) is list and len(allowed)<=len(services),"bounded service scope required")
        ids={identity(v,"service_id") for v in allowed}
        require(len(ids)==len(allowed) and ids<=set(services),"invalid principal scope")
        _limits(p,LIMITS)
        require(pid not in result,"duplicate principal")
        result[pid]={**p,"allowed_services":sorted(ids)}
    return result


def request_digest(raw):
    """Exact local binding for trusted-host simulation, never a signed token."""
    shape(raw,("request_ref","principal_id","site_id","service_id","operation_ref","arguments_sha256",
               "observed_at","sequence","request_bytes","reserve_cpu_ms","reserve_egress_bytes"))
    for k in ("request_ref","principal_id","site_id","service_id","operation_ref"):
        identity(raw[k],k)
    _sha(raw["arguments_sha256"])
    _utc(raw["observed_at"])
    require(integer(raw["sequence"])>0,"positive trusted sequence required")
    _limits(raw,("request_bytes","reserve_cpu_ms","reserve_egress_bytes"))
    return digest(raw)


def _auth(raw):
    if raw is None:
        return None
    shape(raw,("receipt_ref","grant_ref","principal_id","audience_ref","request_sha256",
               "valid_from","expires_at","host_verified","revoked"))
    for k in ("receipt_ref","grant_ref","principal_id","audience_ref"):
        identity(raw[k],k)
    _sha(raw["request_sha256"])
    a,b=_utc(raw["valid_from"]),_utc(raw["expires_at"])
    require(a<b and (b-a).total_seconds()<=86400,"bounded authorization lifetime required")
    _bool(raw["host_verified"]);_bool(raw["revoked"])
    return dict(raw)


def _usage(raw,binding,meter_ref):
    if raw is None:
        return None
    shape(raw,("receipt_ref","meter_ref","request_sha256","complete","handler_executed",*METERS))
    identity(raw["receipt_ref"],"receipt_ref")
    require(raw["meter_ref"]==meter_ref,"mixed or mismatched meter source")
    _sha(raw["request_sha256"])
    require(raw["request_sha256"]==binding,"usage receipt not bound to request")
    _bool(raw["complete"])
    require(raw["handler_executed"] is None or type(raw["handler_executed"]) is bool,"invalid handler evidence")
    for k in METERS:
        nullable(raw[k])
    return dict(raw)


def _rates(raw):
    shape(raw,("price_ref","currency",*METERS))
    identity(raw["price_ref"],"price_ref")
    require(raw["currency"]=="USD","only synthetic USD nano-unit model supported")
    _limits(raw,METERS)
    return dict(raw)


def _authorized(req,binding,a,p,s):
    return (a is not None and p is not None and s["service_id"] in p["allowed_services"]
            and a["host_verified"] and not a["revoked"] and a["principal_id"]==req["principal_id"]
            and a["audience_ref"]==s["audience_ref"] and a["request_sha256"]==binding
            and req["operation_ref"]==s["operation_ref"]
            and _utc(a["valid_from"])<=_utc(req["observed_at"])<_utc(a["expires_at"]))


def _limit_state(req,policy,used,minute_count):
    if minute_count>=policy["max_calls_per_minute"]:
        return "rate-limited"
    if (used["calls"]+1>policy["max_calls"] or
        used["cpu_ms"]+req["reserve_cpu_ms"]>policy["max_cpu_ms"] or
        used["egress_bytes"]+req["reserve_egress_bytes"]>policy["max_egress_bytes"]):
        return "quota-exceeded"
    return None


def _reserve(req,used):
    used["calls"]+=1
    used["cpu_ms"]+=req["reserve_cpu_ms"]
    used["egress_bytes"]+=req["reserve_egress_bytes"]


def evaluate(*,registry,capture,services,principals,rates,events):
    reg=normalize(registry)
    shape(capture,("source_ref","meter_ref","window_start","window_end","as_of","complete"))
    for k in ("source_ref","meter_ref"):
        identity(capture[k],k)
    start,end,now=map(_utc,(capture["window_start"],capture["window_end"],capture["as_of"]))
    require(start<end<=now and (end-start).total_seconds()<=31*86400 and _utc(reg["as_of"])<=now,
            "invalid bounded capture chronology")
    _bool(capture["complete"])
    services=_services(services,{r["manifest"]["site_id"] for r in reg["sites"]})
    principals=_principals(principals,services)
    rates=_rates(rates)
    require(type(events) is list and len(events)<=100000,"bounded receipt list required")
    unique={}
    for raw in events:
        shape(raw,("request","authorization","usage"))
        req=raw["request"]
        binding=request_digest(req)
        sid=req["service_id"]
        require(sid in services and req["site_id"]==services[sid]["site_id"],"request outside exact service scope")
        require(start<=_utc(req["observed_at"])<end,"request outside half-open capture")
        event={"request":dict(req),"authorization":_auth(raw["authorization"]),
               "usage":_usage(raw["usage"],binding,capture["meter_ref"])}
        key=req["request_ref"]
        require(key not in unique or unique[key]==event,"conflicting duplicate request")
        unique[key]=event
    service_used=defaultdict(Counter)
    principal_used=defaultdict(Counter)
    service_minutes=Counter()
    principal_minutes=Counter()
    attempted_minutes=Counter()
    attempts=Counter()
    service_known=defaultdict(Counter)
    service_known_count=defaultdict(Counter)
    seen_auth,seen_usage,seen_sequences=set(),set(),set()
    decisions=[]
    known=Counter()
    known_count=Counter()
    outcomes=Counter()
    last_time=start
    for event in sorted(unique.values(),key=lambda x:x["request"]["sequence"]):
        req,a,u=event["request"],event["authorization"],event["usage"]
        at=_utc(req["observed_at"])
        require(req["sequence"] not in seen_sequences and at>=last_time,"duplicate sequence or nonmonotone capture")
        seen_sequences.add(req["sequence"]);last_time=at
        for rec,seen in ((a,seen_auth),(u,seen_usage)):
            if rec is not None:
                require(rec["receipt_ref"] not in seen,"receipt reused across distinct requests")
                seen.add(rec["receipt_ref"])
        sid,pid=req["service_id"],req["principal_id"]
        s,p=services[sid],principals.get(pid)
        minute=req["observed_at"][:16]
        attempted_minutes[sid,minute]+=1
        attempts[sid]+=1
        su,pu=service_used[sid],principal_used[pid]
        if not _authorized(req,request_digest(req),a,p,s):
            decision="denied"
        elif not s["read_only"] or not s["rollback_verified"] or not s["abuse_controls_verified"]:
            decision="service-hold"
        elif not capture["complete"]:
            decision="insufficient-history"
        elif (req["request_bytes"]>s["max_request_bytes"] or req["reserve_cpu_ms"]>s["max_cpu_ms_per_call"]
              or req["reserve_egress_bytes"]>s["max_egress_bytes_per_call"]):
            decision="resource-limit"
        else:
            x=_limit_state(req,s,su,service_minutes[sid,minute])
            y=_limit_state(req,p,pu,principal_minutes[pid,minute])
            if "rate-limited" in (x,y):
                decision="rate-limited"
            elif x or y:
                decision="quota-exceeded"
            else:
                decision="admitted-simulation"
                _reserve(req,su);_reserve(req,pu)
                service_minutes[sid,minute]+=1
                principal_minutes[pid,minute]+=1
        findings=[]
        if u is not None and u["complete"]:
            for k in METERS:
                if u[k] is not None:
                    known[k]+=u[k]
                    known_count[k]+=1
                    service_known[sid][k]+=u[k]
                    service_known_count[sid][k]+=1
            if u["handler_executed"] is True and decision!="admitted-simulation":
                findings.append("handler-executed-despite-model-denial")
            if decision=="admitted-simulation":
                if u["cpu_ms"] is not None and u["cpu_ms"]>req["reserve_cpu_ms"]:
                    findings.append("cpu-reservation-overrun")
                if u["egress_bytes"] is not None and u["egress_bytes"]>req["reserve_egress_bytes"]:
                    findings.append("egress-reservation-overrun")
        outcomes[decision]+=1
        decisions.append({"request_ref":req["request_ref"],"service_id":sid,"decision":decision,
                          "findings":findings,"external_execution_authorized":False})
    subtotal={k:known[k] for k in METERS}
    count={k:known_count[k] for k in METERS}
    complete=capture["complete"] and all(count[k]==len(unique) for k in METERS)
    model_cost=str(sum(subtotal[k]*rates[k] for k in METERS))
    peak=Counter()
    for (sid,_),n in attempted_minutes.items():
        peak[sid]=max(peak[sid],n)
    usage_by_service=[]
    for sid in sorted(services):
        quantities={k:service_known[sid][k] for k in METERS}
        coverage={k:service_known_count[sid][k] for k in METERS}
        full=capture["complete"] and all(coverage[k]==attempts[sid] for k in METERS)
        usage_by_service.append({"service_id":sid,"attempts":attempts[sid],"peak_attempts_per_utc_minute":peak[sid],
                                 "known_subtotal":quantities,"known_request_count":coverage,"complete":full,
                                 "conditional_cost_nano_usd":str(sum(quantities[k]*rates[k] for k in METERS)) if full else None})
    def reservations(mapping,keys):
        return [{"id":key,**{k:mapping[key][k] for k in ("calls","cpu_ms","egress_bytes")}} for key in sorted(keys)]
    report={"schema_version":VERSION,"capture":dict(capture),"registry_sha256":digest(reg),
            "policy_sha256":digest({"services":services,"principals":principals,"rates":rates}),
            "raw_rows":len(events),"unique_requests":len(unique),"duplicate_rows":len(events)-len(unique),
            "admitted":outcomes["admitted-simulation"],"decision_counts":dict(sorted(outcomes.items())),
            "decisions":decisions,"service_reservations":reservations(service_used,services),
            "principal_reservations":reservations(principal_used,principals),"service_usage":usage_by_service,
            "usage":{"known_subtotal":subtotal,"known_request_count":count,"complete":complete,
                     "known_linear_cost_nano_usd":model_cost,
                     "conditional_cost_nano_usd":model_cost if complete else None,"price_ref":rates["price_ref"]},
            "invoice_amount":None,"payment_enabled":False,"production":"HOLD","external_execution_authorized":False}
    return {**report,"report_sha256":digest(report)}
