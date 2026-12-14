"""K03 read-only discovery: bounded GitHub metadata and manual endpoint intake.

Discovery is not identity resolution, site reachability, ownership or permission.
No arbitrary website requests, repository writes, cloning or deployment.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from core.manifest.contract import MAX_BYTES, load_json, load_json_bytes
from core.registry.model import (RegistryError, endpoint_url, hostname, identity, normalize,
                                 require, shape, timestamp)

SCOPE = "evesite-forge/github-discovery-scope/v1"
CAPTURE = "evesite-forge/github-discovery-capture/v1"
REPORT = "evesite-forge/discovery-report/v1"
URLS = "evesite-forge/url-discovery-intake/v1"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,98}[A-Za-z0-9])?")
MAX_REPOS = 500


class DiscoveryError(ValueError):
    pass


class ReadError(DiscoveryError):
    def __init__(self, status=None):
        self.status = status
        super().__init__("GitHub metadata read unavailable")


def repository(value):
    require(isinstance(value, str), "repository", "owner/name required")
    parts = value.split("/")
    require(len(parts) == 2 and OWNER.fullmatch(parts[0]) and NAME.fullmatch(parts[1])
            and not parts[1].endswith(".git"), "repository", "invalid GitHub owner/name")
    return value.lower()


def bounded_int(value, low, high, where):
    require(type(value) is int and low <= value <= high, where, "integer outside bounds")
    return value


def scope_check(scope):
    shape(scope, "schema_version scope_id mode owner owner_type repositories max_repositories page_size max_pages pages_details", "scope")
    require(scope["schema_version"] == SCOPE, "scope", "unsupported version")
    identity(scope["scope_id"], "scope.scope_id")
    require(scope["mode"] in ("exact", "owner"), "scope.mode", "invalid mode")
    limit = bounded_int(scope["max_repositories"], 1, MAX_REPOS, "scope.max_repositories")
    bounded_int(scope["page_size"], 1, 100, "scope.page_size")
    bounded_int(scope["max_pages"], 1, 20, "scope.max_pages")
    require(type(scope["pages_details"]) is bool, "scope.pages_details", "boolean required")
    repos = scope["repositories"]
    require(isinstance(repos, list) and len(repos) <= limit, "scope.repositories", "bounded array required")
    names = [repository(x) for x in repos]
    require(len(set(names)) == len(names), "scope.repositories", "duplicate repository")
    if scope["mode"] == "exact":
        require(bool(names) and scope["owner"] is None and scope["owner_type"] is None,
                "scope", "exact mode requires repositories only")
    else:
        require(not names and isinstance(scope["owner"], str) and OWNER.fullmatch(scope["owner"])
                and scope["owner_type"] in ("organization", "user"), "scope", "owner mode requires explicit owner and type")
    return {**scope, "repositories": sorted(names),
            "owner": scope["owner"].lower() if scope["owner"] else None}


def allowed(scope, full_name):
    name = repository(full_name)
    return name in scope["repositories"] if scope["mode"] == "exact" else name.split("/")[0] == scope["owner"]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def url_signal(value):
    if value is None or value == "":
        return {"state": "absent", "url": None}
    if not isinstance(value, str):
        raise DiscoveryError("URL metadata must be a string or null")
    try:
        url, _ = endpoint_url(value)
    except RegistryError:
        return {"state": "unsupported", "url": None}
    return {"state": "declared", "url": url}


def repo_metadata(raw):
    """Project API data to bounded facts; discard descriptions, credentials and other fields."""
    require(isinstance(raw, dict), "repository metadata", "object required")
    full_name = repository(raw.get("full_name"))
    rid = bounded_int(raw.get("id"), 1, 2**63 - 1, "repository.id")
    visibility = raw.get("visibility", "unknown")
    require(visibility in ("public", "private", "internal", "unknown"), "repository.visibility", "invalid value")
    pages = raw.get("has_pages")
    require(pages is None or type(pages) is bool, "repository.has_pages", "boolean or null required")
    return {"id": rid, "repository": full_name, "visibility": visibility,
            "has_pages": pages, "homepage": url_signal(raw.get("homepage"))}


def registry_index(registry):
    sources, endpoints = defaultdict(set), defaultdict(set)
    if registry is not None:
        canonical = normalize(registry)
        for record in canonical["sites"]:
            m = record["manifest"]
            if m["source"]["kind"] == "git":
                sources[m["source"]["repository"].lower()].add(m["site_id"])
        for record in canonical["endpoints"]:
            endpoints[record["url"]].add(record["site_id"])
    return sources, endpoints


def evidence(kind, observed_at, scope_id, subject, facts):
    value = {"kind": kind, "recorded_at": observed_at, "scope_id": scope_id,
             "subject": subject, "facts": facts}
    return {"evidence_id": digest(value), **value}


def candidate_report(candidates, observations, source, at, scope_id, registry, coverage):
    sources, endpoints = registry_index(registry)
    owners = defaultdict(set)
    for c in candidates:
        c["matches"] = {
            "source_site_ids": sorted(sources.get(c.get("repository"), set())),
            "endpoint_site_ids": sorted({sid for url in c["urls"] for sid in endpoints.get(url, set())}),
        }
        for url in c["urls"]:
            owners[url].add(c["candidate_id"])
    collisions = [{"url": url, "candidate_ids": sorted(ids)} for url, ids in sorted(owners.items()) if len(ids) > 1]
    conflict_ids = {cid for conflict in collisions for cid in conflict["candidate_ids"]}
    for c in candidates:
        c["status"] = "needs-review"
        c["conflicting_url_claim"] = c["candidate_id"] in conflict_ids
    return {
        "schema_version": REPORT, "source": source, "scope_id": scope_id, "recorded_at": at,
        "coverage": coverage, "observations": sorted(observations, key=lambda e: e["evidence_id"]),
        "candidates": sorted(candidates, key=lambda c: c["candidate_id"]),
        "url_collisions": collisions,
        "counts": {"observations": len(observations), "candidates": len(candidates),
                   "candidate_urls": len(owners), "url_collisions": len(collisions)},
        "verified_live_sites": None, "verified_ownership": None,
        "grants_management_or_release_authority": False,
    }


def import_capture(capture, registry=None, *, source="imported-github-metadata"):
    shape(capture, "schema_version scope recorded_at repositories pages coverage", "capture")
    require(capture["schema_version"] == CAPTURE, "capture", "unsupported version")
    scope = scope_check(capture["scope"])
    at = timestamp(capture["recorded_at"], "capture.recorded_at")
    coverage = capture["coverage"]
    require(coverage in ("exact-complete", "listing-exhausted", "capped", "partial", "imported-unknown"),
            "capture.coverage", "invalid coverage")
    rows = capture["repositories"]
    require(isinstance(rows, list) and len(rows) <= scope["max_repositories"], "capture.repositories", "repository cap exceeded")
    by_id, by_name = {}, {}
    for row in rows:
        m = repo_metadata(row)
        name, rid = m["repository"], m["id"]
        require(allowed(scope, name), "capture.repositories", "out-of-scope repository")
        require(name not in by_name or by_name[name] == rid, "capture.repositories", "name/ID conflict")
        require(rid not in by_id or by_id[rid] == m, "capture.repositories", "conflicting duplicate metadata")
        by_name[name] = rid
        by_id[rid] = m

    if coverage == "exact-complete":
        require(scope["mode"] == "exact" and set(by_name) == set(scope["repositories"]),
                "capture.coverage", "exact coverage not satisfied")
    if coverage == "listing-exhausted":
        require(scope["mode"] == "owner", "capture.coverage", "owner listing required")

    page_rows = capture["pages"]
    require(isinstance(page_rows, list) and len(page_rows) <= len(by_id), "capture.pages", "invalid Pages result count")
    page_map = {}
    for row in page_rows:
        shape(row, "repository status html_url", "capture.pages")
        name = repository(row["repository"])
        require(scope["pages_details"] and name in by_name and name not in page_map and
                by_id[by_name[name]]["has_pages"] is True, "capture.pages", "unexpected Pages record")
        state = row["status"]
        require(state in ("observed", "unavailable"), "capture.pages.status", "invalid status")
        require(state != "unavailable" or row["html_url"] is None, "capture.pages", "unavailable result has URL")
        page_map[name] = {"status": state, "html_url": url_signal(row["html_url"])}

    observations, candidates = [], []
    for rid, m in sorted(by_id.items()):
        name = m["repository"]
        page = page_map.get(name)
        if page is None:
            page = {"status": "not-returned" if scope["pages_details"] and m["has_pages"] is True else "not-requested",
                    "html_url": {"state": "absent", "url": None}}
        facts = {**m, "pages_details": page}
        ev = evidence("github-repository-metadata", at, scope["scope_id"], str(rid), facts)
        observations.append(ev)
        signals = []
        if m["has_pages"] is True:
            signals.append("github-pages-flag")
        if m["homepage"]["state"] != "absent":
            signals.append("repository-homepage-" + m["homepage"]["state"])
        if page["status"] == "observed":
            signals.append("github-pages-settings")
        if signals:
            urls = sorted({u for u in (m["homepage"]["url"], page["html_url"]["url"]) if u is not None})
            candidates.append({"candidate_id": f"github-repo-{rid}", "repository": name,
                               "urls": urls, "signals": sorted(signals), "evidence_ids": [ev["evidence_id"]]})
    # Imported completeness is a claim, not proof of all accessible/owned repositories.
    result = candidate_report(candidates, observations, source, at, scope["scope_id"], registry,
                              {"status": coverage, "basis": "transport" if source == "github-api-read" else "imported-claim",
                               "repository_count": len(by_id), "visibility_completeness": "unknown"})
    return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "redirect refused", headers, fp)


class GitHubReader:
    """Transport accepts only GitHub metadata routes; no user-supplied network destinations."""
    def __init__(self, token=None):
        self.token = token
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def get(self, path, params=None):
        require(re.fullmatch(r"/(?:repos/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+(?:/pages)?|(?:orgs|users)/[A-Za-z0-9-]+/repos)", path),
                "transport", "route outside metadata allowlist")
        params = params or {}
        require(set(params) <= {"type", "per_page", "page"}, "transport", "unsupported query")
        url = "https://api.github.com" + path + ("?" + urlencode(params) if params else "")
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "EveSite-Forge-K03",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        try:
            with self.opener.open(Request(url, headers=headers, method="GET"), timeout=15) as response:
                return load_json_bytes(response.read(MAX_BYTES + 1))
        except HTTPError as exc:
            exc.close()
            raise ReadError(exc.code) from None
        except (URLError, OSError, ValueError, RecursionError):
            raise ReadError() from None


def scan(scope, reader, registry=None, *, clock=None):
    """Read only explicitly scoped GitHub metadata, bounded by scope; never probe site URLs."""
    scope = scope_check(scope)
    rows, seen = [], {}
    coverage = "exact-complete" if scope["mode"] == "exact" else "capped"

    def add(raw):
        m = repo_metadata(raw)
        require(allowed(scope, m["repository"]), "scan", "response outside scope")
        if m["id"] in seen:
            require(seen[m["id"]] == m, "scan", "conflicting duplicate metadata")
            return True
        if len(rows) >= scope["max_repositories"]:
            return False
        seen[m["id"]] = m
        # Keep only fields needed by the capture contract.
        rows.append({"id": m["id"], "full_name": m["repository"], "visibility": m["visibility"],
                     "has_pages": m["has_pages"], "homepage": raw.get("homepage")})
        return True

    if scope["mode"] == "exact":
        for name in scope["repositories"]:
            try:
                raw = reader.get("/repos/" + name)
            except ReadError:
                coverage = "partial"
                break  # Fail boundedly; no retries or discovery expansion.
            require(repo_metadata(raw)["repository"] == name, "scan", "repository response identity mismatch")
            add(raw)
    else:
        owner_kind = "orgs" if scope["owner_type"] == "organization" else "users"
        for page in range(1, scope["max_pages"] + 1):
            try:
                batch = reader.get(f"/{owner_kind}/{scope['owner']}/repos",
                                   {"type": "all" if owner_kind == "orgs" else "owner",
                                    "per_page": scope["page_size"], "page": page})
            except ReadError:
                coverage = "partial"
                break
            require(isinstance(batch, list) and len(batch) <= scope["page_size"], "scan", "unexpected page shape")
            truncated = False
            for raw in batch:
                if not add(raw):
                    truncated = True
                    break
            if truncated:
                break
            if len(batch) < scope["page_size"]:
                coverage = "listing-exhausted"
                break
            if len(rows) >= scope["max_repositories"]:
                break

    pages = []
    if scope["pages_details"]:
        for row in rows:
            if row["has_pages"] is not True:
                continue
            name = row["full_name"]
            try:
                metadata = reader.get("/repos/" + name + "/pages")
            except ReadError:
                pages.append({"repository": name, "status": "unavailable", "html_url": None})
                continue
            require(isinstance(metadata, dict), "scan.pages", "unexpected Pages response")
            pages.append({"repository": name, "status": "observed", "html_url": metadata.get("html_url")})
    at = clock() if clock is not None else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return import_capture({"schema_version": CAPTURE, "scope": scope, "recorded_at": at,
                           "repositories": rows, "pages": pages, "coverage": coverage},
                          registry, source="github-api-read")


def import_urls(intake, registry=None):
    shape(intake, "schema_version scope_id recorded_at allowed_hostnames urls", "url-intake")
    require(intake["schema_version"] == URLS, "url-intake", "unsupported version")
    sid = identity(intake["scope_id"], "url-intake.scope_id")
    at = timestamp(intake["recorded_at"], "url-intake.recorded_at")
    hosts, urls = intake["allowed_hostnames"], intake["urls"]
    require(isinstance(hosts, list) and 0 < len(hosts) <= MAX_REPOS, "url-intake.hosts", "bounded nonempty array required")
    allowed_hosts = {hostname(x) for x in hosts}
    require(isinstance(urls, list) and len(urls) <= MAX_REPOS, "url-intake.urls", "bounded array required")
    unique = set()
    for raw in urls:
        url, host = endpoint_url(raw)
        require(host in allowed_hosts, "url-intake", "hostname outside explicit scope")
        unique.add(url)
    observations, candidates = [], []
    for url in sorted(unique):
        ev = evidence("manual-endpoint-declaration", at, sid, url, {"url": url})
        observations.append(ev)
        candidates.append({"candidate_id": "url-" + digest(url), "repository": None, "urls": [url],
                           "signals": ["manual-endpoint-declaration"], "evidence_ids": [ev["evidence_id"]]})
    return candidate_report(candidates, observations, "manual-url-intake", at, sid, registry,
                            {"status": "submitted-list-only", "basis": "imported-claim",
                             "visibility_completeness": "unknown"})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("import-github", "import-urls", "scan-github"):
        cmd = sub.add_parser(name)
        cmd.add_argument("file", type=Path)
        cmd.add_argument("--registry", type=Path)
        if name == "scan-github":
            cmd.add_argument("--authenticated", action="store_true", help="read GITHUB_TOKEN from environment")
    args = parser.parse_args(argv)
    try:
        data = load_json(args.file)
        registry = load_json(args.registry) if args.registry else None
        if args.command == "import-github":
            report = import_capture(data, registry)
        elif args.command == "import-urls":
            report = import_urls(data, registry)
        else:
            token = os.environ.get("GITHUB_TOKEN") if args.authenticated else None
            if args.authenticated and not token:
                raise DiscoveryError("authenticated scan requires GITHUB_TOKEN")
            report = scan(data, GitHubReader(token), registry)
        print(json.dumps(report, sort_keys=True, ensure_ascii=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        # Private metadata or tokens must not appear in diagnostic logs.
        print(f"discovery rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
