# K11 — Domain, DNS, TLS and cost inventory v1

## Scope
Private read-only resource inventory, offline evidence intake and time-bounded summaries. No live registrar/DNS/TLS/billing provider requests, ownership verification, certificate issuance, DNS writes, renewal, payment, purchase, or background reminders. K10 remains the independent scoped HTTPS observation tool. This phase imports structured evidence from a trusted local operator, not provider-attested results. K12 must supply independent capability authorization; K13 can render the resulting summaries.

## Contract
Resource snapshot binds exact normalized K02 registry via SHA-256. Snapshot time is UTC, at or after registry time; evidence cannot postdate snapshot. All evidence uses source_kind, opaque source_ref and observed_at; source ref is a declared pointer, not authentication. Do not put provider credentials, raw invoice documents or private metadata in public Git. No implicit asset discovery. Unknown fields, duplicates, unregistered references fail closed.

- domains: only explicit K02 domain records. registrar_ref, expiration UTC and auto-renew declaration nullable. Missing records visible as unobserved. Ownership and renewal remain unverified.
- DNS: exact registered domain/endpoint hostname and type A/AAAA/CNAME/NS/MX (one row per hostname/type). Expected null = no baseline, [] = expected no data. Observed null or status answer/no-data/error with evidence; error never means absent. Canonical IP/name/MX values, no scoped IPv6, wildcard, raw TXT, or null MX support. Compare canonical record sets for match/drift/unknown. No raw secrets; private addresses can be declared in offline inventory but never probed by this module. No DNS authoritative proof, TTL, resolver selection or DNSSEC validation.
- TLS: registered HTTPS default-port hostnames only. Observation null or reported cert (SHA-256, not_before/not_after) or connection/verification error with null cert fields. Imported data does not verify actual certificate chain, identity, validity, trust or current service. Multiple SNI/port profiles deferred.
- costs: logical cost_id and unique provider_ref/billing_ref pair, category, cadence monthly/annual/one-time, basis declared-fixed/estimate/unknown, currency, nonnegative integer amount_minor (null for unknown), one or more exact site/domain/deployment resource links, evidence. One billing item counted once even if shared. Currency minor-unit mapping is a bounded supported set; no FX or merging currencies. Monthly equivalent uses exact rational minor units (annual/12), not a charged monthly invoice. Fixed and estimated recurring sums separate; one-time items separate. Unknown and stale items not silently zeroed; zero subtotal can have no known items. No proration, tax inference, payment scheduling, usage metering, per-site cost allocation or complete actual-spend claim. Resource links are explicit, not proof of billing coverage. Operators supply a current active-cost snapshot; no auto inference from historical bills.

## Summary
As-of must not predate snapshot. Warning horizon 1–365 days, freshness 60 seconds to 366 days (default 86400). Domain/certificate reported expiry is computed from declared timestamps, exact seconds; current status unknown for stale or missing observation. TLS not-yet-valid reported separately. DNS current comparison unknown for stale/error/no expected baseline. All historical values remain visible. Cost totals include only fresh declared/estimated amounts; stale and unknown counts explicit, currency groups independent; verified_total_cost=null and completeness unknown always. Coverage identifies missing domain records, missing DNS hostname records, missing TLS host observations and unlinked registered resources, not global inventory completeness. No alert delivery.

## Local use
Dedicated owner-only directory outside Git; Windows ACL operator-managed. Sample resource template contains a placeholder for the normalized registry digest. In a private directory prepare the synthetic sample via Python (replace paths as appropriate):
```python
from core.manifest.contract import load_json
from core.registry.model import normalize
from core.discovery.engine import digest
from pathlib import Path
import json
registry = load_json(Path("examples/registry/synthetic-registry.json"))
resources = load_json(Path("examples/resources/synthetic-resource-template.json"))
resources["registry_sha256"] = digest(normalize(registry))
Path("/private/synthetic-resources.json").write_text(json.dumps(resources), encoding="utf-8")
```
```sh
python -m core.resources.ledger --db /private/resources.sqlite3 init
python -m core.resources.ledger --db /private/resources.sqlite3 save --registry examples/registry/synthetic-registry.json --resources /private/synthetic-resources.json --expected-revision 0 --actor operator-test
python -m core.resources.ledger --db /private/resources.sqlite3 summary --registry examples/registry/synthetic-registry.json --as-of 2026-12-15T01:00:00Z
python -m core.resources.ledger --db /private/resources.sqlite3 history
python -m core.resources.ledger --db /private/resources.sqlite3 export --revision 1
python tests/test_resource_inventory.py
```
Synthetic values are not company costs or real DNS/certificates. The resource DB stores normalized registry + resource snapshot, with append-only application history and expected_revision CAS, no cross-store atomicity. Exact same current snapshot is idempotent; older time rejected. Current summary must match supplied registry digest; re-intake on registry change. Historical export includes original registry. No tamper-proof store, signed evidence, encryption or retention tooling. No network in tests.