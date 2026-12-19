# WIGL-01 | 全域網站資產盤點、營運基線與治理狀態模型

Status: offline engineering increment; Production HOLD. Extends WIGL-00 on Draft PR #4, based on the K00–K19 RC branch. No external execution, provider data retrieval, credential access, publication or live inventory verified.

## Contract

- Use K02 normalize/statistics directly; K02's canonical site identity is the only accepted observation key. Reject aliases, unregistered sites and unknown metric IDs. K04 trusted operator may pass the pinned snapshot from get_snapshot(revision)["snapshot"]; the WIGL result binds its normalized content by SHA-256. This is not a second registry or a durable revision ledger.
- Matrix axes are sorted canonical site IDs and selected WIGL-00 metrics. Each cell has its metric unit, state, value, source, sample count and deduplicated evidence records with digests. Per-site inventory is a projection of declared classification, lifecycle and counts of linked assets. Fleet counts preserve K02's deduplication semantics; shared deployment links are not physical replicas. Unknown completeness/live verification stays unknown, not zero.
- Explicit UTC second-resolution timestamps, one exact observation window [start,end), evaluation as-of no earlier than the end or K02 recording time. Input mismatches reject the full snapshot, no silent cross-window aggregation. Freshness measures age of the window end, not source ingestion time; WIGL-00 has no collection timestamp. Freshness policy must be supplied (0 to 365 days). No default threshold silently applied.
- Count and latency metrics are not interchangeable. Conflicting assertions (source/state/value/sample count) retain all evidence but yield no selected value. Identical records deduplicate by content hash; equivalent assertions with different evidence references preserve both references. Missing = no record; unknown = explicit null observation; stale = observed but window age exceeds policy; conflict = incompatible evidence; observed zero is valid. Conflict takes priority over stale. Stale values remain in evidence, not the selected numeric cell.
- Bounds: 100,000 cells and 100,000 observations; K02 and WIGL-00 validation apply. No internal URLs, repository names, credentials or raw traffic are required for this computation. Logical site IDs and evidence references may still be private; keep real output and data outside Git/Pages/CI.
- Snapshot digest uses sorted keys, compact Python JSON with ASCII escaping, finite numbers only. It detects accidental drift, not authenticity or signatures. Diff accepts trusted locally generated snapshots and verifies their digest; never accept model-supplied snapshots as proof of provenance. An attacker who can forge the entire snapshot can recalculate the hash.
- Historical comparison exposes unchanged versus changed cells, site/metric additions/removals, and registry digest drift. Numeric deltas only when both cells are observed, source and unit match, window durations and freshness policy match, and chronological window/evaluation order is nondecreasing. Same-window corrected observations are explicitly allowed. Delta is descriptive, not a causal inference or growth-rate claim; sample mix or source methodology may differ.

## Local operator API

From repository root, synthetic data only:
```python
import json
from pathlib import Path
from core.infrastructure_governance.baseline import snapshot, diff

registry = json.loads(Path("examples/registry/synthetic-registry.json").read_text())
row = json.loads(Path("examples/infrastructure-governance/synthetic-observation.json").read_text())
row.update(site_id="research-a", window_start="2026-12-15T00:00:00Z",
           window_end="2026-12-19T00:00:00Z")
policy = dict(window_start=row["window_start"], window_end=row["window_end"],
              as_of="2026-12-20T00:00:00Z", metrics=["worker_invocations"],
              max_age_seconds=86400)
a = snapshot(registry, [row], **policy)
b = snapshot(registry, [dict(row, value=1300)], **policy)
assert diff(a, b)["changes"][0]["delta"] == 100
```

## EML-P interoperability

The versioned scalar JSON representation has explicit axes and nullable cells. A future EML-P adapter may project values, state masks, units and evidence indices into a matrix without changing canonical identity, metric windows or unknown semantics. Do not coerce null to zero, transport authorization or execute rules from data. Python JSON hash is a reference implementation; cross-language canonical numeric encoding and differential testing against an actual compiler are pending. No compiler dependency or performance claim is introduced.

## Verification

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
python -m core.infrastructure_governance.contract examples/infrastructure-governance/synthetic-observation.json
```
WIGL tests use existing K02 synthetic manifest/registry fixtures, adversarial malformed input, exact-window checks, shared assets, missing/unknown/zero/stale/conflict separation, dedup/reorder, input immutability, digest and delta checks. The Validate workflow executes both commands on the PR alongside K00–K19 checks. The previous WIGL-00 direct-script invocation was not portable from the root; use unittest discovery instead. The WIGL-00 parser now rejects noncanonical UTC spelling and malformed metric types and bounds file reads.

## Non-goals and next gate

No private operational data, real Cloudflare/GSC connectors, real billing or autonomous operation; no K12 grant added, K15 tool exposure or K16 scheduled task. K04 persistence, authenticated evidence collection and independent provider mapping require separately scoped operational integration. WIGL-02 introduces provider-specific measurement and billable-unit contracts; no invoice saving can be inferred from this baseline.
