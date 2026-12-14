# K14 — Enterprise exchange contracts v1

## Scope and authority
Generic offline interchange for independently managed organizational systems. Public implementation and synthetic fixtures only. Real policies, packets, upstream adapters, credentials and mappings stay in a private operator directory. No network connection, private upstream source import, remote write, direct invocation of upstream code or provider execution. K08 production HOLD remains. Website identity and operations remain in the ESF registry; upstream asset catalogs supply source hints, research/software/design/capability systems supply artifact references, compliance/security systems supply review claims. An external reference is not an ESF primary record. No duplicated upstream master database, no automatic registration or promotion.

Seven explicit roles: asset-catalog, research-publication, software-release, design-library, capability-library, compliance-review, security-review. One configured issuer has one role, exact repository allowlist for catalog or exact registered site IDs for other roles. Scope config is a trusted local operator declaration, not authentication of a real upstream issuer. Unknown role/issuer, extra field, duplicate/conflicting subject, out-of-scope site/repository and registry/policy hash mismatch reject. A packet binds normalized registry and policy SHA-256, declared source snapshot digest, issuer, observed_at and strict records. Source SHA is a reference claim, not a signature. Imported packets cannot grant authority. No raw documents, code, secret fields, provider credentials, or arbitrary executable payloads allowed by the schema; the operator still must ensure logical references are not sensitive. All real exchange output stays private.

## Concrete public catalog adapter
The public project catalog v0.1 uses top-level schema and repositories with full_name and canonical_website. The adapter reads those fields only and fingerprints canonical catalog JSON; it does not retain descriptions, maintainers, licenses or other raw data. Scoped duplicate repo records reject. Unlisted repos and missing/unsupported URLs are counted, not echoed. It never assumes a catalog URL is owned, live or authoritative. Generic catalog packets may include multiple URL claims per repository. Query deduplicates fresh repo/URL pairs and surfaces competing repo claims and registry match hints; no implicit merge. The exact schema version was checked against the public catalog; examples and tests are synthetic.

## Artifact and review exchanges
Artifact-reference: kind, site_id, reference_id, artifact_sha256, disposition(candidate/reviewed/held/unknown). A claim of reviewed is not release permission. Release-review: kind, site_id, reference_id, plan_id, artifact_sha256, disposition(clear/hold/deny/unknown). Exact plan and artifact binding; review query checks the plan digest and registered manifest digest; no actual provider or organizational authenticity verification. Both compliance and security roles required for reporting completeness; all configured review issuers scoped to site must be considered. Latest fresh matching observation per issuer used; same-time contradictory dispositions -> conflict, no silent override. Future/stale/mismatched scope packets excluded. Missing roles, missing claims, hold/deny/unknown/conflicts reported. Even every clear remains HOLD, upstream-claims-not-authenticated and production-execution-disabled. This is not K12 capability issuance. No permission derived from a source claim.

Outbound handoff: minimal recipient-specific site identity/type/audience/lifecycle and registry/policy hashes, plus exact plan/target/provider/environment/artifact for review roles. No repository name, URL, source bytes, target destination, titles, credentials or full manifest exported. Explicit operator-supplied recipient scope; no automatic external transfer. Plan file is a local K08 description (or plan field from a K09 release record), not attestation.

## Private ledger and CLI
Use dedicated owner-only directory outside all Git worktrees; Windows ACL is operator-managed. SQLite stores only validated canonical packets, append-only application history, idempotent by packet digest. Preserve older observations; do not assume complete upstream exports or disappearance. Current queries bind exact registry/policy hashes and time window; bounded fresh packet query fails closed rather than silently truncating. No cross-store transaction, signed audit, provider API, native private-system adapter or authenticated transport. Private systems must implement/export their normalized exchange packet in a trusted environment after appropriate review.

Example with synthetic data:
```sh
python -m core.integrations.ledger --db /private/exchange.sqlite3 init
python -m core.integrations.ledger --db /private/exchange.sqlite3 adapt-catalog --registry examples/registry/synthetic-registry.json --policy examples/integrations/synthetic-policy.json --issuer catalog --catalog examples/integrations/synthetic-catalog.json --observed-at 2026-12-15T01:00:00Z
```
Extract the returned packet field into a private JSON file; adaptation does not persist. Then:
```sh
python -m core.integrations.ledger --db /private/exchange.sqlite3 save --registry examples/registry/synthetic-registry.json --policy examples/integrations/synthetic-policy.json --packet /private/packet.json --actor operator-test
python -m core.integrations.ledger --db /private/exchange.sqlite3 candidates --registry examples/registry/synthetic-registry.json --policy examples/integrations/synthetic-policy.json --as-of 2026-12-15T01:00:00Z
python -m core.integrations.ledger --db /private/exchange.sqlite3 handoff --registry examples/registry/synthetic-registry.json --policy examples/integrations/synthetic-policy.json --issuer research --site research-a
python -m core.integrations.ledger --db /private/exchange.sqlite3 history
python tests/test_exchange.py
```
review-status takes --registry, --policy, --plan and optional --as-of/--max-age-seconds; review handoff requires --plan. All examples synthetic; no actual company data or network access. K13 UI not extended with these records yet; K15 can expose narrowly scoped exchange queries through a separate authorized interface. 
