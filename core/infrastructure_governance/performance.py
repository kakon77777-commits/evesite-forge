"""WIGL-04: deterministic offline performance cohorts and regression tripwires."""
from __future__ import annotations

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import _utc
from core.infrastructure_governance.cost import require, shape, integer

VERSION = "evesite-forge/wigl-performance/v1"
THRESHOLDS = {"lcp_p75": (2500, 4000), "fcp_p75": (1800, 3000), "ttfb_p75": (800, 1800)}
AXES = ("site_id", "origin_ref", "route_ref", "device", "network_ref", "region_ref", "mode", "metric")
MAX_COUNT = 10**9
MAX_MS = 86_400_000
BPS = 10_000


def _histogram(raw):
    require(type(raw) is list and len(raw) <= 10000, "bounded exact histogram required")
    rows = []
    seen = set()
    for item in raw:
        require(type(item) is list and len(item) == 2, "histogram pair required")
        ms, count = integer(item[0], MAX_MS), integer(item[1], MAX_COUNT)
        require(count > 0 and ms not in seen, "positive count and unique millisecond value required")
        seen.add(ms)
        rows.append([ms, count])
    require(sum(x[1] for x in rows) <= MAX_COUNT, "histogram count exceeds bound")
    return sorted(rows)


def _rank75(hist):
    total = sum(c for _, c in hist)
    if not total:
        return None
    rank = (3*total+3)//4
    for ms, count in hist:
        rank -= count
        if rank <= 0:
            return ms


def p75(histogram):
    """Exact nearest-rank p75 for whole-millisecond frequency pairs."""
    return _rank75(_histogram(histogram))


def band(metric, value):
    require(isinstance(metric, str) and metric in THRESHOLDS, "unsupported metric")
    if value is None:
        return None
    integer(value, MAX_MS)
    good, poor = THRESHOLDS[metric]
    return "good" if value <= good else "needs-improvement" if value <= poor else "poor"


def _policy(raw):
    shape(raw, ("min_samples", "min_coverage_bps", "max_coverage_delta_bps",
                "max_age_seconds", "max_gap_seconds", "absolute_delta_ms", "relative_delta_bps"))
    for key, limit in (("min_samples", MAX_COUNT), ("min_coverage_bps", BPS),
                       ("max_coverage_delta_bps", BPS), ("max_age_seconds", 31_536_000),
                       ("max_gap_seconds", 31_536_000), ("absolute_delta_ms", MAX_MS),
                       ("relative_delta_bps", 1_000_000)):
        integer(raw[key], limit)
    require(all(raw[k]>0 for k in ("min_samples","min_coverage_bps","absolute_delta_ms","relative_delta_bps")),
            "positive sample, coverage and tripwire policy required")
    return dict(raw)


def _capture(raw, metric, now, policy, current, seen):
    if raw is None:
        return {"state": "missing", "record": None, "sample_count": None, "p75_ms": None,
                "coverage_bps": None, "band": None}
    shape(raw, ("receipt_ref", "source_ref", "profile_ref", "revision_ref", "window_start",
                "window_end", "complete", "eligible_count", "histogram"))
    for key in ("receipt_ref","source_ref","profile_ref","revision_ref"):
        identity(raw[key], key)
    require(raw["receipt_ref"] not in seen, "duplicate metric receipt reference")
    seen.add(raw["receipt_ref"])
    start, end = _utc(raw["window_start"]), _utc(raw["window_end"])
    require(start < end <= now, "invalid completed capture window")
    require(type(raw["complete"]) is bool, "explicit completion flag required")
    eligible = raw["eligible_count"]
    if eligible is not None:
        integer(eligible, MAX_COUNT)
    hist = None if raw["histogram"] is None else _histogram(raw["histogram"])
    count = None if hist is None else sum(c for _, c in hist)
    require(eligible is None or count is None or count <= eligible, "sample count exceeds eligible count")
    coverage = count*BPS//eligible if eligible and count is not None else None
    state = "observed"
    if not raw["complete"] or count is None or eligible is None:
        state = "unknown"
    elif current and (now-end).total_seconds() > policy["max_age_seconds"]:
        state = "stale"
    elif count < policy["min_samples"] or coverage is None or coverage < policy["min_coverage_bps"]:
        state = "insufficient-samples"
    value = _rank75(hist) if state == "observed" else None
    return {"state": state, "record": {**raw, "histogram":hist}, "sample_count":count,
            "coverage_bps":coverage, "p75_ms":value, "band":band(metric,value)}


def _compare(a, b, policy):
    out = {"decision":"insufficient-evidence", "reason":"capture-not-observed",
           "delta_ms":None, "relative_change_bps":None}
    if a["state"] != "observed" or b["state"] != "observed":
        return out
    x,y = a["record"],b["record"]
    start1,end1,start2,end2 = map(_utc,(x["window_start"],x["window_end"],y["window_start"],y["window_end"]))
    # Compare coverage ratios exactly; display basis points are rounded down.
    coverage_shift = abs(a["sample_count"]*y["eligible_count"]-b["sample_count"]*x["eligible_count"])
    same_coverage = coverage_shift*BPS <= policy["max_coverage_delta_bps"]*x["eligible_count"]*y["eligible_count"]
    if (x["source_ref"] != y["source_ref"] or x["profile_ref"] != y["profile_ref"]
            or end1 > start2 or end1-start1 != end2-start2
            or (start2-end1).total_seconds()>policy["max_gap_seconds"] or not same_coverage):
        return {**out,"decision":"not-comparable","reason":"profile-window-or-coverage-mismatch"}
    before,after = a["p75_ms"],b["p75_ms"]
    delta = after-before
    rel = None if before == 0 else (1 if delta>=0 else -1)*(abs(delta)*BPS//before)
    material = abs(delta)>=policy["absolute_delta_ms"] and (before==0 or abs(delta)*BPS>=before*policy["relative_delta_bps"])
    bands = ("good","needs-improvement","poor")
    band_delta = bands.index(b["band"])-bands.index(a["band"])
    if delta>0 and (material or band_delta>0):
        decision = "regression"
    elif delta<0 and (material or band_delta<0):
        decision = "improvement"
    else:
        decision = "stable-within-policy"
    reason = "band-transition" if band_delta else "absolute-and-relative-tripwire" if material else "within-tripwire"
    if before==0 and material and not band_delta:
        reason = "zero-baseline-absolute-tripwire"
    return {"decision":decision,"reason":reason,"delta_ms":delta,"relative_change_bps":rel}


def evaluate(*, registry, as_of, policy, cohorts):
    reg = normalize(registry)
    now = _utc(as_of)
    require(_utc(reg["as_of"]) <= now, "registry newer than evaluation")
    policy = _policy(policy)
    sites = {x["manifest"]["site_id"] for x in reg["sites"]}
    require(type(cohorts) is list and 0<len(cohorts)<=2000,"bounded cohort list required")
    seen, receipts, rows = set(), set(), []
    bins = 0
    for raw in cohorts:
        shape(raw, ("cohort","baseline","current"))
        c = raw["cohort"]
        shape(c,AXES)
        for key in ("site_id","origin_ref","route_ref","network_ref","region_ref"):
            identity(c[key],key)
        require(c["site_id"] in sites,"canonical registered site required")
        require(c["device"] in ("mobile","desktop","tablet"),"explicit device cohort required")
        require(c["mode"] in ("field","lab"),"explicit measurement mode required")
        require(isinstance(c["metric"],str) and c["metric"] in THRESHOLDS,"unsupported metric")
        key = tuple(c[k] for k in AXES)
        require(key not in seen,"duplicate cohort")
        seen.add(key)
        a = _capture(raw["baseline"],c["metric"],now,policy,False,receipts)
        b = _capture(raw["current"],c["metric"],now,policy,True,receipts)
        bins += sum(len(x["record"]["histogram"] or []) for x in (a,b) if x["record"] is not None)
        require(bins<=100_000,"audit histogram bin budget exceeded")
        rows.append({"cohort":dict(c),"baseline":a,"current":b,**_compare(a,b,policy),
                     "interpretation":"field-cohort-only" if c["mode"]=="field" else "lab-diagnostic-only",
                     "external_execution_authorized":False})
    report={"schema_version":VERSION,"as_of":as_of,"registry_sha256":digest(reg),"policy":policy,
            "cohorts":sorted(rows,key=lambda x:tuple(x["cohort"][k] for k in AXES)),
            "fleet_p75":None,"production":"HOLD","external_execution_authorized":False}
    return {**report,"report_sha256":digest(report)}
