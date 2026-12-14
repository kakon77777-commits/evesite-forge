# K05 — Generic static website forge v1

## Scope
Additive generic generation core. Preserve the v0.1 theory generator, examples, public index, build_all and production Pages workflow. K05 serves structured research, documentation, product, catalog, corporate and static presentations of applications, games, observatories and other sites. No running application/game, dynamic observatory, backend, microservice execution, JavaScript, raw HTML, remote assets or untrusted plugins. Theory interactive reference sites remain on legacy core. K06 will define versioned templates and module contracts.

## Local preview
Create an owner-only output parent outside Git. Windows: restrict ACL to authorized local account. Example POSIX:
```sh
mkdir -m 700 /path/to/private-esf-previews
python -m core.forge.generator examples/forge/product/manifest.json --source-base examples/forge/product --output /path/to/private-esf-previews/product
python -m core.forge.generator examples/forge/research/manifest.json --source-base examples/forge/research --output /path/to/private-esf-previews/research
python tests/test_generic_forge.py
```
Use fresh target directory each time. Inspect index.html locally. The returned JSON receipt goes to stdout, separate from the artifact; keep private because source paths and hashes can be sensitive. No production deployment. No web server opened.

## Input contract
K01 valid manifest, static technology, supported site type, candidate/reference/development/testing/operating/maintenance lifecycle, none or preview release intent, explicit allowlist. Caller stages source_base; source.root resolves inside it. Manifest pin is a declaration: generator does not fetch Git, verify commit/bundle digest, authenticate approval, or verify the complete source tree. It hashes exact consumed projection bytes, not all source files. Release rights remain external.

site.json schema evesite-forge/static-site/v1:
- site_id must match manifest; language tag syntax; summary.
- pages array (1–32) with unique portable lowercase IDs, index required; title, summary, blocks (1–32).
- text block: kind/title/body. features block: kind/title/items (title/body). document block: kind/title/path (allowlisted UTF-8 .md/.txt). Documents displayed as escaped literal text, not Markdown rendering. No HTML attributes, arbitrary URLs or executable code accepted. Unknown fields rejected.
- projection must be exactly site.json plus referenced documents, at most 64 documents. File caps: 256 KiB each, 2 MiB consumed total, 8 MiB artifact. No raw site spec, manifest, document file or unlisted source file emitted; document text intentionally rendered in HTML. Explicit allowlist is not content review or confidentiality proof.

## Safety / output
Portable path checks, exact case, no symlink/reparse point, regular files with one link, resolved containment; trusted immutable local staging directory assumed, no hostile concurrent filesystem writer or privileged operator threat model. Do not run on untrusted archives without extraction confinement. New preview target only; parent outside checkout and Git worktree, owner-only POSIX; Windows ACL manual. Generate fully in memory before creating stage; stage in target parent, remove on failure, rename to fresh target. K07 implements stronger concurrency/atomic promotion, recovery and incremental builds. No production directory modified.

Escaped text and derived local navigation, no script, restrictive CSP meta and responsive CSS. HTML pages and CSS only. The CSP is defense in depth, not security certification; browser and accessibility tests deferred. Static presentation of a product or app does not implement its functionality.

## Receipt
Canonical JSON SHA-256 fingerprints of manifest, consumed file inventory and generated artifact inventory, per-file size/hash. Deterministic given same manifest, bytes, generator. No timestamp included; build receipt is not deployment evidence or signature. source_pin_verified=false, publication_approved=false, deployed=false. Later K07/K09 bind verified source, build identity, artifact and deployment receipt. No auto-update or permissions.

## Fixtures
Synthetic two-page product (text/features/document), one-page zh-Hant research. No real product or enterprise data, no network. Generic CI plus K00–K04.
