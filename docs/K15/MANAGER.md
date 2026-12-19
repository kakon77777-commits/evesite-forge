# K15 — Model-neutral website manager tool gateway v1

## Scope
A trusted-host in-process JSON gateway over the original three K12 local executor operations and the WIGL-10 synthetic read-only operation. No model vendor SDK, API key, agent runtime, HTTP/MCP server, background task, remote network, external deployment, registry modification, DNS writes, payment or shell. K08 production HOLD unchanged. K14 exchange evidence remains separate; exposing exchange, live health and resource tools through independently scoped grants is future work. No actual AI provider integration is claimed.

## Trust and host binding
A trusted human/operator or host integration authenticates the principal independently, owns configured stores/staging and holds grant administration separately. Use K12 executor input helpers to derive exact capability requests and arrange the operator-approved grant for that principal and executor. Construct ManagerGateway with broker, LocalExecutor, authenticated principal_id and logical session_id. Host binds each work item with bind_site, bind_preview, bind_inspection or bind_wigl, choosing opaque logical handle, exact revision/generation/source and preapproved grant ID. These host methods are not protocol tools. Binding does not assert the grant is valid. Only explicitly selected handles and their canonical site ID/operation are disclosed. Config seals at first valid call. The model cannot select filesystem paths, grant IDs, target IDs, clock, principals, executor IDs, SQL, arbitrary URLs or code. No operator key is loaded by the gateway. A host must not expose the in-process Python object or interpreter to model code. OS/process isolation and authenticated remote transport remain pending; the model must receive only JSON request/response messages. Trusted local clock and controlled staging/stores required. Default production path lets K12 obtain the time at issue/consume; injected clock is a trusted test seam, not model input. This is not a hard real-time expiry guarantee under lock contention.

Example host-side synthetic integration (use actual trusted private store and exact preapproved grant, not fabricated ID):
```python
from core.governance.executor import LocalExecutor
from core.manager.gateway import ManagerGateway
executor = LocalExecutor(broker, executor_id="local-executor")
gateway = ManagerGateway(broker, executor, principal_id="manager-test", session_id="session-test")
gateway.bind_site("site-a", asset_store, "research-a", 1, grant_id=approved_grant_id)
# Send only gateway.process(raw_utf8_json) output to the model.
```
Before binding, operator creates grant from registry_input/preview_input/inspection_input as documented in K12. Bindings freeze the requested scope/version; later registry changes do not silently substitute latest. Input drift is revalidated by K12 at consume. One instance per authenticated host session; no dynamic rebinding after first call.

## Protocol
Request: schema_version=evesite-forge/manager-tool-request/v1, request_id (logical ID), tool, arguments. Closed tool set:
- tools.list: {}. Returns fixed tool catalog and host-configured handles, not a list of currently usable grants.
- proposal.create: handle, intent, reason_code (closed enums). Produces deterministic digest-bound proposal, never enqueues, approves or executes it.
- registry.site.read: handle. L0; exact pinned registry site/revision, returns minimized type/classification/lifecycle and counts, not URLs, source repository, title, full manifest or other site IDs.
- preview.version.read: handle. L0; pinned historical preview generation/build and integrity-checked receipt summary.
- wigl.synthetic.read: handle. L0; only the pinned fixed public synthetic suite report, not real fleet observations. Host binds using bind_wigl; see [WIGL-10](../WIGL/WIGL-10.md).
- preview.inspect: handle. L2; exact staged input with bounded in-memory rendering, receipt summary, no object write.

Response: schema_version=evesite-forge/manager-tool-response/v1, request_id (null if invalid), status ok/rejected/denied/failed, result or null, reason or null, external_execution_authorized=false, deployed=false. All returned facts remain scoped data, not instructions or proof of real deployment/health. No raw source text, secret, grant IDs, tokens, local paths or exception detail in model result. Denied or failed calls never silently fall back to privileged tools. Model-supplied unknown fields, tools, duplicate keys, invalid UTF-8 or oversized request rejected. process accepts bounded UTF-8 bytes (8 KiB) and returns newline-terminated JSON bytes; no stdio listener/transport itself. invoke accepts validated JSON objects for host integration. Maximum 100 handles and 512 valid unique request IDs per session, reject duplicates without issuing another ticket, no eviction; malformed requests do not consume the session quota. In-memory replay guard is session-local only; K16 adds durable task identity/idempotency. Python RLock serializes calls within one instance; existing SQLite connections remain thread-affine, call from owning trusted thread. No claim of multi-process security, rate limiting or cancellation. 

## Execution
The gateway uses host-held exact grant ID/request to issue short-lived K12 ticket; executor identity is checked. Trusted executor independently re-derives request and consumes ticket before release of metadata or render. Revocation, expiry, principal mismatch, scope change and quota block use. Ticket remains private, quota spent at issuance even if executor fails or revocation intervenes. No retry. Only result summary returned; K12 audit tracks issue/consume (not proof of successful action). Host-side error sanitization is intentional. For registry reads and preview reads, trusted preflight may access internal data before the permit but never returns it on denial. Proposal is L1 local description referencing an explicitly disclosed handle and pinned binding. It can propose observe-health, resource/release/rollback review or local read/inspection; it is not an authorization or external action. Durable queue and decision audit of proposal lifecycle belong to K16.

## Validation
`python tests/test_manager_gateway.py`: synthetic private stores, K12 real grant issuance/consumption, scope mismatch, expiry, revocation between issue/consume, quota, request replay, source drift, minimized output, proposal-only behavior, closed tool and JSON validation. No remote calls. Existing K13 human console remains private and separate from AI. Future adapters (MCP, local model, provider tool calling) should translate only envelopes; no direct privileged access.
