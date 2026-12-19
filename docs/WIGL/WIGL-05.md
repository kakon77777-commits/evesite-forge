# WIGL-05 | 搜尋索引、網站遷移與 SEO 治理

Status: synthetic/offline evidence contract, Production HOLD. Continues Draft PR #4. No network calls, crawler runs, Search Console login or API, indexing requests, sitemap submission, DNS changes, redirects or deployment.

## 1. Three independent claims

References checked 2026-12-20:
- https://developers.google.com/search/docs/crawling-indexing/site-move-with-url-changes
- https://developers.google.com/search/help/crawling-index-faq
- https://developers.google.com/search/docs/fundamentals/how-search-works

A sitemap assists discovery but does not guarantee indexing or ranking. A declared canonical is a signal, not proof of the search engine's selected canonical. A technically sound move requires URL mapping, permanent redirects, crawlable target content and consistent destination annotations, with minimal redirect hops. Search engine processing is asynchronous. Accordingly the audit separates (1) technical candidate state, (2) reported search index state and exclusion reason, and (3) matched migration evidence. No search visibility, ranking, penalty, causal attribution or successful migration inference from indexing gaps, sitemap membership or redirect status.

## 2. Exact URL inventory contract

`core.infrastructure_governance.search.evaluate(registry=..., as_of=..., policy=..., pages=..., migrations=...)` accepts K02 canonical site IDs and explicitly registered domain/site links. Domain links are declarations, not verified ownership; shared-domain page ownership needs a private operator assertion, and a URL cannot occur twice. Canonical or redirect targets outside the provided snapshot may be represented but are not fetched. All URLs are exact case-sensitive paths under lowercase ASCII DNS-form hosts, explicit http/https, explicit slash, and no ports, userinfo, queries, fragments, encoded paths, repeated slashes or dot segments. This conservative subset supports simple HTTP-to-HTTPS and cross-domain moves. It deliberately excludes internationalized/percent-encoded paths, query-dependent resources, relative URLs, generic redirects, IPv6, non-default ports, trailing-dot hosts, URL normalization, and parsing vendor rules. The private collector must supply eligible absolute URL evidence and handle unsupported cases separately; never strip or normalize a sensitive query to force qualification.

Each page declares intent (index, redirect, exclude, unknown), and three independently timestamped receipts, each null (missing) or structured:
- Fetch: source/profile reference (canonicalization, crawler identity class, request context, capture method/version), HTTP status (nullable), resolved redirect location (nullable), robots (allowed/blocked/unknown), noindex (true/false/null, combining applicable HTML/header rules), canonical_state (present/absent/unknown/conflict) and canonical URL only when present. Use conflict for incompatible observed declarations. No relative location resolution or HTML/robots parser is provided. A private evidence collector must resolve and validate these fields. Complete means the asserted capture is complete, not all facts are known.
- Sitemap: explicit listed true/false/null, independently sourced. A false assertion requires complete enumeration of the relevant sitemap scope; absent evidence remains null. This is membership evidence, not XML validation or Search Console submission proof.
- Inspection: provider-reported indexed/not-indexed/unknown, selected canonical if available, abstract reason_ref and normalized reason_class (none, unknown, duplicate, crawled-not-indexed, discovered-not-indexed, robots-blocked, noindex, redirect, not-found, server-error, other). Preserve original provider report and the mapping privately; the class is an operator assertion, not an inferred diagnosis. Search Console live test and indexed-version data differ; only indexed-version inspection evidence may assert index state.

Each receipt has unique logical receipt_ref, source_ref, observed_at UTC and explicit complete flag. Reject future timestamps, duplicated receipts, invalid field/type combinations and out-of-scope page records. Incomplete becomes unknown; stale captures are withheld using explicit max_age_seconds. Raw receipts are retained in the report for private verification. Real URLs and evidence must stay in private storage. No untrusted ingestion endpoint; trusted caller must bound input bytes and verify provenance. Digests bind report content but do not authenticate provider evidence.

## 3. Page diagnostics

Technical candidate is a deliberately stricter local rule than search engine eligibility: public K02 audience, index intent, fresh HTTP 200, robots allowed, explicit noindex false and self-referencing canonical. Known contradictions are blocked; missing prerequisites unknown; non-index intent or private site not-target. An absent self canonical is not proof a search engine will exclude the page. Sitemap contradictions include listed redirect, non-200, noindex, blocked robots or noncanonical URL. Canonical graph checks detect cycles, redirect targets, blocked targets, unresolved evidence and bounded traversal. This is a graph diagnostic, not an actual crawler. Index state and reason are reported separately and never inferred from HTTP or sitemap. Current declared versus reported canonical discrepancy is a review signal; historical index evidence can lag current HTTP observations and cannot prove an implementation defect. No fleet index coverage because completeness of the fleet and inspection sample is not established.

## 4. Migration gate

A one-to-one mapping of distinct inventory old/new URLs, with no overlapping endpoint roles or duplicate IDs, is required. Merge-many-to-one and split mappings are deferred. Each mapping has explicit scope_verified, content_equivalent and rollback_verified flags plus an evidence reference. These are unauthenticated operator assertions, not automated proof of equivalence, access or rollback. Never use irrelevant or broad redirects to fabricate equivalence.

Walk the explicit fetch graph only. Supported redirects: 301, 302, 303, 307 and 308, with 301/308 accepted for permanent migration. Reject temporary redirects as migration candidates, cycles, hop-limit violations, wrong terminal destination, protected hops and non-200 target. Withhold decision for stale/missing/unknown observations and unobserved destinations. The hop number counts traversed/attempted graph edges, not live HTTP round trips. The old intent must be redirect and target intent index; target must meet technical candidate gate, fresh explicit sitemap membership and all controls. All fetch receipts on the path must share source/profile and all path fetch timestamps plus destination sitemap timestamp must fit max_skew_seconds. A reported indexed canonical disagreement blocks candidate. Old sitemap listing is a diagnostic, not a blanket blocker (migration inventories may retain old URLs temporarily). The fixture policy uses three hops, two-day freshness and one-hour skew: illustrative conservative engineering thresholds, not vendor limits.

A candidate-only decision is evidence of a technically consistent synthetic mapping, **not** a confirmed search engine migration, go-live permission or verified real-world ownership. search_migration_confirmed always null. No output is an executable redirect, robots or sitemap file. K10/K12/K15/K16 untouched; language-neutral JSON and deterministic registry/report hashes preserve an EML-P adapter boundary without dependency.

## 5. Synthetic reproduction

```python
import json
from pathlib import Path
from core.infrastructure_governance.search import evaluate

registry=json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case=json.loads(Path("examples/infrastructure-governance/synthetic-search.json").read_text())
r=evaluate(registry=registry, **case)
assert r["production"]=="HOLD"
assert r["migrations"][0]["decision"]=="candidate-only"
for p in r["pages"]:
    print(p["url"],p["technical_index_candidate"],p["index_state"],p["findings"])
```

All domains and records are fabricated illustration using reserved example domains; no real pages queried.

| Case | Evidence | Result |
| --- | --- | --- |
| old → new on another registered site | 301 → 200, self canonical, target sitemap, controls | candidate-only |
| destination index report | discovered-not-indexed | technical candidate, reported not-indexed; no confirmed migration |
| listed opt-out page | 200 and noindex | listed-noindex, technical blocked, index unknown |

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Next WIGL-06: crawler identity, deduplication, revisit cohorts and locale normalization, without treating user-agent declarations as verified identity.
