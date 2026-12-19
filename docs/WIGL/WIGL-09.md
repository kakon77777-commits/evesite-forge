# WIGL-09 — Cross-site rule learning and rollback governance

Status: **synthetic offline replay only; Production HOLD**.

## Contract

WIGL-09 is part of EveSite Forge's existing website manager, not a second control
plane. It reuses the normalized K02 snapshot and the canonical JSON SHA-256
profile from WIGL-01. WIGL-02–08 observations may inspire a candidate, but do not
automatically become evidence, policy, permission, deployment or a grant.

`core.infrastructure_governance.learning.evaluate(registry=..., policy=...,
proposal=..., receipts=..., as_of=...)` accepts primitive JSON values and returns
`evesite-forge/wigl-learning/v1`. No external dependency, clock, network, file write
or provider I/O. EML-P can implement the same JSON contract without replacing the
Python reference interpreter. SHA-256 uses sorted keys, ASCII JSON escapes,
compact separators, UTF-8 bytes, and no non-finite values; all quantities are
integers. A hash identifies input content; it is not a signature or a proof of
authority.

## Transfer and replay

Only a synthetic K02 snapshot is accepted. Source and target are distinct
canonical IDs, both operating, with identical declared site type, classification
and governance policy ID. These are necessary scope checks, not proof that the
sites have equivalent traffic or underlying infrastructure.

The proposal binds the registry and policy digests, source and target sites,
logical rule and cohort references, distinct baseline/candidate state hashes,
creation and exclusive expiration. Policy defines one lower-is-better metric
(LCP/FCP/TTFB P75 in milliseconds or matched Worker invocation counts), a minimum
matched sample count, minimum absolute improvement, maximum error-count increase
and bounded lifetime (at most 31 days). Each source/target measurement asserts
the same number of baseline and candidate samples, metric, unit and cohort;
incomplete data, too few samples, insufficient improvement and error regression
block progression. The engine does not calculate P75, collect observations or
infer causal effects.

| Prefix | Site | Gate |
| --- | --- | --- |
| proposed | target | exact registry/policy and declared scope |
| source-supported | source | source paired synthetic evidence |
| synthetic-passed | target | target paired synthetic evidence |
| canary-simulated | target | target paired synthetic canary evidence |
| reviewed | target | separate logical reviewer accepts exact prior chain |
| offline-approved | target | separate logical approver accepts offline-rehearsal scope only |
| rollback-rehearsed | target | supplied restoration receipt matches candidate and baseline hashes |

Every receipt binds the proposal digest and the previous receipt digest (first
binds proposal), strict stage order, unique receipt ID and distinct actor IDs,
exact site, synthetic mode and strictly increasing UTC receipt times prior to
expiration and no later than evaluation time. Any rejected gate prevents further
receipt advancement. A structurally invalid chain is rejected, not repaired.
A valid nonblocked chain evaluated at/after expiration is expired. Failure
retains the blocked state. No live canary or rollback is run, and reports always
deny external execution and production.

Logical actor IDs, matched samples, measurement values and rollback digests are
trusted synthetic assertions. This is not signature verification, authenticated
independence, observed data freshness, durable ledger, actual rollback,
statistical significance, A/B randomization, automatic rule discovery or
cross-site live enforcement. Receipt timestamps describe asserted recording
times, not independently verified collection periods. K08, K09, K12, K15 and K16
remain unchanged. Real tests, authority, durable state, independent evidence and
explicit release approval are future integration work. Do not publish private
site inventory, measurements, rule payloads or telemetry.

## Reproduce

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
python - <<'PY'
import json
from pathlib import Path
from core.infrastructure_governance.learning import evaluate
reg=json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case=json.loads(Path("examples/infrastructure-governance/synthetic-learning.json").read_text())
print(json.dumps(evaluate(registry=reg,**case),indent=2))
PY
```

The fixture contains six distinct synthetic stages. All three evidence receipts
assert 100 matched samples, 200 to 170 milliseconds and one error per arm.
The replay reports rollback-rehearsed, six verified stages, production disabled,
external execution denied, and no live canary or rollback performed. The apparent
30 ms improvement is invented data, not a measured performance result.
