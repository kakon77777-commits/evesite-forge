# WIGL-02 | Cloudflare 流量、算力、配額與成本治理

Status: offline reference, Production HOLD. Continues Draft PR #4. No real telemetry, account access, spend, provider API, resource mutation, billing activation or deployment.

## 1. Metering boundary

Cloudflare's official Workers pricing and limits docs, checked 2026-12-20:
- https://developers.cloudflare.com/workers/platform/pricing/
- https://developers.cloudflare.com/workers/platform/limits/
- https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/

The documented Standard example is USD 5/account/month, 10M included requests and 30M included CPU milliseconds; incremental rates USD 0.30/M requests and USD 0.02/M CPU ms. Free has 100,000 requests/day. Direct static serving and Workers Caching are distinct: according to the pricing footnote, Workers Caching hits remain request-metered even if no Worker CPU runs. Actual plan, discounts, account-sharing, billing-cycle boundaries, product exceptions and current prices must be checked by the operator. The synthetic price contract is **not** an authoritative provider catalog or future pricing promise.

- `metered_requests` and `cpu_ms` are independent account-wide provider-meter inputs. `http_requests`, `worker_invocations` and `cache_hits` are context only. Never infer billable units from context, cache ratio, CDN hit, HTTP pageviews, or Worker invocation count. CPU aggregate cannot establish per-invocation CPU limit compliance.
- Account scope includes all usage sharing the entitlement including Pages Functions and any other usage included in the relevant provider meter, not just registered sites. Account-day capture must explicitly assert `complete_account_day: true`; this is an unauthenticated operator assertion, not automatically verified provider evidence. Individual metrics can still be unknown (null). Reject partial-day records, future/out-of-cycle days, different meter sources, conflicting duplicate days and unknown site references. Identical days deduplicate after canonical site partition ordering.
- Scope uses K02 normalized canonical IDs. WIGL-01 registry digest remains the join key. Optional site usage partitions must refer to selected canonical sites, must not overlap (operator must establish disjoint attribution), and their known subtotal cannot exceed known account totals. Residual includes all unassigned or unknown partition consumption. No allocation of base fee or shared free allowance; shared resources and unattributed traffic are not double charged.
- A single explicit 28–31 day billing period with UTC day-aligned boundaries and one tariff is supported. No assumptions about actual account anniversary; verify billing dates. No mid-cycle upgrades, proration or entitlement resets. `as_of` is an exclusive count of fully elapsed UTC days.

## 2. Calculation and projection

Money is integer nano-USD internally (1 USD = 1,000,000,000 nano-USD), decimal-string encoding in reports. 1 cent = 10,000,000 nano-USD. No binary floating rounding of charge. Input measurements must be nonnegative integers; source must provide exact whole CPU ms or document conversion externally. Fractional CPU meter support is not assumed.

For the paid tariff, the conditional subscription-plus-meter cost is the base fee plus excess account requests times request rate plus excess account CPU ms times CPU rate. The allowance is subtracted once for the entire account in the explicit billing cycle. Known daily meters give a conditional lower bound **under this simplified pricing model**, not actual cash spent or an invoice; missing metrics cannot be replaced by zero. Zero known subtotal with zero known days is explicitly not evidence of zero use.

Projection only if all elapsed UTC days from cycle start have both meters. Add to the measured subtotal the remaining days multiplied by min, ceil-mean (total remaining units rounded up), or max observed daily usage per meter. Scenarios are independent per meter and are not probabilistic prediction intervals or guaranteed bounds. One day is sufficient mechanically, not necessarily representative. Completed cycle collapses the three scenarios to the observed model calculation. Missing days or missing metered units suppress projection, without inventing estimates. Budget states distinguish observed-over (conditional lower bound above budget), projected-over, scenario-risk, within-scenarios and unknown. These statuses do not imply a Cloudflare spending limit or that an outage will be prevented.

Free-plan request quotas are assessed for each complete UTC day independently. A missing meter yields unknown; exact limit is within. No automatic paid overage, no hard-limit enforcement, no paid-plan daily quota; actual rejected/throttled requests require separate evidence. No inference about per-invocation CPU limit from daily aggregate.

## 3. Evidence and integration

The report contains canonical daily records, coverage, conditional scenarios, tariff and registry bindings and SHA-256 content fingerprint. Digests detect accidental drift, not authenticity. WIGL-02 does not write K11; the trusted host may later present a distinct estimate with explicit cadence, basis and source references, only after checking existing K11 entries for duplicate account/cycle billing identity. Do not treat a projection as reconciled invoice; other products (KV, D1, R2, Durable Objects, Logpush, etc.), credits, tax, rounding, contracted prices, FX and subscriptions outside this model are excluded. Keep real logical IDs, telemetry, cost records and account mapping in private storage. EML-P adapter can consume exact integer quantities and money strings, preserving null and units. No EML-P compiler dependency. No K12 authority addition or K15/K16 runtime integration.

## 4. Reproducible synthetic example

From root:
```python
import json
from pathlib import Path
from core.infrastructure_governance.cost import evaluate

registry = json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case = json.loads(Path("examples/infrastructure-governance/synthetic-workers-cost.json").read_text())
report = evaluate(registry=registry, **case)
assert report["projection"]["expected_nano_usd"] == "8220000000"
assert report["budget_status"] == "projected-over"
```

Synthetic account observes two identical days; projecting 31 days yields 15.5M requests and 108.5M CPU ms: 5.00 + 1.65 + 1.57 = USD 8.22. This is a synthetic test, not the company's bill.

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Tests cover scope, tariff, day coverage, missing/null, duplicate/conflict, source mixing, independent meters, quota, partition residual/rejection, account-level entitlement, scenarios, budget and digest. Existing Validate CI already discovers WIGL tests. Next: WIGL-03 route/cache audit using provider evidence to measure metered changes rather than equating cache hit with request savings.
