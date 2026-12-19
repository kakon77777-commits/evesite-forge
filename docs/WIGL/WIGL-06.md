# WIGL-06 | AI 爬蟲辨識、流量去重與重訪行為治理

Status: offline synthetic reference / Production HOLD. Continues Draft PR #4. No actual traffic collection, live IP list downloads, DNS requests, CDN configuration, robots changes, throttling, provider actions or release authorization.

## 1. Identity boundary

Official references checked 2026-12-20:
- https://developers.google.com/crawling/docs/crawlers-fetchers/verify-google-requests
- https://developers.openai.com/api/docs/bots
- https://developers.cloudflare.com/bots/concepts/bot/verified-bots/
- https://developers.cloudflare.com/bots/reference/bot-verification/ip-validation/

User-agent tokens are claims, not trusted identities. Google documents forward-confirmed reverse DNS and product-specific published ranges. OpenAI distinguishes automatic search and training crawlers from user-driven fetches. Cloudflare supports validated network lists and cryptographic bot authentication. This version implements **offline product-claim plus network membership matching only**; it does not implement DNS verification, Web Bot Auth, provider signature validation, agent/operator identity, or IP list attestation. Network-match means conditional consistency with the supplied active rules and trusted-address assertion, not cryptographic verification of an individual requester, actual intent, human identity, or use of retrieved content in training. A user-triggered agent is not an automatic crawler; keep search, training, user-triggered, monitoring and other categories distinct. Do not block requests based on these statuses.

## 2. Private input contract

Call `core.infrastructure_governance.crawlers.evaluate(registry=..., capture=..., rules=..., inventory=..., events=...)`.

Capture: single explicit trusted source_ref; complete boolean; UTC half-open [window_start, window_end), completed by as_of, maximum 31 days. Here complete means all relevant requests in the declared stream and window are represented, not a proof that the stream covers all sites/CDN layers. Capture bounds and K02 registered canonical site IDs apply throughout. A trusted collector must authenticate and normalize evidence externally, avoid forwarding raw logs, enforce byte bounds, and avoid double ingestion across layers. No packet capture or external API is provided.

Rules: unique logical product IDs, declared category, official product-specific list reference, validity interval and authoritative boolean. A rule is active only when its asserted authority and effective interval cover the entire capture. CIDR parsing uses Python's ipaddress library, strict network addresses and IPv4/IPv6 families; universal and IPv4-mapped IPv6 ranges reject. Partial, stale or non-authoritative lists are not active; never reinterpret them as complete. Real public list provenance, update history, category mapping and whether addresses are product-exclusive must be verified by the private operator. No hard-coded vendor list or automatic allowlist. Overlap between active products yields ambiguous-network when the claimed product matches more than one active product. The rule set itself may be incomplete; network-match cannot establish exclusivity outside this set.

Inventory: site_id, canonical locale (two/three-letter lowercase language, optional uppercase region; und for unknown), complete boolean, unique logical content IDs. Each list asserts the set eligible throughout the capture for that site/locale. An identical logical ID in another locale is a distinct representation cohort. The model does not infer locale from IP, user location, URL, Accept-Language or device. Full BCP 47 tags, multilingual/script negotiation, changing content inventories and multilingual semantic equivalence are deferred. No unlisted content is silently admitted, even for an incomplete inventory; collector must supply an explicit partial inventory covering the recorded events before evaluation.

Events: canonical site/locale/content ID, logical request_ref from a trusted source, UTC observed_at, nullable product claim normalized from untrusted UA, nullable source_ip and explicit source_ip_trusted flag, method class, nullable HTTP status and nullable representation_sha256 (only GET 200 complete body). Raw UA, credentials, URL parameters, cookies and user IDs are not accepted. Trust the real source address only if the collector can establish the trusted proxy boundary; never trust client-controlled forwarding headers. IPv6 scope IDs and mapped IPv6 reject; normalize mapped addresses privately. Hashes must represent the externally agreed full body/representation, with consistent content-encoding and canonicalization; digest change is not proof of semantic content change. Missing hash means unknown, not unchanged. If 200 body is incomplete, do not assert a representation hash.

Inputs contain potentially sensitive addresses and request IDs. The report intentionally omits event IDs, IPs, CIDRs, content IDs and representation hashes. Logical site/locale, product, counts and source references remain potentially sensitive operational data; keep real reports private. No input hash over raw IPs is emitted. The report hash binds aggregate output and declared rule metadata only; it is not an input commitment or authenticated proof. Preserve private evidence in K04 separately if authorized. No pseudonymous tracking or persistent fingerprint generation.

## 3. Classification and dedup

Identity states:
- network-match: known product claim, trusted address, active rule, address matches exactly one active product including the claim.
- network-mismatch: trusted address fails its active claimed-product network list, not proof of malicious spoofing.
- ambiguous-network: claimed match overlaps other active product rules.
- untrusted-address, no-active-rule, unknown-claim, unclaimed: no positive identity attribution. Unclaimed does not mean human.

Deduplicate only an identical normalized event with equal site_id and request_ref within this capture/source. Different request IDs remain distinct even with identical timing/body/UA/IP. Conflicting same-ID records reject entire report, never silently select one. IDs are assumed unique per actual request per site/source. This is not session deduplication, cross-stream identity resolution, unique visitors or provider billing reconciliation. Report maintains raw_rows = unique_requests + duplicate_rows and all unique requests partition into identity states. Matched cohorts sum exactly to network-match. No inferred unique_humans, metered_requests or training_use_confirmed: all always null. WIGL-02 remains the account-meter source.

## 4. Revisit and exposure methodology

Group matched requests by claimed product, canonical site and locale. Only HTTP GET 200 is a successful body-fetch outcome; redirects, HEAD, 304, 429, missing and error statuses are not body fetches. A GET 200 with missing/incomplete body hash is counted as a successful HTTP response, not a verified full download. Count distinct content IDs fetched, and remaining GET 200s as within-window repeat observations, not proven revisits by the same individual or AI instance. Compare adjacent successful responses per product/site/locale/content ID only: equal known hashes -> same representation; different known hashes -> changed representation; missing hash or ambiguous within-second ordering -> unknown. Equal timestamps are grouped, not ordered using arbitrary request IDs. Unknown observations are not bridged. Revisit classes sum to repeat_gets. 304 is reported separately, not inferred unchanged content. No observations prior to the window are assumed.

Locale exposure: numerator = distinct content IDs with matched GET 200; denominator = declared eligible content IDs in that site/locale. coverage_bps is floor(10000*numerator/denominator). Matched requests / eligible content ratio is returned as an exact rational pair. Require capture and inventory complete, active rule, known locale and nonzero population; else both ratios null. Zero is a valid **observed network-match coverage** when no matching response occurs, not proof of no actual bot traffic. Ambiguous/unmatched requests do not contribute. Compare only like windows, products, collection definitions and eligibility semantics; this is descriptive exposure normalization, not a preference, language demand, training-reuse or causal estimate. No fleet pooling or averages of ratios. A complete inventory is an unauthenticated assertion. The example en and zh-TW denominators intentionally differ to show why raw request counts are misleading.

Bounds: up to 64 product rules, 1,024 CIDRs total, 2,000 inventories, 200,000 content entries total, 20,000 product/site/locale cells and 100,000 event rows per call. This is a bounded in-memory reference, not a demonstrated high-volume streaming pipeline. Larger captures require separately validated disjoint windows, dedup semantics, cohort boundary handling and exact denominators. No K12 capability or K15/K16 integration added. Language-neutral JSON integers, exact ratios, nulls and canonical registry/report fingerprints support an EML-P adapter without requiring a compiler.

## 5. Reproduction (fabricated only)

```python
import json
from pathlib import Path
from core.infrastructure_governance.crawlers import evaluate

registry=json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case=json.loads(Path("examples/infrastructure-governance/synthetic-crawlers.json").read_text())
r=evaluate(registry=registry, **case)
assert r["raw_rows"]==9 and r["unique_requests"]==8
assert r["identity_counts"]["network-match"]==5
assert r["production"]=="HOLD"
```

The IP ranges are reserved documentation addresses, not actual vendor addresses. All IDs, histories and counters are fabricated.

| Matched synthetic search cohort | Eligible content | GET 200 | Distinct content | Repeats | Matched coverage |
| --- | ---: | ---: | ---: | ---: | ---: |
| en | 2 | 4 | 1 | 3 | 50% |
| zh-TW | 1 | 1 | 1 | 0 | 100% |

One duplicate import is removed; among eight unique requests five match supplied network evidence, one mismatches, one has untrusted address and one has no claim. Three repeat English observations resolve into one same hash, one changed hash and one unknown. These are not OCME observations, user counts or proof of actual AI training.

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Next: WIGL-07 machine-readable content representation and publication consistency.
