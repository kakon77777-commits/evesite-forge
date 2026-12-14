# K06 — Versioned template/module composition v1

## Scope and compatibility
Additive structured static composition. K05 site.json schema and receipts remain accepted by the original K05 CLI; v0.1 theory generator and Pages deployment workflow untouched. K06 adds a separate `core.forge.composition` entrypoint; only the K05 private preview writer is extracted as a shared function (same semantics). No migration required for legacy sites.

## Commands
Create owner-only output parent outside all Git checkouts, and restrict Windows ACL manually as in K05.
```sh
python -m core.forge.composition catalog
python -m core.forge.composition inspect examples/composition/product/manifest.json --source-base examples/composition/product
python -m core.forge.composition build examples/composition/product/manifest.json --source-base examples/composition/product --output /path/to/private-esf-previews/product-composed
python -m core.forge.composition build examples/composition/research/manifest.json --source-base examples/composition/research --output /path/to/private-esf-previews/research-composed
python tests/test_composition.py
```
Inspect renders in memory and emits deterministic receipt, no output directory. Build creates only a fresh private preview. No HTTP service or release authorization.

## Template registry
Exact version refs, no latest aliases or implicit fallback. Built-in template defines allowed site types and fixed layout/CSS. generic@1 supports all nine K05 static types; research@1 research/observatory, product@1 product/application/game, documentation@1 documentation, catalog@1 catalog, corporate@1 corporate. Visual variants are intentionally small but materially distinct (research typography, product hero, documentation wide-screen sidebar, catalog grid and corporate styling). No custom CSS injection. Versioned code is controlled by repository review; changing contract or rendering semantics requires a new ref or documented compatibility review. Artifact hashes bind actual output; ref names alone do not prove implementation integrity.

## Module registry
Each built-in module has an exact ref, config validator and renderer; no arbitrary imports, callbacks or plugin loading from user data. All eight may be combined in any compatible template:
- text@1: body.
- features@1: items with title/body.
- document@1: path to an allowlisted UTF-8 .md/.txt file; literal escaped display.
- faq@1: items with question/answer; native details/summary, no JS.
- metrics@1: items with label/value/note (text, not computed or verified metrics).
- table@1: caption, columns, rectangular rows of nonempty text; max 12 columns and 64 rows.
- notice@1: info/caution tone, body.
- page-links@1: items with page_id/label; target must be a declared page, no external/user supplied URL.

## Composition contract
Manifest is unchanged K01. source.root contains site.json with schema_version=evesite-forge/site-composition/v1, site_id, language, summary, template, pages. Each page has id,title,summary,modules. Each module instance has id,module,title,config. Index required; page IDs global unique, instance IDs page-local unique, anchors prefixed module-. Unknown fields, missing data, incompatible template/type, unknown versions, nonrectangular tables and unresolved links fail closed. All module dependencies declared by trusted validators; projection must exactly equal site.json plus referenced docs. Inherits K05 32 page / 32 block per page, path, byte, link, preview and content boundaries. Content escaped; same restrictive CSP and no input-derived CSS or executable code.

## Receipt and limits
Distinct schema evesite-forge/composition-build-receipt/v1, with manifest/projection/artifact hashes as K05, composition SHA-256, exact template and module instance counts. Deterministic for same staged source and generator code; no actual Git pin verification, authorization or deployment. Source pin and renderer provenance require later verification; receipt is not a signature. Repeated modules counted per instance, not distinct ref. Content truth, translation quality, real browser rendering/accessibility, responsive visual QA and production service execution not certified. Staging controlled by local operator; Windows ACL manual; no untrusted concurrent writers. K07 will add content-addressed multi-site incremental preview and promotion/recovery.
