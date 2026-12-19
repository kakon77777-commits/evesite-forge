# WIGL-07 | AI 可讀網站、機器可讀內容與多格式語義一致性治理

Status: offline synthetic reference / Production HOLD. Continues Draft PR #4. No actual publication, network reads, content upload, site rendering changes, indexing request, or permission changes.

## 1. Scope

The goal is a verifiable shared source for human-readable HTML, text-oriented Markdown and machine-readable JSON. Use a deterministic **restricted literal publication profile**, not statistical similarity or an LLM assertion. The reference renderer creates three different byte representations from one ordered structured document; exact comparison of captured bytes establishes conformance to that profile only. It cannot prove arbitrary semantic equivalence, translation equivalence, accessibility, crawler consumption, indexing, AI comprehension or rich-result eligibility.

References checked 2026-12-20:
- https://spec.commonmark.org/0.31.2/#backslash-escapes
- https://spec.commonmark.org/0.31.2/#fenced-code-blocks
- https://developers.google.com/search/docs/appearance/structured-data/sd-policies

Google's structured-data guidelines require content to represent the page accurately. Our JSON is a project-specific machine-readable document, **not** Schema.org/JSON-LD, a claim of Search eligibility, or a structured-data validator.

## 2. Canonical source and profile

`core.infrastructure_governance.content.project(source)` returns an offline map of html, markdown and json Unicode strings, encoded as strict UTF-8 when persisted. It does not write files or publish. Source schema `evesite-forge/wigl-content-source/v1` includes canonical K02 site ID, logical content ID, explicit locale, source and revision references, updated_at UTC, visibility (public/private/unknown), title and ordered blocks. Version identifiers are asserted logical IDs, not authenticated Git commits. Locale accepts a restricted language/optional region form; unknown locale and full script tags are outside scope. Translation equivalence is not inferred.

Block kinds: heading (level 2 under title), paragraph, literal code (explicit language label and LF-terminated content). Inline title/heading/paragraph text is literal, single-line, nonempty and uses single interior ASCII spaces. Reject leading/trailing whitespace, extra spaces, controls, Unicode format/surrogate/unassigned characters, and other whitespace forms not supported by the profile. Code accepts LF, tabs and spaces (including NBSP); it retains qualifying source characters and whitespace exactly, requires a terminal LF, rejects CR and unsupported control characters. No Unicode normalization or lossy escape round trip. Source JSON is deterministic sorted-key, compact, Unicode-preserving serialization with trailing LF, hashed with SHA-256; this is a local profile, not a claim of RFC 8785 compliance. The source hash includes identity, revision, locale, timestamp, visibility, provenance reference, title and block order/content.

HTML: deterministic standalone document with declared UTF-8 and explicit lang; escaped title, heading, paragraph and literal code text; no script, raw HTML, CSS, external resources, links or executable input accepted. The metadata element contains source SHA-256. The static template is not a general sanitizer. Markdown: generated title/headings, paragraphs with ASCII punctuation backslash-escaped according to the selected literal CommonMark profile; code blocks use a fence longer than any embedded backtick run, retaining the source text. The source digest is present in a generated HTML comment. Math strings are literal (not typeset), with the original source unchanged; use a code block for literal multi-line formulas/source. JSON: deterministic UTF-8 with profile identifier, full structured source and source_sha256. HTML/Markdown are not byte-equal to JSON; their expected bytes are derived from the same source. No arbitrary Markdown/HTML parsing, mathematical typesetting, tables, lists, images, links, rich media, embedded markup, scripts or browser execution supported. The fixture verifies exact serialization; an independent CommonMark renderer/browser equivalence test is deferred.

## 3. Audit contract

`evaluate(registry=..., as_of=..., max_age_seconds=..., documents=...)` takes one or more explicit source and representation maps. Each map declares exactly html, markdown, json as capture receipts or null. Unique document key is (site_id, content_id, locale) and the site must be canonical in K02. Different locales have independent identity and projections. Duplicate document and receipt references reject, as do out-of-scope sites, invalid chronology, malformed shapes and unsupported source content. Each receipt carries logical receipt_ref and source_ref, captured_at UTC, complete boolean, captured visibility, media_type (nullable), revision_ref (nullable), source_sha256 (nullable), sha256 of exact captured UTF-8 body (nullable) and body string (nullable). Body is the actual full captured text after agreed UTF-8 decoding with no CRLF or BOM conversion; external collector must establish original wire/decoded byte semantics and representation identity. SHA-256 is computed over those exact UTF-8 bytes; an independent collector should attest where/when and under which scope bytes were retrieved. No arbitrary URLs, HTTP access, credential handling or live capture provided.

Each format is evaluated independently:
- missing, unknown: no complete usable receipt.
- integrity-mismatch: supplied body digest conflicts with recomputed digest.
- predates-source or stale: older than source revision timestamp or outside explicit freshness cutoff.
- media-type-mismatch: not exact profile type (HTML text/html; charset=utf-8, Markdown text/markdown; charset=utf-8, JSON application/json). These are profile choices, not an exhaustive media parser.
- provenance-mismatch: revision or source digest differs.
- projection-mismatch: honest capture digest still has different bytes from canonical projection, including extra/omitted text, reordered blocks, changed metadata, or alternative formatting. Even semantically equivalent formatting is not accepted by this restricted profile.
- visibility-unverified: capture does not explicitly assert public visibility.
- matched: all checks passed.

The audit is intentionally conservative: source and registry site audience must both be public before any candidate classification. A declared private/unknown source or non-public site with a receipt claiming public exposure raises privacy_conflict (not confirmed exposure), and blocks. Missing/stale/other incomplete evidence yields insufficient-evidence. Integrity, media, provenance or projection mismatch blocks when observed by the ordered checks. All three matched, public site and public source yield candidate-only, never release approval. State precedence preserves the first decisive condition, not an exhaustive issue list. Source and capture provenance is operator-asserted, not authenticated. Hashes help detect drift but cannot establish authorship, entitlement, freshness or actual accessibility independently. K04 private storage and K08–K16 authority/release contracts remain unchanged. No automatic correction or generation of a production release.

The report excludes source text and captured artifact bodies, retains logical metadata and expected/observed hashes, deterministic registry and report fingerprints. Real metadata/hashes may still be private; do not publish the reports or source bodies. The pure projector can render private drafts to caller memory for offline comparison only, never treats rendering as authorization. Bound source serialization to 256 KiB, individual projections/captures to 1 MiB, 512 blocks, 1,000 documents and 16 MiB aggregate source/expected/observed byte budget. This is a trusted-host bounded reference, not an input service or benchmark for massive corpus deployment. Trusted caller must independently enforce raw input size and access control.

EML-P adapter can consume the structured source or deterministic JSON profile (ordered block semantics, literal UTF-8 content, exact digest fields, explicit nullable state). No verified compiler equivalence or EML-P runtime dependency. WIGL-06 body comparison hashes are a separate capture contract: only compare matching encoding, profile, source revision and representation.

## 4. Synthetic replay

```python
import json
from pathlib import Path
from core.infrastructure_governance.content import evaluate

registry=json.loads(Path("examples/registry/synthetic-registry.json").read_text())
case=json.loads(Path("examples/infrastructure-governance/synthetic-content.json").read_text())
r=evaluate(registry=registry, **case)
for document in r["documents"]:
    print(document["content_id"],document["decision"],{k:v["state"] for k,v in document["formats"].items()})
assert r["production"]=="HOLD"
```

Three fabricated documents with three formats each:
- article-a: all three match; candidate-only.
- article-b: Markdown appended text with a valid recomputed capture hash, but different expected bytes; blocked.
- article-c: JSON capture stale; insufficient-evidence.

Fixture is stored as UTF-8 text receipts containing the raw synthetic projections. Tests include literal escaping versus HTML injection, dynamically sized code fences, source hash changes, honest but mismatched capture hashes, revision/provenance/media drift, missing/incomplete/stale inputs, privacy scope, unsupported content, exact Unicode preservation, deterministic ordering and independent HTML parsing of the text nodes.

```sh
python -m unittest discover -s tests -p 'test_wigl*.py'
```

Next WIGL-08: API/MCP surface economics, authorization, metering and abuse/rollback evidence without payment activation.
