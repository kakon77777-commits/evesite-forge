# WIGL-03 | 邊緣快取、路由裁決與 Worker 呼叫最小化

Status: offline reference / synthetic replay only / Production HOLD. Continues Draft PR #4. No live route discovery, cache access, purge, provider calls, rules generation, deployment, spend or authorization.

## 1. Separate routing from metering

Official Cloudflare documents checked 2026-12-20:
- https://developers.cloudflare.com/workers/cache/ (Workers Cache pricing)
- https://developers.cloudflare.com/workers/static-assets/billing-and-limitations/
- https://developers.cloudflare.com/workers/static-assets/binding/ (asset-first vs worker-first)

Direct static asset serving can avoid Worker charges under the documented applicable configuration. Workers Cache hits do not consume Worker CPU but are still request-metered; enabling Workers Cache can also cause normally free static/service-binding traffic to become request-metered. A CDN hit, Workers Cache hit, invocation count and provider billable request count are different observations. Never infer account savings from a hit ratio or a single route. Actual product configuration and provider metering must be confirmed privately before any future trial.

## 2. Exact-selector audit contract

`core.infrastructure_governance.routes.evaluate(registry=..., as_of=..., routes=...)` consumes explicit K02 canonical IDs, a logical host reference (not a secret or a URL), exact case-sensitive ASCII path and method class. Duplicate IDs or host/path/method selectors reject the entire audit, including collisions across sites. No wildcard, percent-encoded path, dot segment, repeated slash, query or fragment in selectors. GET and HEAD remain distinct. Host normalization, wildcard precedence, vendor routing, URL normalization, redirects and fallback handling are intentionally out of scope. This is an inventory of asserted exact request classes, **not a request router** or proof that the deployed route is public.

Only worker → worker-cache, worker → direct-static, and worker-cache → direct-static proposals are modeled. A route is eligible for shared-cache/static-bypass consideration only if the K02 audience and explicit request visibility are public, method is GET/HEAD, and all five flags (authorization, cookie, query, personalized, worker_required) are explicitly false. Unknown or private visibility, protected methods, personalization, credentials and middleware requirements retain Worker handling. Missing or non-boolean flags reject the record. Operators must conservatively set worker_required for authentication, access controls, redirects, transforms, rate limits, contractual headers, dynamic variants and any other middleware obligation. Never strip credentials, cookies, queries or headers to qualify a request.

For eligible routes require a structured control receipt reference, positive TTL (this conservative model caps TTL at 86400 seconds), verified public content, cache key isolation, response equivalence, purge and rollback rehearsal. These booleans are operator assertions, not authenticated evidence and not an implementation of the controls. Cache keys must isolate host, path, method and relevant representation variants; validate Vary, encoding, language, status, headers, freshness, Set-Cookie, and security policy outside this model. If any receipt detail is unknown, do not assert the gate. No actual cache key or provider config is emitted.

## 3. Matched-receipt comparison

Baseline and candidate receipts must declare different receipt references, the corresponding strategies, the same scope reference, workload SHA-256 and response SHA-256, equal positive HTTP request counts, equal-duration disjoint sequential UTC windows ending at or before as_of, and complete coverage. Digest equality is a claim about externally canonicalized replay workload and responses (including status, security-relevant headers and representation); digests cannot prove authenticity or representativeness. Same scope must isolate the route and identical meter definition, product and measurement method. Real collections need private evidence of this isolation. A matched sample is a conditional comparison, not proof of causality or future rates. No extrapolation.

Independently compare provider-metered requests, CPU ms and one top-level Worker execution outcome per HTTP request. `cache_hits` is separate one-outcome context. A provider might measure subrequests or multiple scripts separately; this contract's context is bounded by cohort count, while provider meter is not. Counts are nonnegative whole integers up to 10^12 or null, where null means unavailable. Reduction = baseline minus candidate; null yields unknown, not zero. Negative changes in any measure block candidate selection, even when another improves. Classifications: request-reduction, cpu-only (request meter unchanged; invocations may drop), invocation-only, unchanged, tradeoff, regression, unknown. The decision is candidate-only only with all safety and comparison gates and at least one reduction without regression. Otherwise retain-worker or insufficient-evidence. No recommendation authorizes changes. Receipt values remain in the returned offline report; never publish real receipts or confidential identifiers.

Account entitlements, fees, overlapping cohorts, account-wide attribution and other products are outside route comparisons; report account_savings and invoice_savings always null. WIGL-02 remains the account-cost scenario model; do not sum route reductions into a billing forecast without separate disjoint attribution and complete account-wide provider meters. K11/K12/K15/K16 unchanged. Deterministic JSON fields, canonical registry hash, report hash, explicit null and integer units form an EML-P-compatible interface; no compiler required.

## 4. Reproducible demonstration

```python
import json
from pathlib import Path
from core.infrastructure_governance.routes import evaluate

registry = json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case = json.loads(Path("examples/infrastructure-governance/synthetic-edge-routes.json").read_text())
report = evaluate(registry=registry, **case)
assert report["production"] == "HOLD"
for row in report["routes"]:
    print(row["route_id"], row["decision"], row["comparison"])
```

All values are fabricated, not observations of company infrastructure:

| Case | HTTP requests per cohort | Metered requests before → after | CPU ms before → after | Top-level executions before → after | Decision |
| --- | ---: | ---: | ---: | ---: | --- |
| direct static asset | 1000 | 1000 → 0 | 5000 → 0 | 1000 → 0 | candidate-only |
| Workers Cache article | 1000 | 1000 → 1000 | 5000 → 500 | 1000 → 100 | candidate-only; CPU only as billing dimension |
| protected account | no trial | unknown | unknown | unknown | retain-worker |

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Tests cover safe/unsafe request classes, controls, unknown meters, receipt identity/equivalence, matched windows/counts, scope, invalid paths, conflict, meter validation, tradeoff and deterministic hashing. No production or sandbox provider trial was run. A future isolated canary requires a separate scoped grant and independent rollback verification. Next WIGL-04: web performance baselines and comparable LCP/FCP/TTFB samples, retaining the same evidence boundaries.
