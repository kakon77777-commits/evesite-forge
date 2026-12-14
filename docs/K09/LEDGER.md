# K09 — Release ledger and rollback rehearsal v1

## Scope / v1.0 RC
K09 persists planned releases, externally supplied receipt claims, and explicitly local rehearsal history. It never calls providers, publishes a website, authenticates source pins, grants release authority or maintains an authoritative production pointer. K08 HOLD remains in force in the development branch. Existing deployment/LAST_SUCCESS.md is historical, not imported as a trusted receipt. A provider's reported success, a local rehearsal event and actual verified deployment are separate facts.

K07 adds a read-only get_generation(site_id,generation) accessor: revalidates the exact historical artifact and receipt without moving the preview head. Since K07 code_identity includes pipeline.py, this code revision conservatively changes future build cache identities. Historical objects remain readable under their recorded keys if intact.

## Release identity and channel
Release record generated only by recalculating a K08 plan against the current verified preview and explicit policy. release_id = SHA-256 of plan identity and release schema. Channel hashes site_id plus exact target_id, provider, destination, scope, environment, strategy and mount_path. Each channel has monotonic registration version; same plan registers idempotently. Different destination or scope creates a different channel. Version is an internal planned release ordinal, not public SemVer or proof of deployment. Registry state and preview generation remain separate. Stored plan includes exact manifest, projection, build, artifact, receipt and policy hashes. Queries check plan identity and channel. No imported arbitrary plan or implicit approval. K08 HMAC review remains separate; registering a plan does not approve it.

## Receipt claims
The offline import accepts strict evesite-forge/provider-receipt-claim/v1 JSON fields: release_id, plan_id, site_id, target_id, provider, provider_deployment_id, artifact_sha256, outcome, observed_at, endpoint (nullable). Provider must be GitHub Pages or Cloudflare Pages and match the release; outcomes pending/succeeded/failed/cancelled/unknown. observed_at is submitted UTC claim; endpoint uses K02 syntax, not fetched. Provider deployment ID is bounded ASCII. Canonical receipt fingerprint is idempotent. An attempt is keyed by provider + exact destination + provider deployment ID, bound to one release; contradictory observations at the same timestamp are rejected, later observations retained. No authentication of provider, ownership, time, actual content, approval, URL or deployment is implied. Even succeeded yields trust=unattested-provider-claim and verified_deployed=null. No external receipt can move any head. Actual provider adapter and independently authenticated receipt verification remain open.

## Rehearsal and rollback
Rehearse-release explicitly advances a **local simulation pointer** only, after verifying current preview and exact policy fingerprint; expected_generation compare-and-swap refers to rehearsal head, not preview generation. Rehearsal event and head commit atomically. Rollback-plan checks current rehearsal head, same channel, earlier rehearsal of target release, unchanged exact policy and both integrity-checked historical preview artifacts. It binds from/to release and build IDs, expected rehearsal generation, target, policy hash, artifact and receipt hashes. Plan is deterministic and HOLD. rollback-rehearse recomputes under the ledger writer transaction and compares expected_plan_id before appending a new event; no old history rewrite. Corrupt/missing artifacts or stale heads fail closed. Rehearsal does not change K07 preview head, upload bytes, update website registry or authorize production. Rollback never uses a mutable branch/tag, rebuilds the old artifact or bypasses policy. Policy changes require new review/registration rather than an old rollback plan. Real production rollback needs verified current provider release, independent current authorization, complete shared-root artifact if applicable, and verified post-operation receipt.

## Local commands
Use a dedicated owner-only directory outside all Git worktrees; Windows ACL is operator-managed. No key or live data in Git or CI. Generate an explicit K08 manifest/policy/request as in K08 and use actual K07 build output. Use synthetic targets only for rehearsal.
```sh
python -m core.release.ledger --db /private/releases.sqlite3 init
python -m core.release.ledger --db /private/releases.sqlite3 register --store /private/previews --manifest /private/manifest.json --policy /private/policy.json --request /private/request.json --actor operator-test
python -m core.release.ledger --db /private/releases.sqlite3 releases
python -m core.release.ledger --db /private/releases.sqlite3 release <release-id>
python -m core.release.ledger --db /private/releases.sqlite3 rehearse <release-id> --store /private/previews --policy /private/policy.json --expected-generation 0 --actor operator-test
```
Create a changed source preview, register the new release and rehearse with expected-generation 1. Then:
```sh
python -m core.release.ledger --db /private/releases.sqlite3 rollback-plan <channel-id> <first-release-id> --store /private/previews --policy /private/policy.json --expected-generation 2
python -m core.release.ledger --db /private/releases.sqlite3 rollback-rehearse <channel-id> <first-release-id> --store /private/previews --policy /private/policy.json --expected-generation 2 --expected-plan-id <inspected-plan-id> --actor operator-test
python -m core.release.ledger --db /private/releases.sqlite3 history <channel-id>
python -m core.release.ledger --db /private/releases.sqlite3 status <channel-id>
python -m core.release.ledger --db /private/releases.sqlite3 import-receipt /private/receipt-claim.json
python -m core.release.ledger --db /private/releases.sqlite3 receipts <release-id>
python tests/test_release_ledger.py
```
The rehearsal history ends at generation 3 and old release, while K07 preview head remains generation 2. status always reports verified_production_release=null and verified_live=null. CLI output may include private metadata; retain outside Git.

## Limitations
Local trusted actor references, not authenticated users; no signed append-only audit, tamper-proof store, encrypted DB, cross-database atomic transaction or remote deployment. Release registration/rehearsal checks a consistent K07 read snapshot at the time of validation; a concurrently updated preview may change afterward, and no cross-store lock is claimed. Preview artifacts assumed controlled/immutable between reads, reverified before use. No automatic deletion or retention quotas. Application ledger CAS is per rehearsal channel. K08 authorization/source verification/shared-root/provider integration blockers remain. K10 adds bounded website health observations; health must never be inferred from rehearsal or receipt claims.
