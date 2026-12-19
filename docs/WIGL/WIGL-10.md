# WIGL-10 — Manager integration and synthetic acceptance

Status: **implemented local reference integration; Production HOLD; operational acceptance not run**.

WIGL remains inside EveSite Forge. K12, K15 and K16 are extended additively with
one exact read-only operation, not a new manager, generic tool dispatcher, live
MCP server, permission root or production authority. Existing K08 release
boundaries and all existing capabilities are unchanged.

## Fixed suite and minimized report

`core.infrastructure_governance.manager.report_input(store, site_id, revision,
target_id=...)` is host-only. The pinned K04 snapshot must normalize to the
repository-distributed synthetic K02 registry exactly, including provenance.
The subject must be a canonical site ID. This is **only a fixed public synthetic
fleet replay**; choosing an anchor site does not authorize access to other real
sites. The trusted checkout controls fixture files; this does not authenticate
their truth, or defend against an operator replacing source code/fixtures.
No model-supplied path, fixture, metric, callable, credential, clock or provider.
The existing WIGL-00 observation is separate from K02; a derived synthetic
row anchors its example to research-a for WIGL-01. WIGL-02–09 use their
checked-in synthetic examples. All ten stages are evaluated, not declared
operational successes. Reports contain only stage IDs, evaluation states,
output hashes, registry digest, anchor ID, WIGL-09 state and false authority
flags; no raw measurements, content, URLs, source IPs, payloads or credentials.
Stage hashes use the existing compact sorted ASCII-escaped JSON SHA-256
profile. They are content fingerprints, not signatures or evidence of measured
world conditions.

## K12 exact capability

New operation: `wigl.synthetic.read` (L0). Exact request binds site ID,
logical configured target (default `wigl-local`), K04 revision, normalized registry
digest, report contract version and report digest. Host must create a separate
explicit operator-approved grant for this operation using the existing K12
broker; existing registry/preview grants do not match. Gateway issues a normal
short-lived one-use ticket; executor re-derives the report and exact binding
before consumption and returns only after successful consume. Drift, scope,
expiry, revoked/disabled principal and quota failures follow K12 denial rules.
Host preflight evaluates the bounded fixed suite before permit consumption (as
in existing K12 adapters); no report disclosed by protocol before permit. Local
trusted-process assumptions, ticket/attempt nonrefund, audit semantics and
lack of cross-DB atomicity remain. No real grant created by this change.

## K15 closed tool and K16 durable task

Host registers `gateway.bind_wigl(handle, store, site_id, revision, grant_id=...)`
on the existing ManagerGateway before session sealing. Model receives the
same v1 JSON envelope, one added tool `wigl.synthetic.read`, arguments exactly
`{"handle":"synthetic-a"}`. A handle is not a grant. `proposal.create` supports
`read-wigl` intent; no implicit task, no approvals, no automatic execution.
K16 maps only this intent to the matching new operation and existing routine
review events. Submit is idempotent via existing exact proposal/subject hash;
operator review, budget, task reservation, live K12 checks and response digest
persistence work through unchanged TaskLedger. An unrelated intent escalates.
Revoked grants deny/escalate. Recovery after ambiguous outcome remains governed
by K16; exactly-once external effects are not claimed.

The EML-P integration surface remains JSON request/response, deterministic
hashes and versioned primitive data; no actual EML-P compiler/runtime needed or
tested. No remote service or live telemetry collector, autonomous change,
payment, DNS, provider/production change, or private publication.

## Reproduce and handoff

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
python tests/test_governance.py
python tests/test_manager_gateway.py
python tests/test_task_scheduler.py
```

The integration regression uses temporary local SQLite stores, an explicitly
synthetic test grant and synthetic task operator key, never production secrets.
It covers all ten stage digests, exact scope, mismatch, fixture drift, expiry,
revocation, quota, request replay, closed arguments, minimized output, task
intake idempotency, review before claim, successful result digest, resume and
denial. The existing Validate workflow executes WIGL regression alongside
K00–K19. The suite's valid state `rollback-rehearsed` does not indicate a live
rollback. Keep PR #4 draft, main unchanged and Production HOLD until independent
local operator review, private-data handling, real authentication/process
isolation, operational acceptance and explicit release approval.
