"""K05: deterministic, allowlisted static site generation for private previews.

Local staged sources only. No source retrieval, arbitrary executable content,
approval verification, public deployment or replacement of existing outputs.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile

from core.manifest.contract import load_json, load_json_bytes, portable_path, validate

ROOT = Path(__file__).resolve().parents[2]
SPEC = "evesite-forge/static-site/v1"
RECEIPT = "evesite-forge/local-build-receipt/v1"
TYPES = {"research", "documentation", "product", "catalog", "corporate",
         "application", "game", "observatory", "other"}
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
MAX_FILE = 256 * 1024
MAX_SPEC = 256 * 1024
MAX_SOURCE = 2 * 1024 * 1024
MAX_ARTIFACT = 8 * 1024 * 1024
MAX_PAGES = 32
MAX_BLOCKS = 32
MAX_DOCS = 64

CSS = """*{box-sizing:border-box}body{margin:0;color:#1d2834;background:#f4f6f8;font:16px/1.65 system-ui,sans-serif}
header,main,footer{max-width:1020px;margin:auto;padding:24px}
header{display:flex;flex-wrap:wrap;justify-content:space-between;gap:18px;border-bottom:1px solid #d7dfe5}
nav{display:flex;flex-wrap:wrap;gap:16px}a{color:#185775}a:focus-visible{outline:3px solid #b46931}
.brand{font-weight:700}.hero{padding:38px 0 24px}h1{font-size:clamp(2rem,5vw,3.5rem);line-height:1.15;margin:10px 0}
h2{font-size:1.45rem;margin:0 0 12px}.summary{font-size:1.15rem;color:#405366;white-space:pre-wrap}
section{background:white;border:1px solid #d7dfe5;border-radius:12px;margin:18px 0;padding:24px}
.features{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr));gap:12px;list-style:none;padding:0}
.features li{background:#edf2f5;border-radius:8px;padding:14px}.prose,pre{white-space:pre-wrap;overflow-wrap:anywhere}
pre{background:#edf2f5;padding:16px;border-radius:8px;font:inherit}footer{font-size:.9rem;color:#405366}
@media(max-width:540px){header,main,footer{padding:16px}section{padding:16px}}
"""


class ForgeError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise ForgeError(reason)


def shape(value, keys, where):
    check(isinstance(value, dict) and set(value) == set(keys.split()),
          f"{where}: missing or unknown fields")


def text(value, where, limit=16000):
    check(isinstance(value, str) and bool(value.strip()) and len(value) <= limit,
          f"{where}: nonempty bounded text required")
    check(not any((ord(c) < 32 and c not in "\n\t\r") or 0x7f <= ord(c) <= 0x9f
                  or 0xd800 <= ord(c) <= 0xdfff for c in value),
          f"{where}: invalid text character")
    return value


def decode_document(raw):
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ForgeError("document: UTF-8 required") from None
    return text(value, "document", MAX_FILE)


def array(value, where, maximum):
    check(isinstance(value, list) and 1 <= len(value) <= maximum, f"{where}: invalid array size")
    return value


def manifest_check(manifest):
    check(not validate(manifest), "invalid K01 manifest")
    check(manifest["classification"]["technology"] == "static", "K05 supports static output only")
    check(manifest["site_type"] in TYPES, "site type not supported by generic K05 generator")
    check(manifest["lifecycle"] not in {"retired", "archived", "unknown"}, "site lifecycle outside preview scope")
    check(manifest["release"]["request"] in {"none", "preview"}, "production release outside K05 scope")
    projection = manifest["projection"]
    check(projection["mode"] == "allowlist" and "site.json" in projection["files"],
          "explicit projection allowlist containing site.json required")
    check(len(projection["files"]) <= MAX_DOCS + 1, "projection exceeds K05 file cap")


def is_link(path, info):
    # Junctions and other Windows reparse points are excluded as well.
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)))


def local_directory(value):
    path = Path(value)
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) and not is_link(path, info), "directory must not be a link")
    return path.resolve(strict=True)


def confined(root, relative, *, directory=False):
    check(portable_path(relative, root=directory), "unsafe source path")
    if directory and relative == ".":
        return root
    parts = relative.split("/")
    current = root
    for index, part in enumerate(parts):
        # Exact spelling also prevents ambiguous casing on case-insensitive filesystems.
        check(part in {entry.name for entry in current.iterdir()}, "source path missing or case mismatch")
        current = current / part
        info = current.lstat()
        check(not is_link(current, info), "source links/reparse points forbidden")
        if index < len(parts) - 1 or directory:
            check(stat.S_ISDIR(info.st_mode), "source directory required")
        else:
            check(stat.S_ISREG(info.st_mode), "regular source file required")
            check(info.st_nlink == 1, "hard-linked source file forbidden")
    check(current.resolve(strict=True).is_relative_to(root), "source escapes root")
    return current


class Projection:
    def __init__(self, manifest, source_base):
        self.allowed = set(manifest["projection"]["files"])
        self.root = confined(local_directory(source_base), manifest["source"]["root"], directory=True)
        self.raw = {}
        self.size = 0

    def read(self, path, limit=MAX_FILE):
        check(path in self.allowed, "source is not in the projection allowlist")
        if path in self.raw:
            return self.raw[path]
        file = confined(self.root, path)
        # Requires an immutable/controlled local staging directory; no malicious concurrent writers.
        with file.open("rb") as stream:
            raw = stream.read(limit + 1)
        check(len(raw) <= limit, "source file exceeds size cap")
        check(self.size + len(raw) <= MAX_SOURCE, "source bytes exceed total cap")
        self.size += len(raw)
        self.raw[path] = raw
        return raw


def validate_spec(spec, manifest):
    shape(spec, "schema_version site_id language summary pages", "site")
    check(spec["schema_version"] == SPEC, "unsupported static site schema")
    check(spec["site_id"] == manifest["site_id"], "site identity does not match manifest")
    check(isinstance(spec["language"], str) and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}", spec["language"]),
          "invalid language tag syntax")
    text(spec["summary"], "site.summary", 2000)
    pages = array(spec["pages"], "site.pages", MAX_PAGES)
    ids, docs = set(), set()
    for page in pages:
        shape(page, "id title summary blocks", "page")
        pid = page["id"]
        check(isinstance(pid, str) and SLUG.fullmatch(pid), "invalid page ID")
        check(pid not in ids, "duplicate page ID")
        ids.add(pid)
        text(page["title"], "page.title", 200)
        text(page["summary"], "page.summary", 2000)
        for block in array(page["blocks"], "page.blocks", MAX_BLOCKS):
            check(isinstance(block, dict), "block object required")
            kind = block.get("kind")
            if kind == "text":
                shape(block, "kind title body", "text block")
                text(block["body"], "text.body")
            elif kind == "features":
                shape(block, "kind title items", "features block")
                for item in array(block["items"], "features.items", 24):
                    shape(item, "title body", "feature")
                    text(item["title"], "feature.title", 200)
                    text(item["body"], "feature.body", 4000)
            elif kind == "document":
                shape(block, "kind title path", "document block")
                path = block["path"]
                check(isinstance(path, str) and portable_path(path) and path.endswith((".md", ".txt")),
                      "document requires portable .md or .txt source")
                docs.add(path)
            else:
                raise ForgeError("unknown block kind; raw HTML and executable modules are unsupported")
            text(block["title"], "block.title", 200)
    check("index" in ids, "index page required")
    check({"site.json", *docs} == set(manifest["projection"]["files"]),
          "projection must contain exactly site.json and referenced documents")
    return docs


def esc(value):
    return html.escape(value, quote=True)


def page_path(pid):
    return "index.html" if pid == "index" else f"pages/{pid}.html"


def render_page(manifest, spec, page, documents):
    nested = page["id"] != "index"
    prefix = "../" if nested else ""
    # All page hrefs derive from validated IDs; no input-supplied URL attributes.
    nav = "".join(f'<a href="{prefix}{page_path(p["id"])}"'
                  + (' aria-current="page"' if p["id"] == page["id"] else "")
                  + f'>{esc(p["title"])}</a>' for p in spec["pages"])
    blocks = []
    for block in page["blocks"]:
        kind = block["kind"]
        if kind == "text":
            content = f'<p class="prose">{esc(block["body"])}</p>'
        elif kind == "features":
            content = '<ul class="features">' + "".join(
                f'<li><strong>{esc(item["title"])}</strong><p class="prose">{esc(item["body"])}</p></li>'
                for item in block["items"]) + "</ul>"
        else:
            content = f'<pre>{esc(documents[block["path"]])}</pre>'
        blocks.append(f'<section><h2>{esc(block["title"])}</h2>{content}</section>')
    title = esc(manifest["title"])
    return (f'<!doctype html>\n<html lang="{esc(spec["language"])}"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'self\'; base-uri \'none\'; form-action \'none\'">'
            f'<meta name="description" content="{esc(spec["summary"])}">'
            f'<title>{esc(page["title"])} | {title}</title><link rel="stylesheet" href="{prefix}style.css">'
            f'</head><body><header><a class="brand" href="{prefix}index.html">{title}</a><nav aria-label="Pages">{nav}</nav></header>'
            f'<main><div class="hero"><h1>{esc(page["title"])}</h1><p class="summary">{esc(page["summary"])}</p></div>'
            + "".join(blocks) + f'</main><footer>{title} · {esc(manifest["site_type"])}</footer></body></html>\n')


def inventory(files):
    return [{"path": path, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            for path, raw in sorted(files.items())]


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def load_inputs(manifest, source_base):
    """Validate and read the exact bounded projection, without rendering."""
    manifest_check(manifest)
    projection = Projection(manifest, source_base)
    spec = load_json_bytes(projection.read("site.json", MAX_SPEC))
    docs = validate_spec(spec, manifest)
    documents = {path: decode_document(projection.read(path)) for path in sorted(docs)}
    return spec, documents, projection


def render_inputs(manifest, inputs):
    """Render already-validated inputs; do not reread staged source."""
    spec, documents, projection = inputs
    files = {"style.css": CSS.encode("utf-8")}
    check(len(files["style.css"]) <= MAX_ARTIFACT, "generated artifact exceeds total cap")
    total = len(files["style.css"])
    for page in spec["pages"]:
        raw = render_page(manifest, spec, page, documents).encode("utf-8")
        total += len(raw)
        check(total <= MAX_ARTIFACT, "generated artifact exceeds total cap")
        files[page_path(page["id"])] = raw
    input_inventory, output_inventory = inventory(projection.raw), inventory(files)
    receipt = {
        "schema_version": RECEIPT,
        "generator": "evesite-forge/k05-static/v1",
        "site_id": manifest["site_id"],
        "site_type": manifest["site_type"],
        "manifest_sha256": fingerprint(manifest),
        "projection_files": input_inventory,
        "projection_sha256": fingerprint(input_inventory),
        "artifact_files": output_inventory,
        "artifact_sha256": fingerprint(output_inventory),
        "source_pin_verified": False,
        "publication_approved": False,
        "deployed": False,
        "scope": "local-preview-only",
    }
    return files, receipt, projection.root


def prepare(manifest, source_base):
    return render_inputs(manifest, load_inputs(manifest, source_base))


def output_path(value, source_root):
    requested = Path(value)
    check(bool(requested.name) and portable_path(requested.name), "invalid output directory name")
    parent = local_directory(requested.parent)
    target = parent / requested.name
    check(not target.exists() and not target.is_symlink(), "output already exists")
    check(not target.is_relative_to(ROOT), "output must be outside source checkout")
    check(not any((p / ".git").exists() for p in (parent, *parent.parents)),
          "output must be outside Git working trees")
    check(not target.is_relative_to(source_root) and not source_root.is_relative_to(target),
          "source/output overlap forbidden")
    if os.name == "posix":
        info = parent.stat()
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0, "preview parent must be owner-only")
    return target


def write_preview(files, source_root, output):
    """Shared trusted-renderer output writer; create a fresh private preview only."""
    target = output_path(output, source_root)
    stage = Path(tempfile.mkdtemp(prefix=".esf-k05-", dir=target.parent))
    try:
        for name, raw in files.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(raw)
        check(not target.exists() and not target.is_symlink(), "output appeared during build")
        # Parent is controlled by the local operator; K07 adds deployment-side
        # transactional promotion and recovery. No production path is touched.
        stage.rename(target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return target


def build(manifest, source_base, output):
    """Create a new local preview in a private directory; never overwrite."""
    files, receipt, source_root = prepare(manifest, source_base)
    write_preview(files, source_root, output)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--source-base", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        receipt = build(load_json(args.manifest), args.source_base, args.output)
        print(json.dumps(receipt, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print(f"preview build rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
