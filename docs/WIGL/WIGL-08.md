# WIGL-08 | API、MCP 服務接口與機器存取經濟治理

Status: offline synthetic reference / Production HOLD / payment disabled. Continues Draft PR #4. No listener, MCP server, OAuth server, credentials, tool execution, provider access, payment, invoice, billing mutation, deployment or K12 permission change.

## 1. Authority

Existing K11 resource ledger, K12 capability broker and K15 model-neutral gateway remain unchanged. WIGL-08 is a **shadow admission and metering model**, not a replacement. It cannot issue grants or consume K12 tickets, enable exposure, dispatch tools or authenticate MCP clients. Any real adapter must separately bind to K12/K15 with trusted principal, executor, exact operation, resource/site and request fingerprint, issue/consume at action time, recheck revocation and keep tickets/credentials out of model context. See docs/K12/GOVERNANCE.md and docs/K15/MANAGER.md.

Reference checked 2026-12-20: https://modelcontextprotocol.io/specification/2025-06-18/basic/authorization (HTTP transport authorization and audience binding). This implementation does not claim protocol compliance or implement OAuth, bearer token verification, metadata, remote authentication, token issuance or forwarding. Host-verified evidence is an operator assertion, not a credential. Real servers must validate audience, scope and expiry independently; never pass a client token through to a different upstream resource. Service controls are assertions, not actual middleware or rollback implementation.

## 2. Exact catalog and receipts

Call `core.infrastructure_governance.access.evaluate(registry=..., capture=..., services=..., principals=..., rates=..., events=...)`.

- Capture declares source_ref, one compatible meter_ref, half-open UTC window (max 31 days), as_of after completed window, and complete boolean. Complete means all attempts in the declared policy scope are represented and window starts with zero usage/reservations (no carry-over). Trusted host must establish coverage, not accept client claims. Incomplete history cannot yield admission candidates.
- Service catalog: unique logical service_id, canonical K02 site_id, transport api/mcp, exact operation_ref and audience_ref, explicit read_only, rollback_verified, abuse_controls_verified and controls_ref; window calls/CPU ms/egress bytes caps, UTC-minute calls cap, per-call request bytes/CPU ms/egress caps. Logical service is not endpoint discovery. Actual endpoint and operation semantics are outside scope. Restricted content access is not inferred from site audience: future host must independently apply K12/K15 data-level scope, minimization and disclosure policies. Write operations and missing control assurances are held.
- Principal policy: exact logical principal ID, explicitly allowed service IDs and shared window/rate caps across API/MCP. No wildcard, inheritance or autonomous grant. Unknown principal denied; invalid service/site scope rejects audit rather than probing.
- Request: unique request_ref within stream, principal/site/service/operation, arguments_sha256 (externally canonicalized payload hash, no actual argument/secret), observed_at, positive trusted sequence, request bytes and reserved CPU ms/egress bytes. Nonnegative integer units only. request_digest binds entire modeled request including reservation and time; local digest, not signature or K12 ticket.
- Authorization receipt: unique receipt_ref, grant_ref, principal_id, audience_ref, request_sha256, valid_from/expires_at (max 24h, exclusive expiry), host_verified and revoked (asserted at request time). Must match exact digest, principal, allowed service and operation, intended audience and valid interval; missing/mismatch/revocation/unverified -> denied. No receipt reuse across distinct requests. Grant max-use and online revocation remain K12 responsibilities.
- Usage receipt: unique receipt_ref, matching capture meter_ref and request digest, complete flag, nullable handler_executed, nullable metered_requests, cpu_ms and egress_bytes. Meter units independent, never derived from admissions, HTTP requests or application invocations. Private collector must establish disjoint request attribution and identical units; binding/meter mismatch and duplicate receipts reject. Unmatched account consumption stays separate. Unknown/incomplete not treated as zero.

Exact repeated event envelopes deduplicate by request_ref. Conflicts reject all. Distinct requests require unique trusted sequence and nondecreasing UTC time. Unknown fields and invalid units/types reject. Outputs omit raw payload hashes, authorization and meter receipt IDs, grant IDs and credentials. Logical request/service IDs, principal reservations, costs, policy and registry fingerprints remain potentially private; real reports belong in private storage. Report digest binds model outputs, not authenticated input. Trusted caller independently enforces raw byte bounds and retention. Reference limited to 1,000 services/principals and 100,000 event rows.

## 3. Shadow admission

Traverse unique requests in trusted sequence. Check authorization, service controls, complete history, per-call bounds, service/principal limits. Fixed UTC-minute buckets cap **admitted** calls; all attempts (including denied) measured separately with service peak attempt count. Window counters shared across principals per service and across services per principal. Reserve one call, requested CPU ms and egress bytes only on admission; no refund even if work fails, conservative accounting. Zero cap means zero capacity in that dimension; equality allowed. Reasons: denied, service-hold, insufficient-history, resource-limit, rate-limited, quota-exceeded, admitted-simulation. Rate limit takes precedence when both rate and window cap violated. Every decision external_execution_authorized=false.

Fixed-minute buckets allow boundary bursts; no sliding-window, token bucket, pre-auth ingress/DDoS enforcement, parallel reservation, distributed atomicity, cancellation, durable idempotency, actual response limit or automatic rollback. Abuse/rollback flags require independently verified controls (e.g. tested kill switch, known-good configuration, request timeout/size/quotas). Real systems must enforce these separately, including admission atomicity, upstream controls and revocation. Sequential in-memory simulation is not a safety/security certification.

## 4. Independent usage and cost

Sum complete known meter fields for **all unique attempts**, including denied/throttled/failed. Denial may still consume ingress resources. Handler-executed true despite shadow denial is flagged for review, not proof of bypass: actual policy may differ. Admitted request with measured CPU/egress above reservation flags overrun without retroactive policy change/refund. Incomplete receipts contribute no recognized quantities; report each meter known count and subtotal. Complete capture and complete known coverage of every meter are required for full conditional total. Service-level totals reconcile to known aggregate by disjoint request identity; no shared account fee allocation.

Rates are explicit synthetic nonnegative integer nano-USD per metered request, CPU ms and egress byte with one logical price_ref, not a vendor price quote. Multiply recognized quantities by corresponding rates and sum exactly; decimal-string nano-USD avoids floating errors. known_linear_cost_nano_usd is arithmetic on recognized quantities, not necessarily real bill lower bound; conditional_cost_nano_usd null if coverage incomplete. No base fee, free allowance, tiered pricing, FX, taxes, refunds, revenue, profit or invoice. WIGL-02 remains separate account-wide provider-meter tariff scenario. Never add this allocated hypothetical cost to WIGL-02/K11 without independent reconciliation to avoid double counting. Payment disabled, invoice_amount null. Language-neutral integer units, exact decimal strings, schema and digests preserve EML-P adapter boundary; no compiler dependency or interoperability certification.

## 5. Synthetic replay

```python
import json
from pathlib import Path
from core.infrastructure_governance.access import evaluate

registry=json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case=json.loads(Path("examples/infrastructure-governance/synthetic-access.json").read_text())
r=evaluate(registry=registry, **case)
assert r["admitted"]==2
assert r["usage"]["conditional_cost_nano_usd"]=="3550"
assert r["payment_enabled"] is False
for d in r["decisions"]:
    print(d["request_ref"],d["decision"],d["findings"])
```

Fabricated 6 rows, 5 distinct receipts: 2 shadow admissions, 1 minute-rate denial, 1 audience denial, 1 window quota denial. All five have an invented metered request; total 100 CPU ms and 50 egress bytes. Synthetic linear model: 5*300 + 100*20 + 50*1 = 3550 nano-USD (0.00000355 USD). These are neither vendor rates, real usage nor invoice. No request executed.

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Next WIGL-09: cross-site proposal/test/canary/review/rollback evidence lifecycle; no live canary.
