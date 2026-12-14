# K07 — Incremental private preview pipeline

## Purpose and boundaries
Additive local multi-site orchestration for the K05 static and K06 composition engines. Old theory generator, public index, legacy build_all and Pages deployment workflow are unchanged. This is NOT a production deployer. No source retrieval, pin attestation, permission verification, HTTP listener or public output. Use immutable controlled local staging and an owner-only dedicated directory outside all Git worktrees. Windows ACL remains manual.

## Run
Create a fresh private directory outside the checkout, e.g. on POSIX mkdir -m 700 /path/to/private-esf-previews. Then:
```sh
python -m core.forge.pipeline --store /path/to/private-esf-previews init
python -m core.forge.pipeline --store /path/to/private-esf-previews build examples/forge/product/manifest.json --source-base examples/forge/product --engine static --expected-generation 0
python -m core.forge.pipeline --store /path/to/private-esf-previews current sample-product
python -m core.forge.pipeline --store /path/to/private-esf-previews history sample-product
python -m core.forge.pipeline --store /path/to/private-esf-previews recover
python tests/test_preview_pipeline.py
```
Second identical build needs expected-generation 1. Open the returned relative artifact_directory/index.html within the private store, locally. Do not edit stored objects. CLI batch accepts a local trusted JSON request (schema_version evesite-forge/preview-batch/v1, jobs array), jobs have site_id, manifest path, source_base path (relative to batch file or explicit local absolute paths), engine, expected_generation. Max 100 jobs, distinct site IDs; each job independently commits or fails, CLI exits nonzero on any failure while returning all results. The request is an operator plan, not untrusted source content. Paths and metadata can be sensitive; never put real data or output in public Git/CI.

## Build identity and true cache reuse
K05/K06 load_inputs split from render_inputs without changing their original prepare/build interfaces or receipt shapes. Only exact allowlisted source bytes are loaded, validated and hashed. Build ID = canonical SHA-256 of site ID, engine, normalized manifest fingerprint, projection inventory fingerprint, and renderer fingerprint (installed trusted generator/composition/pipeline/manifest-validator/schema bytes and Python implementation/version). Code assumed immutable during process; this is not a signed source attestation. An unchanged key validates stored receipt and exact artifact inventory/bytes before returning cache=hit without render_inputs; source validation and hashing still run. Unlisted source changes do not invalidate. Code changes conservatively invalidate both engines. A new build ID may produce identical artifact bytes; no cross-site dedup claim.

## Promotion and recovery
A private SQLite index records build objects, per-site current pointer and generation history; expected_generation is mandatory CAS (0 empty). A shared BEGIN IMMEDIATE writer lock serializes render/promotion across compliant processes in a single store, with bounded busy timeout; no parallel speedup claim yet. Source loading occurs before the lock. Build objects live at objects/<build_id>. Rendered files staged under objects and renamed into a fresh content-addressed directory, then recorded with receipt and head in a single database transaction. Objects are immutable by application convention, not filesystem security against the operator. Exact inventory checks reject extra/missing/modified files, symlinks/reparse points and unexpected directories. Cache corruption fails closed; no silent replacement. A failed site does not advance its head; previous artifact remains if intact. Batch is deliberately not all-or-nothing. Restoring earlier identical inputs reuses earlier build and creates a new generation, not a production rollback.

If interrupted after directory rename but before DB commit, orphan object may remain: next same build rerenders and adopts only an exact byte match. recover holds the same writer lock, removes abandoned trusted .esf-k05-* directories, reports orphan/missing/unknown entries; never deletes indexed or orphan objects. A corrupt orphan requires manual operator intervention. No automatic GC, quotas for cumulative storage, crash-power-loss fsync protocol, repair of corrupted index, backup tooling, cross-host locks or malicious concurrent filesystem actor protection. Do not place unrelated directories in dedicated store. Current verifies artifact on access; history is pointer history only, not publication receipt. Missing or corrupted current fails, not healthy. K08 defines release authorization and provider boundary; K09 handles real versions and rollback.

## Validation
Synthetic tests use temporary owner-only stores and K05/K06 fixtures. Cover cache skip via mocked renderer, changed/unchanged sites, failure isolation, CAS across connections, old-build reuse, tampering, source/store separation, orphan recovery, and CLI partial exit. No network or public deployment.
