# K19 — v2.0 engineering release candidate / acceptance boundary

## Status
This round closes the planned K00–K19 engineering sequence as a **candidate**, not a production service release. K00–K18 exact baseline 78cd834e6581a99fc12f515db1df754de0d60451 passed [CI 49407910946](https://github.com/kakon77777-commits/evesite-forge/actions/runs/49407910946), 520 unittest methods, including offline rebuild of both existing legacy reference sites. K19 exact engineering revision 64ff119e1d53dec91a67caac3a13b29ca66da1b5 passed [CI 49408702528](https://github.com/kakon77777-commits/evesite-forge/actions/runs/49408702528); 524 unittest methods across K00–K19 and all eight synthetic checkpoints passed. The original CI evidence and exact measured rerun are preserved in [CI_EVIDENCE.json](CI_EVIDENCE.json); see [ACCEPTANCE_MATRIX.json](ACCEPTANCE_MATRIX.json). Subsequent documentation-only closeout references the tested revision rather than asserting a new code test. Engineering RC accepted; operational acceptance remains NOT RUN. No version tag, merge, production deployment, live probe or real AI connection. Main still has old automatic Pages workflow; draft branch's K08 validation-only replacement is not active until independently reviewed/merged. Do not merge/dispatch without separate explicit decision.

## Reproduce
Python 3.12 baseline, stdlib only, from exact checkout. In a clean trusted environment:
```sh
python tests/test_final_acceptance.py
python -m core.acceptance.synthetic
python scripts/benchmark_parallel_previews.py
```
The synthetic runner creates its own temporary private stores and removes them at exit. No provider/network request, credentials or enterprise records. Eight actual checked checkpoints: legacy source identities, portable handoff and cache, release/HMAC review/rehearsal/rollback, cross-system claims, mocked health and resource costs, K12/K15/K16 manager task and revocation, mixed-engine parallel batch, integrated operator console. Legacy source identity check is separate from the seven synthetic functional groups. A failure raises and exits nonzero; no fabricated PASS for skipped work. CI records results. Output is evidence of synthetic behavior only. K19 task view is optional tasks_db in existing K13 configuration; old configs work and unconfigured task count is unknown. Read-only SQL connection, no migration (v1 requires trusted operator migration outside console), redacted task records and budget/quarantine counts; no approval/cancel/dispatch from browser.

## Measured K18 baseline
24 sites, one run, cold/warm:
| Workers | Cold ms | Warm ms |
|---|---:|---:|
| 1 | 123.088 | 71.958 |
| 4 | 251.829 | 144.594 |
Both 24/24 success, warm 24/24 cache hits, equivalent artifact digests. Four threads slower for tiny fixtures; no claim of general speedup. Choose one worker for tiny local batches, tune empirically for larger work. Nominal byte reservations are not hardware limits.

## Real acceptance gates (not executed)
No authorized real site scope was supplied for live testing in this increment. Separate from engineering CI:
1. Owner-approved exact site and endpoint/registry scope, data rights, private stores and source verification; read-only monitoring scope and time window.
2. Validate actual registry and external evidence, access rights, resource inventory and costs. No unknown treated as zero or verified.
3. Run a private candidate build from a separately verified source, test actual browser on intended OS, confirm Windows ACL and backup/recovery. Verify artifact receipt and intended deployment scope.
4. Independently authenticated principal and process isolation for real model host; evaluate revocation, quotas, failure recovery and audit. No operator key, unrestricted shell, filesystem or public control plane exposed to AI.
5. Separate production-release authorization, complete shared-root packaging, provider/environment verification, independently attested source/approval and actual provider executor. Currently **not implemented**. Keep HOLD, do not substitute rehearsal or claims.
6. Only after those gates are independently satisfied, execute explicitly approved test target and verify actual deployed artifact/receipt, health and rollback. Keep independent evidence for every untested/failed item. No automated payment/DNS/root credential changes.

K19 is not real site acceptance. Real company data, scope and evidence stay private. For handoff, use K17 pack/inspect/accept/verify-stage, K07/K18 local builds, K13 console (optional tasks_db), K12/K15 host-mediated grants, K16 explicit run_once, K14 evidence imports. No actual live model integration, background service, remote multi-user console, actual provider actions, native private-system connectors or full security certification. K14 exchange is CLI-only. Production blockers are features/gates, not test failures. No automated deployment activated. 
