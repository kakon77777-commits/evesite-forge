# K18 — Bounded multi-site concurrency and isolation

## Build path
K07 build retains its public interfaces, receipt shape, cache key and SQLite schema. K18 changes trusted renderer implementation fingerprint, conservatively invalidating future cache keys while old historical objects remain readable. Load/validate source and derive identity; read-only transaction checks expected generation and cache existence; miss renders outside writer lock; recheck renderer identity; final writer transaction repeats generation CAS and cache lookup, validates actual artifacts and promotes only fresh valid result. Same-site concurrent distinct builds with identical expected generation: at most one commits; loser fails stale, no object promotion. Cache hit skips rendering, verifies cached inventory and bytes. Promotion/recovery remain serialized by existing DB lock. No source mutation, remote call or public deployment.

`core.forge.parallel.build_batch` is trusted local, synchronous, independent connections per thread, 1–8 workers, up to 100 distinct site jobs. Jobs use existing K07 batch contract. Effective workers limited by worker request, job count and nominal bytes (2 MiB source + 8 MiB output per worker). Fixed waves bound submitted futures; return original order, independent failures, no auto retry. Nominal byte budget is NOT measured RSS, CPU, disk quota, global cross-process cap, or timeout. Threads can overlap I/O and rendering; no CPU/GIL speedup promise. SQLite final promotion including file I/O is serialized, not guaranteed short. Source/staging and checkout assumed trusted immutable, no hostile local filesystem actor. Failure preserves prior intact head; unrelated jobs proceed for expected validation/I/O errors. Unexpected programming exceptions propagate; partial completed results may remain committed. No destructive recovery or new rollback authority.
```sh
python -m core.forge.parallel --store /private/previews --request /private/batch.json --workers 4 --budget-mib 40
python tests/test_parallel_management.py
python scripts/benchmark_parallel_previews.py
```
Benchmark runs 24 synthetic sites, 1 vs 4 threads, separate cold/warm stores, measures actual elapsed wall time and checks identical artifact digests. No speed threshold or extrapolation. CI prints measurements. 

## Task concurrency
Task ledger schema v2 adds reconciliations table; old v1 migrates transactionally on local open, existing task history, policy digest and budgets preserved. Optional immutable policy field max_parallel_sites (1–8); absent defaults to 1, no automatic privilege expansion or policy migration. Claim transaction uses current running task site IDs and global active count plus K16 daily attempt budget, skips busy sites and claims only exact matching gateway subject. This is cross-connection logical claim concurrency, not a background worker or multi-model service. Host must own separate gateway/broker/store connections per thread or process; no shared thread-affine SQLite connections. Existing run_once remains the explicit dispatcher. K12 live grants checked for each operation, no new capabilities.

Expired running lease/deadline leaves ambiguous task escalated; site quarantined against further claims while any such task lacks reconciliation. Other sites can continue within budget. Quarantine persists across restarts. Operator can acknowledge a specific ambiguous task only after independently confirming former worker stopped and investigating effects:
```sh
python -m core.tasks.ledger --db /private/tasks.sqlite3 reconcile-ambiguous <task-id> --expected-revision <revision> --operator-key-file /private/tasks.key --actor operator-test
```
This is an operator declaration, not automatic proof of worker termination. Does not mark task successful, retry it, refund attempts or authorize release. Reconciliation stored separately and idempotent. In-flight lease cannot force process cancellation; claim exclusion is logical, not physical lock over external systems. K16 no remote side effects and K08 HOLD unchanged. All tests synthetic. K19 real authorized site acceptance remains separate.
