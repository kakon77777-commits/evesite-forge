"""K06: versioned built-in templates and declarative module composition.

Only trusted, repository-defined renderers. No executable input, remote assets,
dynamic imports, publication, or deployment. Reuses K05 source/output boundaries.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Callable

from core.forge import generator as g
from core.manifest.contract import load_json, load_json_bytes, portable_path

SPEC = "evesite-forge/site-composition/v1"
RECEIPT = "evesite-forge/composition-build-receipt/v1"

BASE_CSS = """
.skip{position:absolute;left:-10000px;top:0}.skip:focus{left:12px;background:white;padding:10px;z-index:2}
.module{scroll-margin-top:12px}.module h2{overflow-wrap:anywhere}.module p{overflow-wrap:anywhere}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(180px,100%),1fr));gap:12px}
.metrics div{background:#edf2f5;padding:16px;border-radius:8px}.metrics dt{font-weight:600}.metrics dd{margin:6px 0 0;font-size:1.5rem;overflow-wrap:anywhere}
.metrics small{display:block;font-size:.85rem;color:#405366}
details{border-bottom:1px solid #d7dfe5;padding:12px 0}summary{cursor:pointer;font-weight:600}
.table-wrap{overflow:auto}table{border-collapse:collapse;width:100%;text-align:left}th,td{padding:10px;border-bottom:1px solid #d7dfe5;vertical-align:top;overflow-wrap:anywhere}caption{text-align:left;font-weight:600;margin-bottom:8px}
.notice{padding:14px;border-left:4px solid #185775;background:#edf2f5}.notice.caution{border-color:#9c541d;background:#fff3e7}
.page-links{padding-left:22px}.page-links li{padding:6px 0}
"""


@dataclass(frozen=True)
class Template:
    ref: str
    site_types: tuple[str, ...]
    layout: str
    css: str


TEMPLATES = {
    t.ref: t for t in (
        Template("generic@1", tuple(sorted(g.TYPES)), "generic",
                 ".hero{border-bottom:1px solid #d7dfe5}"),
        Template("research@1", ("research", "observatory"), "research",
                 "body{background:#f7f5ef;color:#26352d}main{max-width:850px}.hero h1,h2{font-family:Georgia,serif}section{border-color:#d9dbd2}a{color:#245847}"),
        Template("product@1", ("product", "application", "game"), "product",
                 "body{background:#edf3fa}a{color:#174f92}.hero{background:#193b65;color:#fff;border-radius:14px;padding:34px 26px;margin-top:12px}.hero .summary{color:#e5efff}"),
        Template("documentation@1", ("documentation",), "documentation",
                 "@media(min-width:900px){.layout-documentation{display:grid;grid-template-columns:235px minmax(0,1fr);gap:24px;max-width:1120px;margin:auto}.layout-documentation header{display:block;width:100%;border:0;align-self:start;position:sticky;top:0}.layout-documentation nav{display:grid;margin-top:20px}.layout-documentation main{min-width:0}.layout-documentation footer{grid-column:1/-1}}"),
        Template("catalog@1", ("catalog",), "catalog",
                 ".features{grid-template-columns:repeat(auto-fit,minmax(min(250px,100%),1fr))}.features li{border:1px solid #cbd5df;background:#fff}.hero{border-bottom:4px solid #185775}"),
        Template("corporate@1", ("corporate",), "corporate",
                 "body{background:#f8f8fa;color:#182c40}header{border-bottom:3px solid #173a59}.hero h1{letter-spacing:-.035em}section{border-radius:4px}"),
    )
}


@dataclass(frozen=True)
class Module:
    ref: str
    description: str
    validate: Callable
    render: Callable


def checked_text(value, where, limit=4000):
    return g.text(value, where, limit)


def no_files(_cfg, _pages):
    return set()


def validate_text(cfg, pages):
    g.shape(cfg, "body", "text config")
    checked_text(cfg["body"], "text.body", 16000)
    return set()


def validate_features(cfg, pages):
    g.shape(cfg, "items", "features config")
    for item in g.array(cfg["items"], "features.items", 24):
        g.shape(item, "title body", "feature")
        checked_text(item["title"], "feature.title", 200)
        checked_text(item["body"], "feature.body")
    return set()


def validate_document(cfg, pages):
    g.shape(cfg, "path", "document config")
    path = cfg["path"]
    g.check(isinstance(path, str) and portable_path(path) and path.endswith((".md", ".txt")),
            "document requires portable .md or .txt source")
    return {path}


def validate_faq(cfg, pages):
    g.shape(cfg, "items", "FAQ config")
    for item in g.array(cfg["items"], "FAQ.items", 24):
        g.shape(item, "question answer", "FAQ item")
        checked_text(item["question"], "FAQ.question", 300)
        checked_text(item["answer"], "FAQ.answer")
    return set()


def validate_metrics(cfg, pages):
    g.shape(cfg, "items", "metrics config")
    for item in g.array(cfg["items"], "metrics.items", 24):
        g.shape(item, "label value note", "metric")
        checked_text(item["label"], "metric.label", 200)
        checked_text(item["value"], "metric.value", 100)
        checked_text(item["note"], "metric.note", 1000)
    return set()


def validate_table(cfg, pages):
    g.shape(cfg, "caption columns rows", "table config")
    checked_text(cfg["caption"], "table.caption", 200)
    columns = g.array(cfg["columns"], "table.columns", 12)
    for column in columns:
        checked_text(column, "table.column", 200)
    for row in g.array(cfg["rows"], "table.rows", 64):
        g.check(isinstance(row, list) and len(row) == len(columns), "table row width mismatch")
        for cell in row:
            checked_text(cell, "table.cell", 1000)
    return set()


def validate_notice(cfg, pages):
    g.shape(cfg, "tone body", "notice config")
    g.check(cfg["tone"] in ("info", "caution"), "unknown notice tone")
    checked_text(cfg["body"], "notice.body")
    return set()


def validate_page_links(cfg, pages):
    g.shape(cfg, "items", "page-links config")
    for item in g.array(cfg["items"], "page-links.items", 32):
        g.shape(item, "page_id label", "page-link")
        target = item["page_id"]
        g.check(isinstance(target, str) and target in pages, "unknown internal page link")
        checked_text(item["label"], "page-link.label", 200)
    return set()


def render_text(cfg, documents, prefix):
    return f'<p class="prose">{g.esc(cfg["body"])}</p>'


def render_features(cfg, documents, prefix):
    return '<ul class="features">' + "".join(
        f'<li><strong>{g.esc(item["title"])}</strong><p class="prose">{g.esc(item["body"])}</p></li>'
        for item in cfg["items"]) + "</ul>"


def render_document(cfg, documents, prefix):
    return f'<pre>{g.esc(documents[cfg["path"]])}</pre>'


def render_faq(cfg, documents, prefix):
    return "".join(f'<details><summary>{g.esc(item["question"])}</summary>'
                   f'<p class="prose">{g.esc(item["answer"])}</p></details>' for item in cfg["items"])


def render_metrics(cfg, documents, prefix):
    return '<dl class="metrics">' + "".join(
        f'<div><dt>{g.esc(item["label"])}</dt><dd>{g.esc(item["value"])}'
        f'<small>{g.esc(item["note"])}</small></dd></div>' for item in cfg["items"]) + "</dl>"


def render_table(cfg, documents, prefix):
    header = "".join(f'<th scope="col">{g.esc(col)}</th>' for col in cfg["columns"])
    rows = "".join("<tr>" + "".join(f"<td>{g.esc(cell)}</td>" for cell in row) + "</tr>"
                   for row in cfg["rows"])
    return (f'<div class="table-wrap"><table><caption>{g.esc(cfg["caption"])}</caption>'
            f'<thead><tr>{header}</tr></thead><tbody>{rows}</tbody></table></div>')


def render_notice(cfg, documents, prefix):
    return f'<p class="notice {cfg["tone"]} prose">{g.esc(cfg["body"])}</p>'


def render_page_links(cfg, documents, prefix):
    return '<ul class="page-links">' + "".join(
        f'<li><a href="{prefix}{g.page_path(item["page_id"])}">{g.esc(item["label"])}</a></li>'
        for item in cfg["items"]) + "</ul>"


MODULES = {m.ref: m for m in (
    Module("text@1", "Escaped text", validate_text, render_text),
    Module("features@1", "Feature cards", validate_features, render_features),
    Module("document@1", "Literal allowlisted UTF-8 document", validate_document, render_document),
    Module("faq@1", "Native HTML disclosure questions", validate_faq, render_faq),
    Module("metrics@1", "Declared metric labels, values and notes", validate_metrics, render_metrics),
    Module("table@1", "Bounded static table", validate_table, render_table),
    Module("notice@1", "Informational or caution notice", validate_notice, render_notice),
    Module("page-links@1", "Links to declared internal pages", validate_page_links, render_page_links),
)}


def catalog():
    return {
        "schema_version": "evesite-forge/composition-catalog/v1",
        "templates": [{"ref": t.ref, "site_types": list(t.site_types), "layout": t.layout}
                      for _, t in sorted(TEMPLATES.items())],
        "modules": [{"ref": m.ref, "description": m.description}
                    for _, m in sorted(MODULES.items())],
        "policy": "built-in-only; exact versions; no dynamic imports or executable source",
    }


def get_component(value, registry, kind):
    g.check(isinstance(value, str) and value in registry, f"unknown {kind} or version")
    return registry[value]


def validate_spec(spec, manifest):
    g.shape(spec, "schema_version site_id language summary template pages", "composition")
    g.check(spec["schema_version"] == SPEC, "unsupported composition version")
    g.check(spec["site_id"] == manifest["site_id"], "site identity does not match manifest")
    import re
    g.check(isinstance(spec["language"], str) and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}", spec["language"]),
            "invalid language tag syntax")
    checked_text(spec["summary"], "site.summary", 2000)
    template = get_component(spec["template"], TEMPLATES, "template")
    g.check(manifest["site_type"] in template.site_types, "template incompatible with site type")
    pages = g.array(spec["pages"], "site.pages", g.MAX_PAGES)
    page_ids = set()
    for page in pages:
        g.shape(page, "id title summary modules", "page")
        pid = page["id"]
        g.check(isinstance(pid, str) and g.SLUG.fullmatch(pid), "invalid page ID")
        g.check(pid not in page_ids, "duplicate page ID")
        page_ids.add(pid)
        checked_text(page["title"], "page.title", 200)
        checked_text(page["summary"], "page.summary", 2000)
    g.check("index" in page_ids, "index page required")
    docs, counts = set(), {}
    for page in pages:
        ids = set()
        for block in g.array(page["modules"], "page.modules", g.MAX_BLOCKS):
            g.shape(block, "id module title config", "module instance")
            mid = block["id"]
            g.check(isinstance(mid, str) and g.SLUG.fullmatch(mid), "invalid module instance ID")
            g.check(mid not in ids, "duplicate module instance ID on page")
            ids.add(mid)
            module = get_component(block["module"], MODULES, "module")
            checked_text(block["title"], "module.title", 200)
            docs.update(module.validate(block["config"], page_ids))
            counts[module.ref] = counts.get(module.ref, 0) + 1
    g.check({"site.json", *docs} == set(manifest["projection"]["files"]),
            "projection must contain exactly site.json and referenced documents")
    return template, docs, counts


def render_page(manifest, spec, page, documents, template, remaining):
    prefix = "" if page["id"] == "index" else "../"
    nav = "".join(f'<a href="{prefix}{g.page_path(p["id"])}"'
                  + (' aria-current="page"' if p["id"] == page["id"] else "")
                  + f'>{g.esc(p["title"])}</a>' for p in spec["pages"])
    title = g.esc(manifest["title"])
    start = (f'<!doctype html>\n<html lang="{g.esc(spec["language"])}"><head><meta charset="utf-8">'
             '<meta name="viewport" content="width=device-width,initial-scale=1">'
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'self\'; base-uri \'none\'; form-action \'none\'">'
             f'<meta name="description" content="{g.esc(spec["summary"])}">'
             f'<title>{g.esc(page["title"])} | {title}</title><link rel="stylesheet" href="{prefix}style.css">'
             f'</head><body><a class="skip" href="#main">Skip to content</a><div class="layout-{template.layout}">'
             f'<header><a class="brand" href="{prefix}index.html">{title}</a><nav aria-label="Pages">{nav}</nav></header>'
             f'<main id="main"><div class="hero"><h1>{g.esc(page["title"])}</h1>'
             f'<p class="summary">{g.esc(page["summary"])}</p></div>')
    end = f'</main><footer>{title} · {g.esc(manifest["site_type"])}</footer></div></body></html>\n'
    chunks = [start.encode("utf-8")]
    used = len(chunks[0]) + len(end.encode("utf-8"))
    g.check(used <= remaining, "generated artifact exceeds total cap")
    for block in page["modules"]:
        module = MODULES[block["module"]]
        content = module.render(block["config"], documents, prefix)
        # Prefix instance anchors so they cannot collide with the page shell IDs.
        chunk = (f'<section class="module" id="module-{block["id"]}">'
                 f'<h2>{g.esc(block["title"])}</h2>{content}</section>').encode("utf-8")
        used += len(chunk)
        g.check(used <= remaining, "generated artifact exceeds total cap")
        chunks.append(chunk)
    chunks.append(end.encode("utf-8"))
    return b"".join(chunks)


def load_inputs(manifest, source_base):
    g.manifest_check(manifest)
    projection = g.Projection(manifest, source_base)
    spec = load_json_bytes(projection.read("site.json", g.MAX_SPEC))
    template, docs, counts = validate_spec(spec, manifest)
    documents = {path: g.decode_document(projection.read(path)) for path in sorted(docs)}
    return spec, documents, projection, template, counts


def render_inputs(manifest, inputs):
    spec, documents, projection, template, counts = inputs
    files = {"style.css": (g.CSS + BASE_CSS + "\n" + template.css + "\n").encode("utf-8")}
    total = len(files["style.css"])
    g.check(total <= g.MAX_ARTIFACT, "generated artifact exceeds total cap")
    for page in spec["pages"]:
        raw = render_page(manifest, spec, page, documents, template, g.MAX_ARTIFACT - total)
        total += len(raw)
        files[g.page_path(page["id"])] = raw
    ins, outs = g.inventory(projection.raw), g.inventory(files)
    receipt = {
        "schema_version": RECEIPT, "generator": "evesite-forge/k06-composition/v1",
        "site_id": manifest["site_id"], "site_type": manifest["site_type"],
        "manifest_sha256": g.fingerprint(manifest), "composition_sha256": g.fingerprint(spec),
        "template": template.ref, "module_instances": dict(sorted(counts.items())),
        "projection_files": ins, "projection_sha256": g.fingerprint(ins),
        "artifact_files": outs, "artifact_sha256": g.fingerprint(outs),
        "source_pin_verified": False, "publication_approved": False, "deployed": False,
        "scope": "local-preview-only",
    }
    return files, receipt, projection.root


def prepare(manifest, source_base):
    return render_inputs(manifest, load_inputs(manifest, source_base))


def build(manifest, source_base, output):
    files, receipt, source_root = prepare(manifest, source_base)
    g.write_preview(files, source_root, output)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog")
    for action in ("inspect", "build"):
        cmd = sub.add_parser(action)
        cmd.add_argument("manifest", type=Path)
        cmd.add_argument("--source-base", type=Path, required=True)
        if action == "build":
            cmd.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "catalog":
            result = catalog()
        elif args.command == "inspect":
            _, result, _ = prepare(load_json(args.manifest), args.source_base)
        else:
            result = build(load_json(args.manifest), args.source_base, args.output)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print(f"composition rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
