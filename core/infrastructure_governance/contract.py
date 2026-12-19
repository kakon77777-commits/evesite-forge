"""WIGL-00 strict offline observation contract, never an execution authority."""
from __future__ import annotations

import json
import pathlib
import re
import sys
from datetime import datetime, timezone

SCHEMA = "evesite-forge/wigl-observation/v1"
METRICS = {
    "http_requests": "count",
    "worker_invocations": "count",
    "cache_hits": "count",
    "search_impressions": "count",
    "search_clicks": "count",
    "lcp_p75": "milliseconds",
    "fcp_p75": "milliseconds",
    "ttfb_p75": "milliseconds",
    "billing_usd": "usd",
}
MAX_BYTES = 65536

class EvidenceError(ValueError):
    pass

def _require(condition, message):
    if not condition:
        raise EvidenceError(message)

def _utc(value):
    _require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value, re.ASCII), "canonical UTC timestamp required")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvidenceError("invalid timestamp") from exc
    _require(dt.tzinfo is not None and dt.utcoffset().total_seconds() == 0,
             "timestamps must explicitly be UTC")
    return dt.astimezone(timezone.utc)

def validate(value):
    _require(type(value) is dict, "observation must be object")
    fields = {"schema_version", "site_id", "source", "window_start", "window_end",
              "metric", "unit", "value", "state", "sample_count", "evidence_ref"}
    _require(set(value) == fields, "missing or extra fields")
    _require(value["schema_version"] == SCHEMA, "unsupported schema")
    for key in ("site_id", "source", "evidence_ref"):
        s = value[key]
        _require(isinstance(s, str) and 1 <= len(s) <= 128 and
                 all(ch.isascii() and (ch.isalnum() or ch in "-_./:") for ch in s),
                 f"invalid {key}")
    _require(isinstance(value["metric"], str) and value["metric"] in METRICS, "unknown metric")
    _require(value["unit"] == METRICS[value["metric"]], "metric unit mismatch")
    _require(_utc(value["window_start"]) < _utc(value["window_end"]), "invalid window")
    _require(value["state"] in ("observed", "unknown"), "unknown evidence state")
    count = value["sample_count"]
    _require(type(count) is int and count >= 0, "invalid sample_count")
    v = value["value"]
    if value["state"] == "unknown":
        _require(v is None and count == 0, "unknown must be null with zero samples")
    else:
        _require(type(v) in (int, float) and 0 <= v < 10**15 and
                 count > 0, "invalid observed value or sample count")
        if value["metric"] in {"http_requests", "worker_invocations", "cache_hits",
                               "search_impressions", "search_clicks"}:
            _require(type(v) is int, "count metric must be integer")
    return dict(value)

def load_bytes(raw):
    _require(isinstance(raw, bytes) and 0 < len(raw) <= MAX_BYTES, "size limit")
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(EvidenceError("invalid nonfinite value")),
                          object_pairs_hook=_unique_pairs)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise EvidenceError("invalid UTF-8 JSON") from exc
    return validate(data)

def _unique_pairs(pairs):
    obj = {}
    for key, val in pairs:
        _require(key not in obj, "duplicate key")
        obj[key] = val
    return obj

def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m core.infrastructure_governance.contract <offline-json>", file=sys.stderr)
        return 2
    try:
        # Operator-supplied local synthetic file only. Never fetch URLs.
        p = pathlib.Path(args[0])
        with p.open("rb") as stream:
            obs = load_bytes(stream.read(MAX_BYTES + 1))
        print(json.dumps({"status": "valid", "metric": obs["metric"], "site_id": obs["site_id"],
                          "external_execution_authorized": False}, sort_keys=True))
        return 0
    except (EvidenceError, OSError) as exc:
        print(f"WIGL rejected: {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())

