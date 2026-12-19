"""Deterministic, offline governance matrix over a validated K02 snapshot.

Trusted-host input only; no authority, network, registry or provider mutation.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime

from core.registry.model import normalize, statistics, timestamp
from core.infrastructure_governance.contract import METRICS, validate

VERSION = "evesite-forge/wigl-baseline/v1"
MAX_CELLS = 100_000
MAX_OBSERVATIONS = 100_000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def seconds(start, end):
    return int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())


def snapshot(registry, observations, *, window_start, window_end, as_of,
             metrics, max_age_seconds):
    """Return a new canonical snapshot; reject out-of-scope evidence altogether."""
    reg = normalize(registry)
    for name, value in (("window_start", window_start), ("window_end", window_end),
                        ("as_of", as_of)):
        timestamp(value, name)
    require(window_start < window_end <= as_of and reg["as_of"] <= as_of,
            "invalid evaluation chronology")
    require(type(max_age_seconds) is int and 0 <= max_age_seconds <= 31_536_000,
            "invalid freshness policy")
    require(type(metrics) is list and 0 < len(metrics) <= len(METRICS) and
            all(isinstance(m, str) and m in METRICS for m in metrics) and
            len(set(metrics)) == len(metrics), "invalid metric axis")
    metrics = sorted(metrics)
    sites = [row["manifest"]["site_id"] for row in reg["sites"]]
    require(len(sites) * len(metrics) <= MAX_CELLS, "matrix too large")
    require(type(observations) is list and len(observations) <= MAX_OBSERVATIONS,
            "invalid observation array")
    allowed = set(sites)
    grouped = defaultdict(dict)
    for raw in observations:
        obs = validate(raw)
        require(obs["site_id"] in allowed and obs["metric"] in metrics,
                "observation outside canonical site or metric scope")
        require(obs["window_start"] == window_start and obs["window_end"] == window_end,
                "observation window mismatch")
        grouped[obs["site_id"], obs["metric"]][digest(obs)] = obs

    stale = seconds(window_end, as_of) > max_age_seconds
    cells = []
    for site in sites:
        for metric in metrics:
            unique = grouped[site, metric]
            records = [unique[key] for key in sorted(unique)]
            # Multiple sources are not interchangeable; different values, sample
            # counts or asserted states are conflicts even within a source.
            signatures = {(x["source"], x["state"], x["value"], x["sample_count"])
                          for x in records}
            state, value, source, count = "missing", None, None, None
            if len(signatures) > 1:
                state = "conflict"
            elif records:
                item = records[0]
                source, count = item["source"], item["sample_count"]
                state = item["state"]
                if state == "observed":
                    state = "stale" if stale else "observed"
                    value = item["value"] if not stale else None
            cells.append({"site_id": site, "metric": metric, "unit": METRICS[metric],
                          "state": state, "value": value, "source": source,
                          "sample_count": count,
                          "evidence": [{"sha256": key, "record": unique[key]} for key in sorted(unique)]})
    summary = statistics(reg)
    endpoints = Counter(x["site_id"] for x in reg["endpoints"])
    domains = Counter(sid for x in reg["domains"] for sid in x["site_ids"])
    deployments = Counter(sid for x in reg["deployments"] for sid in x["site_ids"])
    inventory = []
    for row in reg["sites"]:
        manifest = row["manifest"]
        sid = manifest["site_id"]
        inventory.append({"site_id": sid, "site_type": manifest["site_type"],
                          "classification_declared": manifest["classification"],
                          "lifecycle_declared": manifest["lifecycle"],
                          "alias_count": len(row["aliases"]), "endpoint_count": endpoints[sid],
                          "domain_links": domains[sid], "deployment_links": deployments[sid],
                          "verified_live": None})
    result = {"schema_version": VERSION, "registry_sha256": digest(reg),
              "registry_as_of": reg["as_of"], "inventory": {
                  "counts": summary["counts"], "sites": inventory, "verified_live_websites": None,
                  "verified_production_deployments": None},
              "window_start": window_start, "window_end": window_end, "as_of": as_of,
              "max_age_seconds": max_age_seconds,
              "axes": {"site_id": sites, "metric": metrics}, "cells": cells,
              "external_execution_authorized": False}
    return {**result, "snapshot_sha256": digest(result)}


def _checked(value):
    require(isinstance(value, dict) and value.get("schema_version") == VERSION,
            "invalid baseline snapshot")
    body = {k: v for k, v in value.items() if k != "snapshot_sha256"}
    require(value.get("snapshot_sha256") == digest(body), "snapshot digest mismatch")
    require(value.get("external_execution_authorized") is False,
            "snapshot cannot authorize execution")
    return value


def diff(before, after):
    """Compare locally generated snapshots; hash is integrity, not authentication."""
    a, b = _checked(before), _checked(after)
    require(a["as_of"] <= b["as_of"], "reverse evaluation chronology")
    old = {(c["site_id"], c["metric"]): c for c in a["cells"]}
    new = {(c["site_id"], c["metric"]): c for c in b["cells"]}
    comparable_window = (seconds(a["window_start"], a["window_end"]) ==
                         seconds(b["window_start"], b["window_end"]) and
                         a["window_start"] <= b["window_start"] and
                         a["max_age_seconds"] == b["max_age_seconds"])
    changes = []
    for site, metric in sorted(old.keys() | new.keys()):
        x, y = old.get((site, metric)), new.get((site, metric))
        if x == y:
            continue
        comparable = (comparable_window and x is not None and y is not None and
                      x["state"] == y["state"] == "observed" and
                      x["source"] == y["source"] and x["unit"] == y["unit"])
        changes.append({"site_id": site, "metric": metric, "before": x, "after": y,
                        "delta": y["value"] - x["value"] if comparable else None})
    return {"schema_version": "evesite-forge/wigl-baseline-diff/v1",
            "before_sha256": a["snapshot_sha256"], "after_sha256": b["snapshot_sha256"],
            "registry_changed": a["registry_sha256"] != b["registry_sha256"],
            "changes": changes, "external_execution_authorized": False}
