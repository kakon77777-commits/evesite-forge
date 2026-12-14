"""K02: offline registry snapshot, referential integrity and dimensioned counts.

No network, mutation of registry files, authorization, or deployment.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import ipaddress
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from core.manifest.contract import load_json, migrate_legacy, validate as validate_manifest

VERSION = "evesite-forge/site-registry/v1"
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
MAX_RECORDS = 10000


class RegistryError(ValueError):
    pass


def require(ok, where, reason):
    if not ok:
        raise RegistryError(f"{where}: {reason}")


def shape(record, keys, where):
    require(isinstance(record, dict), where, "object required")
    require(set(record) == set(keys.split()), where, "missing or unknown fields")


def sequence(value, where):
    require(isinstance(value, list) and len(value) <= MAX_RECORDS, where, "bounded array required")
    return value


def identity(value, where):
    require(isinstance(value, str) and ID.fullmatch(value), where, "invalid logical ID")
    return value


def choice(value, allowed, where):
    require(isinstance(value, str) and value in allowed, where, "invalid enum")
    return value


def timestamp(value, where):
    require(isinstance(value, str) and UTC.fullmatch(value), where, "UTC timestamp required")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise RegistryError(f"{where}: invalid UTC timestamp") from None
    return value


def hostname(value):
    """Canonical ASCII DNS hostname, not a registrable-domain classifier."""
    require(isinstance(value, str) and value.isascii(), "hostname", "ASCII DNS name required")
    name = value.lower().removesuffix(".")
    require(0 < len(name) <= 253 and "." in name and all(LABEL.fullmatch(x) for x in name.split(".")),
            "hostname", "invalid DNS name")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        pass
    else:
        raise RegistryError("hostname: IP literals outside K02 scope")
    require(not name.split(".")[-1].isdigit(), "hostname", "numeric final label not supported")
    return name


def endpoint_url(value):
    """Conservative HTTP(S) endpoint identity, not URL fetch or reachability."""
    require(isinstance(value, str) and 0 < len(value) <= 2048 and value.isascii()
            and not any(ord(c) <= 32 or ord(c) >= 127 for c in value),
            "endpoint", "bounded printable ASCII URL required")
    require(not any(c in value for c in "\\%?#"), "endpoint", "ambiguous or unsupported URL characters")
    try:
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        require(scheme in {"http", "https"} and bool(parts.netloc), "endpoint", "HTTP(S) URL required")
        require(re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?", parts.netloc),
                "endpoint", "credentials, IPv6 or invalid authority")
        host = hostname(parts.hostname)
        port = parts.port
    except (ValueError, TypeError) as exc:
        if isinstance(exc, RegistryError):
            raise
        raise RegistryError("endpoint: invalid URL authority") from None
    require(port is None or 1 <= port <= 65535, "endpoint", "invalid port")
    default = 443 if scheme == "https" else 80
    path = parts.path or "/"
    require(path.startswith("/") and "//" not in path, "endpoint", "invalid path")
    segments = path[1:].removesuffix("/").split("/") if path != "/" else []
    require(all(SEGMENT.fullmatch(x) and x not in {".", ".."} for x in segments),
            "endpoint", "ambiguous or unsupported path segment")
    return f"{scheme}://{host}{':' + str(port) if port not in {None, default} else ''}{path}", host


def site_links(value, sites, where, *, empty=False):
    values = sequence(value, where)
    require(empty or bool(values), where, "at least one site required")
    found = set()
    for sid in values:
        identity(sid, where)
        require(sid in sites and sid not in found, where, "unknown or duplicate site link")
        found.add(sid)
    return sorted(found)


def unique_add(table, key, value, where):
    require(key not in table, where, "duplicate identity or collision")
    table[key] = value


def normalize(snapshot):
    """Validate entire snapshot atomically and return a new canonical snapshot."""
    shape(snapshot, "schema_version as_of provenance sites endpoints domains deployments", "$")
    require(snapshot["schema_version"] == VERSION, "$.schema_version", "unsupported registry version")
    timestamp(snapshot["as_of"], "$.as_of")
    provenance = snapshot["provenance"]
    shape(provenance, "kind reference", "$.provenance")
    choice(provenance["kind"], {"synthetic", "manual", "legacy", "imported"}, "$.provenance.kind")
    identity(provenance["reference"], "$.provenance.reference")

    sites, names = {}, {}
    for i, record in enumerate(sequence(snapshot["sites"], "$.sites")):
        at = f"$.sites[{i}]"
        shape(record, "manifest aliases", at)
        require(not validate_manifest(record["manifest"]), at + ".manifest", "invalid K01 manifest")
        # Round-trip creates independent data and keeps the input unchanged.
        manifest = json.loads(json.dumps(record["manifest"], ensure_ascii=True))
        sid = manifest["site_id"]
        unique_add(names, sid, sid, at + ".site_id")
        aliases = []
        for alias in sequence(record["aliases"], at + ".aliases"):
            identity(alias, at + ".aliases")
            unique_add(names, alias, sid, at + ".aliases")
            aliases.append(alias)
        sites[sid] = {"manifest": manifest, "aliases": sorted(aliases)}

    deployments, slots = {}, {}
    for i, record in enumerate(sequence(snapshot["deployments"], "$.deployments")):
        at = f"$.deployments[{i}]"
        shape(record, "deployment_id provider target_id environment site_ids", at)
        did = identity(record["deployment_id"], at + ".deployment_id")
        provider = choice(record["provider"], {"github-pages", "cloudflare-pages", "container", "local", "other"}, at + ".provider")
        target = identity(record["target_id"], at + ".target_id")
        env = choice(record["environment"], {"development", "testing", "preview", "production"}, at + ".environment")
        require(provider != "local" or env != "production", at, "local production not supported")
        links = site_links(record["site_ids"], sites, at + ".site_ids")
        unique_add(slots, (provider, target, env), did, at + ".slot")
        unique_add(deployments, did, {**record, "site_ids": links}, at + ".deployment_id")

    domains = {}
    for i, record in enumerate(sequence(snapshot["domains"], "$.domains")):
        at = f"$.domains[{i}]"
        shape(record, "domain_name site_ids", at)
        name = hostname(record["domain_name"])
        links = site_links(record["site_ids"], sites, at + ".site_ids", empty=True)
        unique_add(domains, name, {"domain_name": name, "site_ids": links}, at)

    endpoints, canonicals = {}, set()
    for i, record in enumerate(sequence(snapshot["endpoints"], "$.endpoints")):
        at = f"$.endpoints[{i}]"
        shape(record, "url site_id kind audience deployment_id", at)
        url, _ = endpoint_url(record["url"])
        sid = identity(record["site_id"], at + ".site_id")
        require(sid in sites, at + ".site_id", "unknown site")
        kind = choice(record["kind"], {"canonical", "alias", "preview", "service"}, at + ".kind")
        audience = choice(record["audience"], {"public", "internal", "restricted", "private", "unknown"}, at + ".audience")
        did = record["deployment_id"]
        if did is not None:
            identity(did, at + ".deployment_id")
            require(did in deployments and sid in deployments[did]["site_ids"], at, "deployment not linked to site")
        if kind == "canonical":
            require(sid not in canonicals, at, "multiple canonical endpoints for site")
            canonicals.add(sid)
        unique_add(endpoints, url, {"url": url, "site_id": sid, "kind": kind,
                                    "audience": audience, "deployment_id": did}, at)

    return {
        "schema_version": VERSION, "as_of": snapshot["as_of"], "provenance": dict(provenance),
        "sites": [sites[k] for k in sorted(sites)],
        "endpoints": [endpoints[k] for k in sorted(endpoints)],
        "domains": [domains[k] for k in sorted(domains)],
        "deployments": [deployments[k] for k in sorted(deployments)],
    }


def resolve(snapshot, name):
    canonical = normalize(snapshot)
    identity(name, "site lookup")
    for record in canonical["sites"]:
        if name == record["manifest"]["site_id"] or name in record["aliases"]:
            return record["manifest"]["site_id"]
    raise RegistryError("site lookup: unknown identity")


def statistics(snapshot):
    canonical = normalize(snapshot)
    manifests = [r["manifest"] for r in canonical["sites"]]
    endpoints = canonical["endpoints"]
    repos = {m["source"]["repository"].lower() for m in manifests if m["source"]["kind"] == "git"}
    revisions = {(m["source"]["repository"].lower(), m["source"]["revision"]) for m in manifests if m["source"]["kind"] == "git"}
    bundles = {m["source"]["bundle_sha256"] for m in manifests if m["source"]["kind"] == "bundle"}
    hosts = {endpoint_url(e["url"])[1] for e in endpoints}
    by = lambda values: dict(sorted(Counter(values).items()))
    return {
        "schema_version": "evesite-forge/site-registry-statistics/v1",
        "as_of": canonical["as_of"], "provenance": canonical["provenance"],
        "scope": "registered snapshot only; declared records, not verified live inventory",
        "counts": {
            "websites": len(manifests), "endpoints": len(endpoints), "hostnames": len(hosts),
            "registered_domains": len(canonical["domains"]), "repositories": len(repos),
            "deployment_instances": len(canonical["deployments"]),
            "git_revisions": len(revisions), "source_bundles": len(bundles),
            "site_aliases": sum(len(r["aliases"]) for r in canonical["sites"]),
            "deployment_site_links": sum(len(r["site_ids"]) for r in canonical["deployments"]),
            "domain_site_links": sum(len(r["site_ids"]) for r in canonical["domains"]),
        },
        "by": {
            "site_type": by(m["site_type"] for m in manifests),
            "purpose": by(m["classification"]["purpose"] for m in manifests),
            "technology": by(m["classification"]["technology"] for m in manifests),
            "audience_declared": by(m["classification"]["audience"] for m in manifests),
            "lifecycle_declared": by(m["lifecycle"] for m in manifests),
            "endpoint_audience_declared": by(e["audience"] for e in endpoints),
            "deployment_environment_declared": by(d["environment"] for d in canonical["deployments"]),
        },
        "verified_live_websites": None, "verified_production_deployments": None,
        "inventory_completeness": "unknown",
    }


def legacy_snapshot(as_of, root=None):
    manifests = migrate_legacy() if root is None else migrate_legacy(root)
    # No inferred endpoints, domain ownership or production deployment.
    return normalize({"schema_version": VERSION, "as_of": as_of,
                      "provenance": {"kind": "legacy", "reference": "k00-legacy-baseline"},
                      "sites": [{"manifest": m, "aliases": []} for m in manifests],
                      "endpoints": [], "domains": [], "deployments": []})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "normalize", "stats"):
        cmd = sub.add_parser(name)
        cmd.add_argument("file", type=Path)
    cmd = sub.add_parser("resolve")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("site_id")
    legacy = sub.add_parser("migrate-legacy")
    legacy.add_argument("--as-of", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "migrate-legacy":
            output = legacy_snapshot(args.as_of)
        else:
            snapshot = load_json(args.file)
            if args.command == "validate":
                normalize(snapshot)
                print("VALID REGISTRY DESCRIPTION ONLY — no verified live inventory or authorization")
                return 0
            if args.command == "resolve":
                output = {"site_id": resolve(snapshot, args.site_id)}
            else:
                output = normalize(snapshot) if args.command == "normalize" else statistics(snapshot)
        print(json.dumps(output, ensure_ascii=True, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        print(f"registry rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
