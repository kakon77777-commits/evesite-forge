# K17 — Cross-conversation portable website source handoff v1

## Purpose
Transfer a source projection from any trusted local research/product/design workflow to another authorized operator or manager host without granting execution or publication rights. One deterministic ZIP file; no API credentials, original source repository contents, private operational records or arbitrary scripts. The package is a candidate source bundle, not a deployed website or a K12 grant. No network transfer, automatic registry update, background task or build is triggered. Use trusted local host, private external directories and an independently verified transfer channel. All examples synthetic.

## Format and identity
Outer canonical ZIP contains exactly manifest.json, handoff.json and source.zip. Inner source.zip contains exactly K05/K06 validated site.json plus referenced allowlisted .md/.txt files, relative to source root. Both archives use sorted portable ASCII paths, ZIP_STORED, fixed DOS timestamp 1980-01-01, regular-file Unix mode 0600, no ZIP64/extra fields/comments/data descriptors/links. JSON metadata canonical UTF-8 (ASCII escapes, sorted keys, compact separators, final newline). Receiver reconstructs exact canonical ZIP and rejects any different encoding; use the provided packer rather than generic compression. Outer cap 3 MiB, inner cap 2 MiB + 128 KiB, each consumed source file 256 KiB, source sum 2 MiB, 65 source members. No recursive extraction or generic ZIP handling. Reject path traversal, collisions (including directory case), duplicate names, extra files, links and unknown engine. No source content executed.

Packer starts with a valid K01 manifest and K05/K06 source staging. Reads only validated projection; no renderer execution. It deliberately creates a new portable bundle manifest: same site ID/title/type/classification, candidate lifecycle, source.kind=bundle, source.visibility=private, source.root=source, source.bundle_sha256=SHA-256 of the exact inner source ZIP bytes; repository/revision=null, deployment=none, release.request=none, policy_id=handoff-local, approval_ref=null, auto_update_requested=false. Removes legacy origin and sorts projection. Original manifest is represented only by its canonical digest. No original Git/source pin verified. Private declaration is not rights review. Source content may still be confidential; operator must review before sharing. Neither bundle digest nor asserted producer_ref authenticates producer.

Handoff metadata binds site, engine, producer reference, original manifest digest, portable manifest digest, source ZIP digest, exact source file inventory and projection fingerprint; handoff_id is canonical SHA-256 of metadata body. Receipt additionally binds SHA-256 of complete outer archive. Manifest does not include outer archive hash, avoiding self-reference. Matching independently trusted pins detects changes, not authenticity or publication authorization.

## Local transfer
Create owner-only directory outside Git (Windows ACL manual). From a trusted ESF checkout:
```sh
python -m core.handoff.bundle pack --manifest examples/forge/product/manifest.json --source-base examples/forge/product --engine static --producer synthetic-producer --output /private/handoff.zip
python -m core.handoff.bundle inspect /private/handoff.zip
```
Record the returned archive_sha256 and handoff_id through a separately trusted channel. Transfer ZIP privately. On receiver, inspect and compare expected pins against separately trusted records. Inspect returns a receipt only, no writes or render. Do not treat pins generated solely from untrusted received archive as authentication. After explicit local operator review:
```sh
python -m core.handoff.bundle accept /private/handoff.zip --destination /private/accepted --expected-archive-sha256 <trusted-archive-sha256> --expected-handoff-id <trusted-handoff-id> --accept
python -m core.handoff.bundle verify-stage /private/accepted --expected-archive-sha256 <trusted-archive-sha256> --expected-handoff-id <trusted-handoff-id>
```
Fresh destination only. Reconstruct source tree with safe regular files, verify exact inventory and canonical archive before rename; never use extractall. Stage contains manifest.json, handoff.json, intake.json and source/. Stage and archive must remain private; no automatic source inspection disclosure to model. Staging receipt records checked bytes and no deployment/authority. Trusted single local writer, immutable staging between checks, no protection from malicious concurrent filesystem writers or hostile local admin. No overwrite, no automatic GC; failure removes own temporary stage. Archive writing exclusive, no fsync/power-loss protocol. Stage verification detects changes relative to independently held pins; expected pins should be retained outside the stage.

## Continuation with K07
After independently authorizing local preview, verify-stage immediately before K07:
```sh
python -m core.forge.pipeline --store /private/previews build /private/accepted/manifest.json --source-base /private/accepted --engine static --expected-generation 0
```
Use actual existing preview generation rather than 0 for an existing site. For K06 use composition engine as recorded. Compare K07 projection_sha256 in current receipt against intake receipt. K07 still reports source_pin_verified=false because its generic build path does not independently attest the handoff or original source. Intake is not a K07 trust override; later release requires independently reviewed target/manifest and new build, K08 HOLD remains. Source staging and build stores distinct, no cross-store atomicity. No registration, task approval, or provider execution follows intake automatically. To use AI inspection, trusted host binds exact manifest/stage through K12/K15 after separate grant. K16 task queue is independent; K17 does not restore or transfer credentials, identity, model context or active task leases. 

## Validation
`python tests/test_source_handoff.py`: deterministic bytes, actual inner ZIP pin, minimized manifest, exact staging verification, K05/K06 compatibility, explicit intake pins, tamper/links/limits/unsafe archives, no-render and no-overwrite, cleanup, CLI roundtrip. Synthetic temporary files only. Browser and actual cross-host transfer acceptance remain open.
