# WIGL-04 | 網站效能觀測、渲染基線與效能退化治理

Status: offline reference / synthetic evidence only / Production HOLD. Continues Draft PR #4. No browser scans, RUM installation, analytics connection, provider access, release changes, public telemetry or external execution.

## 1. 指標與解釋邊界

Google web.dev references checked 2026-12-20:
- https://web.dev/articles/lcp
- https://web.dev/articles/fcp
- https://web.dev/articles/ttfb
- https://web.dev/articles/defining-core-web-vitals-thresholds

| Metric | Good (inclusive) | Poor (exclusive) | Definition |
| --- | ---: | ---: | --- |
| LCP p75 | 2500 ms | 4000 ms | largest eligible content element rendering |
| FCP p75 | 1800 ms | 3000 ms | initial content rendering |
| TTFB p75 | 800 ms | 1800 ms | first response byte timing, aligned to the capture profile |

Values between these boundaries need improvement. These are reference diagnostic thresholds, not universal SLAs. Only LCP of these three is a Core Web Vital; INP and CLS are not measured here. TTFB is an approximate loading diagnostic, not standalone proof of origin processing latency. FCP and LCP may include preceding navigation costs. No causal attribution, full Core Web Vitals certification, search-ranking claim or release approval follows. Lab samples are diagnostics, not real-user field evidence.

## 2. 同質群組與資料契約

Call `core.infrastructure_governance.performance.evaluate(registry=..., as_of=..., policy=..., cohorts=...)`. Each cohort contains eight explicit axes: canonical K02 site ID, logical origin reference, logical route reference, device (mobile/desktop/tablet), network reference, region reference, mode (field/lab), and metric. No URLs, host secrets, IP addresses, user IDs or individual sessions are needed. Logical IDs are asserted by the private operator; K02 validates the site only, not existence or ownership of the asserted route/origin. Do not alias different actual origins, device profiles, traffic types or network classes to the same identifier. Unknown strata must not be asserted as established cohorts. No cross-cohort pooling or average of percentiles. Missing expected cohorts must be supplied with null captures; absence of a row does not establish complete inventory.

Each baseline/current capture is null (missing) or includes:
- Unique metric-specific receipt reference; source and profile references identifying measurement semantics, method/version, eligibility rule, sampling frame, quantization, browser/network/cache settings and timing definitions; revision reference (may differ between windows).
- Strict UTC start/end, ending no later than as_of, explicit complete flag, eligible_count (nonnegative or null).
- Exact frequency histogram of integer millisecond values and positive integer counts, unique per value, or null if unavailable. Empty histogram means zero observed samples, not zero latency. Exact histogram here means exact frequencies of the submitted whole-millisecond values; an external producer must use consistent quantization. Coarse bins, percentile-only exports or weighted samples cannot be substituted as exact frequencies. No raw browser events required.

The model accepts at most 2,000 cohorts, 10,000 distinct values per capture and 100,000 bins total. It rejects malformed records, unknown keys, alias site IDs, unsafe logical IDs, invalid timestamps, duplicate cohort/receipt IDs, negative or fractional values, boolean counts, or histogram counts above a known denominator. This is a local API, not an untrusted ingestion service; trusted host must bound input bytes and authenticate evidence separately. Report includes receipts and must remain private for real observations.

## 3. 精確 P75 與樣本治理

Nearest-rank p75 is the value at sorted rank ceil(3N/4), using cumulative histogram counts without expansion or floating arithmetic. No interpolation. Counts and durations are integer. Calculate coverage = observed samples / eligible navigations for that metric under the asserted capture profile. Coverage basis points displayed rounded down; coverage-change comparison uses exact integer cross-products. Missing, incomplete or unknown-denominator captures suppress p75 and comparison; current captures past max_age_seconds become stale; too few samples or too little coverage yields insufficient-samples. Historical baseline freshness is not checked against now; the comparison instead constrains gap to current. A literal zero latency is a valid measured integer, distinct from missing.

Baseline and current must share source and profile identifiers, equal-duration nonoverlapping sequential UTC windows, gap within policy, and coverage shift within the explicit tolerance. Revisions may change; the model does not infer a change is causally responsible. No requirement for equal counts if both meet minimum sample and coverage thresholds. This does not prove representativeness; traffic mix, seasonal and selection bias, missing-not-at-random and sample correlation must be independently examined. No p-value, confidence interval or significance claim.

## 4. 退化裁決

The explicit local policy sets minimum samples, minimum coverage, maximum coverage difference (basis points), current max age, max inter-window gap, absolute latency change and relative change thresholds. Any worsening reference band is a regression, even if below tripwires. Otherwise, a positive change exceeding or equaling **both** configured absolute and relative thresholds is a regression; symmetric improvement rules apply. At a zero baseline, relative change is undefined (null) and only the absolute tripwire or band transition is used. Unchanged or small changes are stable-within-policy, which does not mean fast, healthy or statistically equivalent. A poor current band remains visible independently of a stability result. Missing/low/stale evidence or incomparable profiles/windows suppress delta. Report is deterministic, SHA-256 bound to normalized K02 registry and policy; hashes are integrity indicators, not verified signatures.

Decisions are diagnostic strings only. Never change CDN rules, render pipeline, cache TTL, deployment, production status or release gate automatically. WIGL-03 route references may be linked by a trusted adapter; no assumption that route configuration is responsible for a latency shift. K10/K12/K15/K16 remain unchanged. JSON integer units, nullable missing data and deterministic report are suitable for an EML-P adapter; exact compiler compatibility is not tested and no runtime dependency added.

## 5. 合成重播

```python
import json
from pathlib import Path
from core.infrastructure_governance.performance import evaluate

registry = json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case = json.loads(Path("examples/infrastructure-governance/synthetic-performance.json").read_text())
report = evaluate(registry=registry, **case)
for row in report["cohorts"]:
    print(row["cohort"]["metric"], row["baseline"]["p75_ms"], row["current"]["p75_ms"], row["decision"])
assert report["production"] == "HOLD"
```

Fabricated data, 100 eligible navigations per metric per window:

| Metric | Baseline samples | Current samples | Baseline P75 | Current P75 | Decision |
| --- | ---: | ---: | ---: | ---: | --- |
| LCP | 100 | 100 | 2400 | 4200 | regression |
| FCP | 100 | 100 | 2000 | 1500 | improvement |
| TTFB | 100 | 5 | 700 | unknown | insufficient-evidence |

Fixture policy: 50 minimum samples, 80% coverage, 10 percentage points maximum coverage shift, 48-hour current freshness, 24-hour max gap, 100 ms and 10% change tripwires. These are illustrative governance choices, not universal statistically validated defaults. Verify with:
```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Next WIGL-05: search indexing/migration, canonical/sitemap/redirect evidence and explicit uncertainty.
