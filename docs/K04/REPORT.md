# K04 — Engineering record / v0.5 candidate

- K03 commit 979a3cf8aa409cb945f347de8f2c497aa6e4ebdf passed [Validate run 49380788731](https://github.com/kakon77777-commits/evesite-forge/actions/runs/49380788731); K00–K03 all success, 84 test methods.
- K04 adds private SQLite ledger, full snapshot revision CAS, identity/slot history, report reconstruction, deduplicated evidence, separate review decisions, local query API/CLI and 32 test methods.
- K04 CI added; at commit authoring, execution of new revision is unverified. No production DB, company-wide inventory, authenticated actor, external deployment or HTTP service.
- No changes to legacy generator or deployment workflow; remain on Draft PR #3.
- v0.5 is a foundation candidate, not a released service; Phase 1 closes only after K04 CI and later operator checks as applicable.
- Next K05: generic site generator with backwards compatibility, allowlisted input and static reference fixture.
