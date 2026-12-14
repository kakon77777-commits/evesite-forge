# K13 — Private operator console v1

## Scope
Working local browser UI and read-only JSON overview for a trusted human operator. Integrates K04 asset/candidate ledger, K07 preview versions, K09 planned release/receipt/rehearsal, K10 health, K11 resources/cost, and K12 redacted audit. No mutations, live probes, provider calls, publish, registry write, task queue, model API or AI execution. The console is explicitly scoped to the operator's configured stores, with full registered-inventory and discovery visibility. This is not per-user/site authorization for AI; AI must use K12+ separate gateway, never this human operator credential or private DBs.

## Start (local only)
Install nothing beyond Python 3.11+ with SQLite. Use dedicated owner-only directories outside all Git trees. POSIX permissions checked; Windows ACL is manual. Existing ledgers must be initialized independently. Copy examples/console/config-template.json to a private location; replace paths with actual absolute private paths. registry_db required. Optional paths null; health_db and health_scope paired. No paths accepted from browser. No database, config, scope, real key or output goes into public Git.

Create a **separate** random 256-bit dashboard key, not K12's operator key, in the private directory. Example trusted local setup (change path):
```python
from pathlib import Path
import os, secrets
path = Path("/private/esf/console.key")
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "wb") as file:
    file.write(secrets.token_hex(32).encode("ascii"))
```
Restrict Windows ACL before use. Save config as owner-only file too. Run:
```sh
python -m core.console.server --config /private/esf/console.json --key-file /private/esf/console.key
```
Open the printed local URL (default http://127.0.0.1:8765/). Browser HTTP Basic login: username operator, password the exact 64 lowercase hex characters from your private console.key. Do not put key into command line, URL, chat, public Git or remote service. Stop with Ctrl-C. Browser may cache Basic auth; use a dedicated private browser session and close it after use. This is loopback HTTP, not TLS, suitable only for trusted local host and account. Never bind/proxy/tunnel/expose this console publicly; no remote authentication, logout, multi-user ACL or brute-force service protection.

## Interface
Dashboard displays exact registered counts in six dimensions, filter/search by ID/title/aliases/endpoints/type/lifecycle, and canonical site detail. Preview is selected-site only, exact historical index and current artifact verification via K07. Release ledger lists plans and latest unattested receipt claims, local rehearsal generations; no production state inferred. Candidate review states/conflicts are read-only. Health freshness is K10 exact current scope/registry, no fresh observations invented. Resource view preserves reported DNS/TLS/domain expiry and per-currency exact rational monetary amounts, fixed/estimated/one-time/unknown/stale separated. Governance audit exposes only event/time/reason/principal/executor, no admin fingerprint, grant ID, request fingerprint or ticket hash. Task area explicitly not implemented until K16. Lists limited to first/latest 50; matched count explicit. No clickable external endpoint links. All optional misconfigured/stale-registry/incompatible stores are labelled unavailable, not zero. Registry corruption fails request closed. No cross-database transactional snapshot; ledgers read independently; as_of is query time, individual ledger evidence differs. Current preview verification can fail if artifact damaged. Large-scale optimization/pagination beyond basic filter and limit deferred.

## Security
Standard library HTTPServer binds only 127.0.0.1, exact Host/port check, reject foreign Origin/Sec-Fetch-Site and request bodies, Basic auth on UI/CSS/API, GET-only, no CORS, no-store, CSP, no framing, no-referrer, escaped dynamic content, no script, no request logging. Keep only credential digest in server object. Strong random key required; not a user-password hashing system. Separate authenticated operator console read path, not K12 admin execution. SQLite URI mode=ro plus query_only, private-file guard, app/schema version checks; selected existing query APIs called through read-only adapters, no normal constructor or write method. Read access to governance audit is explicitly configured by trusted operator, no K12 admin key loaded. This is not OS/process isolation, tamper-proof logs, remote security or multi-tenant deployment. A malicious local operator or someone with filesystem access can bypass. Existing K12 separation remains required for AI. 
`GET /api/overview` returns same bounded read view, optional q/type/lifecycle/site query. No arbitrary SQL, path or remote destination. `GET /` is responsive server-rendered HTML; no npm or frontend framework needed. Invalid auth/query/host fails closed; generic errors avoid private paths.

## Validation
`python tests/test_operator_console.py` uses private temporary SQLite stores, synthetic fixtures, mocked health transport, real loopback HTTP requests to ephemeral port. Tests exercise actual read-only DB, integrated queries and security headers/auth, no real websites, real business data or production deployment. Browser visual/Windows ACL/manual UX acceptance remains open.
