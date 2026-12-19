"""WIGL-03 exact-selector offline route audit, not a provider routing engine."""
from __future__ import annotations

import re

from core.registry.model import normalize, identity
from core.infrastructure_governance.baseline import digest
from core.infrastructure_governance.contract import _utc
from core.infrastructure_governance.cost import require, shape, nullable, integer

VERSION = "evesite-forge/wigl-edge-routes/v1"
FLAGS = ("authorization", "cookie", "query", "personalized", "worker_required")
CONTROLS = ("public_content_verified", "cache_key_verified", "response_equivalence_verified",
            "purge_verified", "rollback_verified")
METRICS = ("metered_requests", "cpu_ms", "worker_invocations")
PATH = re.compile(r"/(?:[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*/?)?", re.ASCII)


def _sha(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value), "SHA-256 required")


def _bool(value):
    require(type(value) is bool, "explicit boolean required")


def _receipt(raw, strategy, as_of):
    shape(raw, ("receipt_ref", "meter_scope_ref", "workload_sha256", "response_sha256",
                "strategy", "window_start", "window_end", "complete", "http_requests",
                "cache_hits", *METRICS))
    for key in ("receipt_ref", "meter_scope_ref"):
        identity(raw[key], key)
    for key in ("workload_sha256", "response_sha256"):
        _sha(raw[key])
    require(raw["strategy"] == strategy, "receipt strategy mismatch")
    require(_utc(raw["window_start"]) < _utc(raw["window_end"]) <= as_of,
            "receipt outside completed time window")
    _bool(raw["complete"])
    count = integer(raw["http_requests"])
    require(count > 0, "positive cohort size required")
    for key in ("cache_hits", *METRICS):
        nullable(raw[key])
    # Context is one recorded outcome per HTTP request, never a provider meter.
    for key in ("cache_hits", "worker_invocations"):
        require(raw[key] is None or raw[key] <= count, "context count exceeds cohort")
    return dict(raw)


def _compare(trial):
    a, b = trial["baseline"], trial["candidate"]
    matched = (a["complete"] and b["complete"] and a["receipt_ref"] != b["receipt_ref"]
               and all(a[k] == b[k] for k in ("meter_scope_ref", "workload_sha256",
                                             "response_sha256", "http_requests"))
               and _utc(a["window_end"]) <= _utc(b["window_start"])
               and (_utc(a["window_end"]) - _utc(a["window_start"])
                    == _utc(b["window_end"]) - _utc(b["window_start"])))
    if not matched:
        return None
    reductions = {k: None if a[k] is None or b[k] is None else a[k] - b[k] for k in METRICS}
    r, c, w = (reductions[k] for k in METRICS)
    if None in (r, c, w):
        classification = "unknown"
    elif min(r, c, w) < 0:
        classification = "tradeoff" if max(r, c, w) > 0 else "regression"
    elif r > 0:
        classification = "request-reduction"
    elif c > 0:
        classification = "cpu-only"
    elif w > 0:
        classification = "invocation-only"
    else:
        classification = "unchanged"
    return {"matched_http_requests": a["http_requests"], "reductions": reductions,
            "classification": classification, "invoice_savings": None}


def _route(raw, sites, as_of):
    shape(raw, ("route_id", "site_id", "host_ref", "path", "request_class",
                "current_strategy", "candidate_strategy", "controls", "trial"))
    for key in ("route_id", "site_id", "host_ref"):
        identity(raw[key], key)
    require(raw["site_id"] in sites, "canonical registered site required")
    path = raw["path"]
    require(isinstance(path, str) and len(path) <= 512 and PATH.fullmatch(path)
            and not any(x in (".", "..") for x in path.split("/")), "noncanonical exact path")
    req = raw["request_class"]
    shape(req, ("method", "visibility", *FLAGS))
    require(req["method"] in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "other"),
            "unsupported method class")
    require(req["visibility"] in ("public", "private", "unknown"), "unsupported visibility")
    for key in FLAGS:
        _bool(req[key])
    current, candidate = raw["current_strategy"], raw["candidate_strategy"]
    require(current in ("worker", "worker-cache") and candidate in ("worker-cache", "direct-static")
            and current != candidate, "unsupported optimization transition")
    controls = raw["controls"]
    shape(controls, ("evidence_ref", "ttl_seconds", *CONTROLS))
    identity(controls["evidence_ref"], "evidence_ref")
    for key in CONTROLS:
        _bool(controls[key])
    integer(controls["ttl_seconds"], 86400)
    trial = raw["trial"]
    if trial is not None:
        shape(trial, ("baseline", "candidate"))
        trial = {"baseline": _receipt(trial["baseline"], current, as_of),
                 "candidate": _receipt(trial["candidate"], candidate, as_of)}
    # No candidate ever represents a real request dispatch. Unknown or unsafe
    # class must not gain shared caching or bypass required Worker middleware.
    public = (sites[raw["site_id"]] == "public" and req["visibility"] == "public"
              and req["method"] in ("GET", "HEAD") and not any(req[k] for k in FLAGS))
    comparison = None
    if not public:
        decision, reason = "retain-worker", "protected-or-unknown-request-class"
    elif not all(controls[k] for k in CONTROLS) or controls["ttl_seconds"] == 0:
        decision, reason = "insufficient-evidence", "cache-safety-controls-incomplete"
    elif trial is None or (comparison := _compare(trial)) is None:
        decision, reason = "insufficient-evidence", "missing-or-unmatched-receipts"
    elif comparison["classification"] == "unknown":
        decision, reason = "insufficient-evidence", "unknown-meter-or-invocations"
    elif comparison["classification"] in ("request-reduction", "cpu-only", "invocation-only"):
        decision, reason = "candidate-only", "matched-cohort-reduction"
    else:
        decision, reason = "retain-worker", "no-unambiguous-reduction"
    # Retain current configuration even when current classification itself is unsafe.
    return {**raw, "trial": trial, "decision": decision, "reason": reason,
            "comparison": comparison, "configuration_change_authorized": False}


def evaluate(*, registry, as_of, routes):
    reg = normalize(registry)
    now = _utc(as_of)
    require(_utc(reg["as_of"]) <= now, "registry newer than audit")
    sites = {x["manifest"]["site_id"]: x["manifest"]["classification"]["audience"]
             for x in reg["sites"]}
    require(type(routes) is list and 0 < len(routes) <= 10000, "bounded route list required")
    result = []
    ids, selectors = set(), set()
    for raw in routes:
        row = _route(raw, sites, now)
        # Do not permit competing rules even across site IDs or request classes.
        selector = (row["host_ref"], row["path"], row["request_class"]["method"])
        require(row["route_id"] not in ids and selector not in selectors, "duplicate route selector or ID")
        ids.add(row["route_id"])
        selectors.add(selector)
        result.append(row)
    report = {"schema_version": VERSION, "as_of": as_of, "registry_sha256": digest(reg),
              "routes": sorted(result, key=lambda r: r["route_id"]), "production": "HOLD",
              "external_execution_authorized": False, "account_savings": None}
    report["report_sha256"] = digest(report)
    return report
