# WIGL-00 — Website Infrastructure Governance Layer

Status: **proposal / synthetic offline baseline only**. Date: 2026-12-20.
Parent: EveSite Forge 2.0, draft PR #3 (`feat/esf-k00-lifecycle-foundation`), K00–K19. WIGL is an internal subsystem, **not** a separate website manager, repository, permission root, deployed service, or public site.

## Scope and separation
- Reuse K02 registry / K04 private storage / K10 health / K11 resource-cost ledger / K12 capability broker / K14 enterprise exchange / K15 manager gateway / K16 tasks / K19 acceptance. Extend adapters, not bypass them.
- Scope website identity, traffic, render performance, cache behavior, indexing, crawler evidence, machine-readable publication, API/MCP surface and cross-site remediation evidence.
- The public repository only contains code, abstract schemas, redacted synthetic fixtures and tests. Raw Cloudflare/Google telemetry, hostnames requiring confidentiality, tokens, IP addresses, private inventory and production billing records remain in operator-controlled private storage.
- Externally retrieved pages, web logs and crawler strings are **untrusted evidence**, never commands. A reported user-agent is not verified crawler identity; a cache status does not establish invoice savings; 1:1 visits-to-pageviews does not establish automation; low indexing does not establish search penalties.
- Existing public Pages workflow is main-triggered. No WIGL change is permitted on main or production prior to a separate explicit authorization and release-policy review. **K08 HOLD persists**.

## Contracts and authority
- WIGL observations are immutable, sourced, time-bounded, per-site/per-metric, with unknown distinguished from zero. Keep request counts, unique visitors, Worker invocations, billable units, impressions and clicks distinct.
- Reports should include denominator, time window, locale comparison exposure, crawl completeness and confidence; explanations are hypotheses until discriminating evidence exists.
- L0: scoped read-only collection of explicitly approved telemetry; L1: proposal/diff; L2: isolated synthetic/sandbox tests only if separately approved; L3: per-target change/rollback under exact grant; L4: DNS, live edge policy or first public release require explicit human approval; L5: billing, credentials, root grants and destructive operations reserved.
- WIGL-00 contains no privileged operation, no credentials, network access, scheduled execution, live API or Cloudflare/Google control. Existing K12 broker and K15 gateway are unchanged.

## Delivery series
| Stage | Title | Minimum acceptance |
| --- | --- | --- |
| WIGL-00 | Charter, contract, synthetic evidence validator | deterministic offline fixtures; rejection cases |
| WIGL-01 | Site inventory and baseline | reconcile K02 IDs, provenance, timestamp, stale/unknown |
| WIGL-02 | Cost and quota governance | billing units separated; bounds and forecast assumptions |
| WIGL-03 | Edge cache and Worker route audit | reproduce bypass vs in-Worker-cache billing claims with receipts |
| WIGL-04 | Web performance | LCP/FCP/TTFB by origin, route, device and sample count |
| WIGL-05 | Search indexing and migration | sitemap, redirect chains, canonical and GSC exclusions |
| WIGL-06 | Crawler analysis | verified identity, dedup, rescan cohorts and locale normalization |
| WIGL-07 | Machine-readable content | HTML/MD/JSON consistency, provenance and freshness |
| WIGL-08 | API/MCP economics | authorization, metering, abuse controls and rollback; no payment activation |
| WIGL-09 | Cross-site rule learning | proposal → synthetic test → canary → review → scoped approval → rollback |
| WIGL-10 | Manager integration | explicit K15 closed-tool extension, K12 grants, K16 receipt/idempotency |

## EML-P research track (no runtime dependency)
Optional compilation/build-time pilot only. Benchmark TypeScript/Python baseline against EML-P transforms with exactly matched inputs and output hashes. No unverified EML-P compiler or Cloudflare/WASM support claim. Keep language neutral governance contracts so no website runtime depends on an experimental compiler.

## Initial operator pilot
Use OCME only after scope and real telemetry are explicitly provided privately: first inventory, 7/30 day comparable measurements and route-level cache cost breakdown, then synthetic recommendations. Do not publish derived private site fleet details. Start read-only. Report baseline, counterexamples and rejected hypotheses alongside successes.

## WIGL-00 verify
```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
python -m core.infrastructure_governance.contract examples/infrastructure-governance/synthetic-observation.json
```
Both commands operate only on a synthetic fixture. No external work is done. Production stays HOLD.

## WIGL-01

See [WIGL-01 baseline and state matrix](WIGL-01.md) for the offline K02 integration and verification contract.

## WIGL-02

See [WIGL-02 account metering, quota and cost governance](WIGL-02.md) for the offline provider-meter and tariff contract, conditional forecast, budget states and K11 boundary.

## WIGL-03

See [WIGL-03 edge cache and route audit](WIGL-03.md) for exact-selector safety, matched synthetic meter receipts, request/CPU distinction and candidate-only routing decisions.

## WIGL-04

See [WIGL-04 performance cohorts and regression governance](WIGL-04.md) for exact frequency-based P75, sample and coverage gates, field/lab separation and conservative regression tripwires.

## WIGL-05

See [WIGL-05 search indexing and migration](WIGL-05.md) for exact URL inventory, independent sitemap/fetch/inspection receipts, canonical and redirect graph checks and candidate-only migration decisions.

## WIGL-06

See [WIGL-06 crawler evidence, deduplication and revisit cohorts](WIGL-06.md) for offline network matching, aggregate privacy boundaries, and exposure-normalized locale analysis.

## WIGL-07

See [WIGL-07 multi-format content publication evidence](WIGL-07.md) for the restricted literal HTML/Markdown/JSON projection profile, provenance, freshness, privacy and byte-conformance checks.

## WIGL-08

See [WIGL-08 API/MCP admission and metering](WIGL-08.md) for shadow authorization evidence, disjoint request dedup, resource reservations, independent usage and synthetic cost scenarios; no payment or execution.

## WIGL-09

See [WIGL-09 cross-site rule learning and rollback governance](WIGL-09.md) for exact candidate bindings, paired synthetic evidence, ordered receipt replay, scoped offline review/approval and rollback evidence; no live execution.

## WIGL-10

See [WIGL-10 manager integration and synthetic acceptance](WIGL-10.md). The fixed synthetic suite replays WIGL-00–09 through the existing K12 exact read-only grant, K15 closed JSON tool and K16 reviewed task receipt; no additional manager or live authority. All eleven reference development stages are implemented; production and operational acceptance remain HOLD / not-run.
