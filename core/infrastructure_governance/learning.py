"""WIGL-09: deterministic synthetic cross-site candidate lifecycle replay.

Receipts are trusted-host synthetic assertions, not signatures or live authority.
No provider operations, state writes, network, or executable policy payloads.
"""
from __future__ import annotations

import re

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import METRICS, _utc
from core.infrastructure_governance.cost import require, shape, integer

VERSION="evesite-forge/wigl-learning/v1"
STAGES=("source","synthetic","canary","review","approval","rollback")
STATES=("proposed","source-supported","synthetic-passed","canary-simulated",
        "reviewed","offline-approved","rollback-rehearsed")
LOWER_METRICS={"lcp_p75","fcp_p75","ttfb_p75","worker_invocations"}
POLICY_FIELDS=("metric","unit","min_samples","min_improvement","max_error_increase","max_age_seconds")
PROPOSAL_FIELDS=("proposal_id","source_site","target_site","rule_ref","cohort_ref",
                 "registry_sha256","policy_sha256","baseline_sha256","candidate_sha256",
                 "created_at","expires_at")
RECEIPT_FIELDS=("receipt_ref","stage","actor_ref","site_id","recorded_at","mode",
                "payload","proposal_sha256","previous_sha256")


def _sha(v):
    require(isinstance(v,str) and re.fullmatch(r"[0-9a-f]{64}",v),"SHA-256 required")


def _bool(v):
    require(type(v) is bool,"explicit boolean required")


def _policy(p):
    shape(p,POLICY_FIELDS)
    require(isinstance(p["metric"],str) and p["metric"] in LOWER_METRICS and
            p["unit"]==METRICS[p["metric"]],"unsupported lower-is-better metric/unit")
    require(integer(p["min_samples"])>0 and integer(p["min_improvement"])>0,
            "positive sample and improvement floors required")
    integer(p["max_error_increase"])
    require(0<integer(p["max_age_seconds"])<=31*86400,"bounded candidate lifetime required")


def _proposal(p,reg,policy,now):
    shape(p,PROPOSAL_FIELDS)
    for k in PROPOSAL_FIELDS[:5]:
        identity(p[k],k)
    for k in PROPOSAL_FIELDS[5:9]:
        _sha(p[k])
    require(p["baseline_sha256"]!=p["candidate_sha256"],"candidate is a no-op")
    require(p["registry_sha256"]==digest(reg) and p["policy_sha256"]==digest(policy),
            "registry or policy binding mismatch")
    start,end=_utc(p["created_at"]),_utc(p["expires_at"])
    require(_utc(reg["as_of"])<=start<=now and start<end and
            (end-start).total_seconds()<=policy["max_age_seconds"],"invalid candidate chronology")
    sites={x["manifest"]["site_id"]:x["manifest"] for x in reg["sites"]}
    a,b=p["source_site"],p["target_site"]
    require(a!=b and a in sites and b in sites,"distinct canonical site IDs required")
    left,right=sites[a],sites[b]
    require(left["lifecycle"]==right["lifecycle"]=="operating" and
            left["site_type"]==right["site_type"] and
            left["classification"]==right["classification"] and
            left["governance"]["policy_id"]==right["governance"]["policy_id"],
            "incompatible declared site scope")
    return start,end


def _measure(data,proposal,policy):
    shape(data,("sample_count","baseline_value","candidate_value","baseline_errors",
                "candidate_errors","cohort_ref","metric","unit","complete"))
    require(data["cohort_ref"]==proposal["cohort_ref"] and data["metric"]==policy["metric"]
            and data["unit"]==policy["unit"],"mixed metric, unit or cohort")
    n=integer(data["sample_count"])
    a,b=integer(data["baseline_value"]),integer(data["candidate_value"])
    ae,be=integer(data["baseline_errors"]),integer(data["candidate_errors"])
    _bool(data["complete"])
    require(ae<=n and be<=n,"error counts exceed matched sample count")
    if not data["complete"]:return "incomplete-evidence"
    if n<policy["min_samples"]:return "insufficient-samples"
    if a-b<policy["min_improvement"]:return "insufficient-improvement"
    if be-ae>policy["max_error_increase"]:return "guardrail-regression"
    return None


def _decision(stage,payload,proposal,policy):
    if stage in STAGES[:3]:
        return _measure(payload,proposal,policy)
    if stage=="review":
        shape(payload,("accepted",));_bool(payload["accepted"])
        return None if payload["accepted"] else "review-declined"
    if stage=="approval":
        shape(payload,("accepted","scope"));_bool(payload["accepted"])
        require(payload["scope"]=="offline-rehearsal","no live approval scope")
        return None if payload["accepted"] else "approval-declined"
    shape(payload,("restored_sha256","started_sha256","verified"))
    _sha(payload["restored_sha256"]);_sha(payload["started_sha256"]);_bool(payload["verified"])
    if (not payload["verified"] or payload["restored_sha256"]!=proposal["baseline_sha256"]
            or payload["started_sha256"]!=proposal["candidate_sha256"]):
        return "rollback-not-reproduced"
    return None


def evaluate(*,registry,policy,proposal,receipts,as_of):
    """Replay one exact candidate prefix. A failed stage cannot be advanced.

    All stage actors are distinct logical IDs, not authenticated identities.
    Sample counts and hash assertions are input evidence, not measured here.
    """
    now=_utc(as_of)
    reg=normalize(registry)
    require(reg["provenance"]["kind"]=="synthetic","synthetic registry only")
    _policy(policy)
    last,end=_proposal(proposal,reg,policy,now)
    require(type(receipts) is list and len(receipts)<=len(STAGES),"bounded stage prefix required")
    binding=digest(proposal)
    prior=binding
    seen=set();actors=set();verified=0;ledger=[];blocked=None
    for i,receipt in enumerate(receipts):
        require(blocked is None,"stage advancement after failed gate")
        shape(receipt,RECEIPT_FIELDS)
        stage=STAGES[i]
        require(receipt["stage"]==stage and receipt["mode"]=="synthetic","unexpected stage or mode")
        require(receipt["site_id"]==proposal["source_site" if i==0 else "target_site"],
                "receipt site mismatch")
        ref=identity(receipt["receipt_ref"],"receipt_ref")
        actor=identity(receipt["actor_ref"],"actor_ref")
        require(ref not in seen and actor not in actors,"duplicate receipt or non-independent actor")
        seen.add(ref);actors.add(actor)
        stamp=_utc(receipt["recorded_at"])
        require(last<stamp<end and stamp<=now,"receipt chronology or expiration failure")
        last=stamp
        require(receipt["proposal_sha256"]==binding and receipt["previous_sha256"]==prior,
                "receipt hash chain mismatch")
        blocked=_decision(stage,receipt["payload"],proposal,policy)
        prior=digest(receipt)
        ledger.append({"stage":stage,"receipt_sha256":prior,"passed":blocked is None,"reason":blocked})
        if blocked is None:verified+=1
    state="blocked" if blocked else ("expired" if now>=end else STATES[verified])
    return {"schema_version":VERSION,"proposal_sha256":binding,"chain_tip_sha256":prior,
            "state":state,"verified_stages":verified,"stages":ledger,
            "production_enabled":False,"external_execution_authorized":False,
            "live_canary_performed":False,"rollback_performed":False}
