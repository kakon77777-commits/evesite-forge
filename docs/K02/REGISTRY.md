# K02 — Website Registry v1

## Scope
Offline snapshot validation, normalization, alias resolution, cross-record integrity and counts. No discovery, persistent DB, live verification, external write, authorization or deployment. Public examples use synthetic example.com/.net/.org; no real private inventory.

## Model
Snapshot: schema_version, as_of (explicit UTC recording time, not observation proof), provenance (kind + logical reference), sites, endpoints, domains, deployments. Strict keys, bounded arrays and K01 validation. Each site carries a K01 manifest and stable aliases. All links use canonical site ID, not aliases. Normalization returns a new sorted snapshot, rejects the whole input on any failure, never silently merges records. Site ID and alias share a global namespace. K04 must enforce historical non-reuse and transactions; this snapshot alone cannot prove identity stability across time.

| Entity | Identity / cardinality |
|---|---|
| website | site_id; each site may have many endpoints |
| endpoint | normalized HTTP(S) URL; one logical owner, at most one canonical endpoint per site; alias, preview, service also supported |
| hostname | canonical DNS name inferred from registered endpoint URLs; not registrable-domain or ownership evidence |
| domain | explicitly registered DNS name, may be shared or unassigned; not inferred from URLs, no public suffix assumptions |
| repository | normalized Git owner/name (case-insensitive GitHub-style identity); K01 has one source per manifest; no cross-host Git support yet |
| deployment | stable ID and unique provider/target_id/environment logical slot; one slot can serve many sites, one site may join many slots |

Endpoints may link to a deployment only if their site is included in its site_ids. Domain associations are declarations, not proof of ownership or DNS resolution. A deployment slot is not a physical replica, job, or release; K09 adds observed receipts. K01 desired deployment and K02 registered deployment records are distinct; they do not automatically create one another.

Normalization lowercases scheme/host, strips a DNS trailing dot, removes default ports, adds root slash when missing, preserves path case and non-root trailing slash. For K02 reject credentials, non-HTTP(S), queries, fragments, percent escapes, dot segments, duplicate slashes, IP literals, localhost and non-ASCII host/path. ASCII/punycode syntax only, no IDNA or public suffix validation. No network calls. K03 will require safe discovery and endpoint evidence before any probes; valid URL syntax does not prove safe destination.

## Counting
All metrics are deduplicated within the submitted snapshot, not the company as a whole. Six principal dimensions plus distinct Git revision pairs, bundle digests, aliases and relation edges. Grouped counts cover site type/purpose/technology/declared audience/declared lifecycle, endpoint audience and deployment environment. Operating and production are declared categories, not live or authorized. Unknown completeness and verified live/production counts remain explicit null/unknown. A registered domain can have no endpoint; a hostname need not have a corresponding domain record. Zero means none in this snapshot, never confirmed company-wide absence.

## Run
```sh
python -m core.registry.model validate examples/registry/synthetic-registry.json
python -m core.registry.model stats examples/registry/synthetic-registry.json
python -m core.registry.model resolve examples/registry/synthetic-registry.json old-a
python -m core.registry.model normalize examples/registry/synthetic-registry.json
python -m core.registry.model migrate-legacy --as-of 2026-12-15T00:00:00Z
python tests/test_registry_model.py
```
Migration uses K01 exact baseline and yields two reference sites, one source repository, zero registered endpoints/domains/deployments and unknown verified counts. It deliberately does not infer a live URL or deployment from historical information. The synthetic snapshot expects 3 websites, 4 endpoints, 3 hostnames, 3 explicit domains, 2 source repositories, 2 deployment slots. One shared slot links two sites.

## Boundaries
JSON snapshot and CLI are public-safe implementation; real data must be stored outside public repository and excluded from all public build artifacts. CLI output can contain private data if given private input; do not redirect to public Git or CI logs. No permission token or release execution. K03 discovery must preserve provenance/observed time separately; K04 persistence must enforce uniqueness and atomic updates; K08–K09 must bind authorization and deployment receipts. 
