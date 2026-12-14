"""K01 structural + semantic manifest validation, stdlib only.

Validation is a description check, never authorization, build or deployment.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "schemas/site-manifest.v1.schema.json"
MAX_BYTES = 2_000_000
VERSION = "evesite-forge/site-manifest/v1"
PORTABLE_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
BLOCKED = {"node_modules", "secrets", "credentials", "__pycache__"}


def load_json_bytes(raw: bytes):
    if len(raw) > MAX_BYTES:
        raise ValueError("JSON exceeds size limit")

    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError("duplicate JSON key")
            result[k] = v
        return result

    def reject_constant(_):
        raise ValueError("non-finite JSON constant")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject_constant)


def load_json(path: Path):
    with path.open("rb") as stream:
        return load_json_bytes(stream.read(MAX_BYTES + 1))


def structural_errors(data, schema, at="$"):
    """Evaluate the small Draft 2020-12 subset used by the bundled schema.

    Fail on unsupported schema keywords instead of silently skipping them.
    Not a general-purpose JSON Schema validator.
    """
    supported = {"$schema", "title", "description", "type", "const", "enum", "minLength",
                 "maxLength", "pattern", "required", "properties", "additionalProperties",
                 "maxItems", "uniqueItems", "items"}
    unsupported = set(schema) - supported
    if unsupported:
        raise ValueError(f"unsupported schema keywords: {sorted(unsupported)}")

    checks = {"object": lambda v: isinstance(v, dict),
              "array": lambda v: isinstance(v, list),
              "string": lambda v: isinstance(v, str),
              "boolean": lambda v: isinstance(v, bool),
              "null": lambda v: v is None}
    types = schema["type"]
    types = [types] if isinstance(types, str) else types
    if not any(checks[t](data) for t in types):
        return [f"{at}: wrong type"]
    errors = []
    if "const" in schema and data != schema["const"]:
        errors.append(f"{at}: unsupported version or constant")
    if "enum" in schema and data not in schema["enum"]:
        errors.append(f"{at}: not an allowed value")
    if isinstance(data, str):
        if any(ord(c) < 32 or 0x7F <= ord(c) <= 0x9F or 0xD800 <= ord(c) <= 0xDFFF for c in data):
            errors.append(f"{at}: control or surrogate character")
        if len(data) < schema.get("minLength", 0) or len(data) > schema.get("maxLength", MAX_BYTES):
            errors.append(f"{at}: invalid length")
        if "pattern" in schema and not re.search(schema["pattern"], data):
            errors.append(f"{at}: invalid format")
    elif isinstance(data, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in data:
                errors.append(f"{at}.{k}: required")
        if schema.get("additionalProperties") is False and set(data) - set(props):
            errors.append(f"{at}: unknown properties")
        for k in sorted(set(props) & set(data)):
            errors.extend(structural_errors(data[k], props[k], f"{at}.{k}"))
    elif isinstance(data, list):
        if len(data) > schema.get("maxItems", MAX_BYTES):
            return [f"{at}: too many items"]
        if "items" in schema:
            for i, item in enumerate(data):
                errors.extend(structural_errors(item, schema["items"], f"{at}[{i}]"))
        if schema.get("uniqueItems"):
            canonical = [json.dumps(x, sort_keys=True, ensure_ascii=True, separators=(",", ":")) for x in data]
            if len(set(canonical)) != len(canonical):
                errors.append(f"{at}: duplicate items")
    return errors


def portable_path(value: str, *, root: bool = False) -> bool:
    """Lexical portable path only. Builders must enforce realpath and no symlinks."""
    if root and value == ".":
        return True
    if not value or len(value) > 240:
        return False
    for part in value.split("/"):
        if not PORTABLE_SEGMENT.fullmatch(part) or part.endswith("."):
            return False
        if part.split(".")[0].lower() in RESERVED or part.lower() in BLOCKED:
            return False
    return True


def validate(manifest) -> list[str]:
    errors = structural_errors(manifest, load_json(SCHEMA_PATH))
    if errors:
        return errors
    source = manifest["source"]
    if not portable_path(source["root"], root=True):
        errors.append("$.source.root: unsafe portable source root")
    if source["kind"] == "git":
        if not source["repository"] or not source["revision"] or source["bundle_sha256"] is not None:
            errors.append("$.source: git requires repository and full revision, no bundle digest")
        if source["repository"] and source["repository"].split("/")[1].endswith(".git"):
            errors.append("$.source.repository: use canonical owner/name, not clone suffix")
    elif source["kind"] == "bundle":
        if not source["bundle_sha256"] or source["repository"] is not None or source["revision"] is not None:
            errors.append("$.source: bundle requires SHA-256, no repository or revision")

    projection = manifest["projection"]
    files = projection["files"]
    if (projection["mode"] == "none") != (len(files) == 0):
        errors.append("$.projection: none requires empty files; allowlist requires files")
    for i, file in enumerate(files):
        if not portable_path(file):
            errors.append(f"$.projection.files[{i}]: unsafe portable path")
    folded = [x.casefold() for x in files]
    if len(set(folded)) != len(folded):
        errors.append("$.projection.files: case-insensitive path collision")
    folded_set = set(folded)
    for file in folded:
        if any("/".join(file.split("/")[:i]) in folded_set for i in range(1, len(file.split("/")))):
            errors.append("$.projection.files: file/directory path collision")
            break

    dep = manifest["deployment"]
    provider, strategy, target, mount = (dep[k] for k in ("provider", "strategy", "target_id", "mount_path"))
    if provider == "none":
        if strategy != "none" or target is not None or mount is not None:
            errors.append("$.deployment: none requires no strategy, target or mount")
    else:
        if strategy == "none" or not target:
            errors.append("$.deployment: active provider requires strategy and logical target")
        if (provider == "local") != (strategy == "local"):
            errors.append("$.deployment: local provider and strategy must agree")
        if strategy == "subpath":
            if not mount or not portable_path(mount):
                errors.append("$.deployment.mount_path: subpath requires safe relative mount")
        elif mount is not None:
            errors.append("$.deployment.mount_path: only subpath has a mount")
        if provider in {"github-pages", "cloudflare-pages"} and manifest["classification"]["technology"] not in {"static", "spa", "pwa"}:
            errors.append("$.deployment: Pages adapter v1 describes static output only")

    request = manifest["release"]["request"]
    gov = manifest["governance"]
    if request != "none" and provider == "none":
        errors.append("$.release: requested release requires a deployment target")
    if request == "production":
        if manifest["classification"]["audience"] != "public":
            errors.append("$.release: K01 production intent is limited to public sites")
        if provider == "local":
            errors.append("$.release: local target cannot describe production")
        if projection["mode"] != "allowlist" or not gov["approval_ref"]:
            errors.append("$.release: production intent requires allowlist and approval reference")
        if source["visibility"] == "unknown":
            errors.append("$.release: source visibility unknown")
        if manifest["lifecycle"] in {"retired", "archived", "unknown"}:
            errors.append("$.release: lifecycle incompatible with production intent")
    if gov["auto_update_requested"] and (provider in {"none", "local"} or not gov["approval_ref"] or manifest["lifecycle"] not in {"operating", "maintenance"}):
        errors.append("$.governance: auto-update intent requires existing operating/maintenance site, target and approval reference")
    if "origin" in manifest and manifest["origin"]["registry_site_id"] != manifest["site_id"]:
        errors.append("$.origin: legacy site identity mismatch")
    return errors


def migrate_legacy(root: Path = ROOT) -> list[dict]:
    """Translate the exact K00 registry snapshot into inert manifest candidates."""
    baseline = load_json(root / "docs/K00/legacy-baseline.json")
    registry_path = root / "registry/site-group.json"
    with registry_path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    registry = load_json_bytes(raw)
    blob = hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()
    if blob != baseline["legacy_git_blobs"]["registry/site-group.json"]:
        raise ValueError("legacy registry drift: explicit migration review required")
    known = {s["id"]: s for s in baseline["reference_sites"]}
    seen = set()
    result = []
    for site in registry["sites"]:
        sid = site["id"]
        if sid in seen or sid not in known or site["path"] != known[sid]["route"] or site["type"] != "theory-interface" or site["status"] != "reference":
            raise ValueError("legacy record does not match K00 baseline")
        seen.add(sid)
        record = {
            "schema_version": VERSION,
            "site_id": sid,
            "title": site["title"],
            "site_type": "theory-interface",
            "classification": {"purpose": "research", "technology": "static", "audience": "public"},
            "lifecycle": "reference",
            "source": {"kind": "git", "visibility": "public", "repository": baseline["source"]["repository"],
                       "revision": baseline["source"]["commit"], "bundle_sha256": None, "root": f"examples/{sid}"},
            "projection": {"mode": "none", "files": []},
            "deployment": {"provider": "none", "strategy": "none", "target_id": None, "mount_path": None},
            "release": {"request": "none"},
            "governance": {"policy_id": "legacy-reference", "approval_ref": None, "auto_update_requested": False},
            "origin": {"kind": "legacy-registry", "registry_id": registry["id"], "registry_site_id": sid},
        }
        errors = validate(record)
        if errors:
            raise ValueError("; ".join(errors))
        result.append(record)
    if seen != set(known):
        raise ValueError("legacy registry incomplete")
    return sorted(result, key=lambda item: item["site_id"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    val = sub.add_parser("validate")
    val.add_argument("file", type=Path)
    sub.add_parser("migrate-legacy")
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            errors = validate(load_json(args.file))
            if errors:
                for error in errors:
                    print(error, file=sys.stderr)
                return 1
            print("VALID DESCRIPTION ONLY — no release or execution authorization")
        else:
            print(json.dumps(migrate_legacy(), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        # Do not print raw input, keys, or exception details that may contain private data.
        print(f"manifest rejected ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
