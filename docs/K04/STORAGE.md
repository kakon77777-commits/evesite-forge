# K04 — Private asset ledger and local query API

## Scope / v0.5 candidate
Standard-library Python + SQLite, local application API and CLI. No HTTP listener, web UI, external authentication, encryption at rest, deployment or AI execution. Phase 1 release candidate requires K00–K04 CI; real private inventory/Windows ACL/operator deployment validation remains separate. No real database or private data committed.

## Run (private local filesystem)
Create an owner-only directory outside all Git working trees. On POSIX: `mkdir -m 700 /path/to/private-esf`; on Windows: create a dedicated directory outside Git and restrict its ACL to the authorized account. Substitute the actual local path below; never use public/, repo root, CI logs, or public cloud sync. The API rejects checkout/Git directories, symlink DB files and non-private POSIX file/directory permissions. Windows ACL is an operator responsibility, not programmatically verified. SQLite is not encrypted; manage OS permissions, encrypted storage if required, and private backup externally. This is not a sandbox against a privileged local user.

```sh
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 init
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 save examples/registry/synthetic-registry.json --expected-revision 0 --actor operator-test
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 stats
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 sites --site-type research
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 site old-a
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 history
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 export --revision 1
python -m core.discovery.engine import-github examples/discovery/synthetic-github-capture.json > /path/to/private-esf/discovery.json
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 import-report /path/to/private-esf/discovery.json
python -m core.storage.ledger --db /path/to/private-esf/assets.sqlite3 candidates
python tests/test_storage_ledger.py
```

Use synthetic data only for the above example. CLI reads/writes explicit paths; report output and exports can contain sensitive metadata. Store only on private filesystem. `export` returns revision/digest/actor plus snapshot; to reimport use its snapshot field. No automatic migration or production release.

## Data model
- DB application_id ESF1, user_version=1. Initialize explicit empty DB; unknown DB/version rejected (no destructive migration). Foreign keys ON; rollback-journal SQLite with bounded lock wait. All multi-row writes transactionally atomic; BEGIN IMMEDIATE prevents lost concurrent writes.
- snapshots: normalized K02 entire snapshot plus SHA-256, monotonic logical revision, as_of and declared actor. Compare-and-swap expected_revision is mandatory, 0 means empty. Same current digest/body with matching revision is idempotent. as_of cannot regress. Full replacement retains every historical site ID and alias; retire/archive rather than remove. Current lifecycle transition policy is not yet enforced.
- site_names: immutable global name->site mapping and kind; historical aliases cannot disappear/rebind/become new site IDs. Historical deployment IDs and provider/target/environment slots cannot be reassigned even if absent from current snapshot. Old endpoint/domain assignments preserved in snapshots; changing them is not proof of control.
- reports/evidence/report_evidence/occurrences: K03 report derived fields and evidence content fingerprints revalidated, candidate IDs reconstructed, submitted registry hints discarded, reports/evidence deduplicated by canonical digests. Stored claims are explicitly unattested; no cryptographic source authentication, no automatic registration, no verification of site ownership. A later report with no candidate signal is not proof a prior candidate disappeared. Latest known occurrence sorted by recorded_at then insertion order; late older reports retained without replacing newer. Cross-report URL conflicts computed across latest known candidates, not resolved automatically.
- decisions: append-only review records keyed to exact candidate occurrence, expected registry revision and expected previous decision. Dispositions defer, reject, link-existing (canonical site ID must exist), approve-registration (recommendation only). New observation needs new review; changed registry makes prior review stale. Actor/reason are declared logical references, not authenticated approval. No decision updates snapshots, credentials or deployment permissions.
- historical snapshots and report IDs are queryable; this is application-level append behavior, not tamper-proof audit storage or a signature. Direct DB access is trusted local operator access.

## Query API
`from core.storage.ledger import AssetStore`. Context-managed class exposes get_snapshot, history, stats, list_sites, get_site, get_report, list_candidates, get_candidate, candidate_history, decision_history, save_snapshot, import_report, review. Read API returns Python structures, no HTTP server or arbitrary SQL. Bounded page size 1–500; site filtering by type/lifecycle; alias lookup includes associated endpoints/domains/deployments. Candidate queries compute matches against a consistent current registry view, plus cross-report conflicts and decision staleness. Candidate listing currently scans all latest occurrences to compute conflicts; snapshot queries load entire bounded K02 snapshot. Scale benchmark and normalized/indexed query projections are deferred.

## Limitations / next
No external source authentication, authenticated actors, live website probes, site release rights, lifecycle transitions, automated promotion or HTTP API. DB migrations beyond v1, backup/restore tooling, encryption, high-scale pagination and auth/transport are later work. K05 builds the generic generator atop K01 without changing legacy references; production remains HOLD pending K08 deployment policy.
