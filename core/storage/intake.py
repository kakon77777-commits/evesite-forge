"""K04 verification of K03 reports before persistence.

Content consistency only: imported claims are not authenticated or authorized.
"""
from __future__ import annotations

from core.discovery.engine import REPORT, candidate_report, digest, evidence, repository
from core.registry.model import endpoint_url, identity, require, shape, timestamp

MAX_OBSERVATIONS = 500


def signal(value):
    shape(value, "state url", "signal")
    state, url = value["state"], value["url"]
    require(state in ("absent", "unsupported", "declared"), "signal", "invalid state")
    if state == "declared":
        require(endpoint_url(url)[0] == url, "signal", "URL not canonical")
    else:
        require(url is None, "signal", "non-declared URL must be null")
    return dict(value)


def github_facts(facts):
    shape(facts, "id repository visibility has_pages homepage pages_details", "github facts")
    rid = facts["id"]
    require(type(rid) is int and 0 < rid < 2**63, "github facts", "invalid repository ID")
    name = repository(facts["repository"])
    require(name == facts["repository"], "github facts", "repository not canonical")
    require(facts["visibility"] in ("public", "private", "internal", "unknown"), "github facts", "invalid visibility")
    require(facts["has_pages"] is None or type(facts["has_pages"]) is bool, "github facts", "invalid Pages flag")
    home = signal(facts["homepage"])
    pages = facts["pages_details"]
    shape(pages, "status html_url", "pages")
    status = pages["status"]
    require(status in ("observed", "unavailable", "not-returned", "not-requested"), "pages", "invalid status")
    html = signal(pages["html_url"])
    require(status == "not-requested" or facts["has_pages"] is True, "pages", "inconsistent flag")
    require(status == "observed" or html["state"] == "absent", "pages", "unexpected URL")
    signals = []
    if facts["has_pages"] is True:
        signals.append("github-pages-flag")
    if home["state"] != "absent":
        signals.append("repository-homepage-" + home["state"])
    if status == "observed":
        signals.append("github-pages-settings")
    return str(rid), ({"candidate_id": f"github-repo-{rid}", "repository": name,
                       "urls": sorted({u for u in (home["url"], html["url"]) if u is not None}),
                       "signals": sorted(signals)} if signals else None)


def verify_report(report):
    """Reconstruct report from verified content hashes and projected observations.

    Ignore caller-supplied registry matching hints after checking their shape.
    The stored report records source/coverage claims, never attestation.
    """
    shape(report, "schema_version source scope_id recorded_at coverage observations candidates url_collisions counts verified_live_sites verified_ownership grants_management_or_release_authority", "report")
    require(report["schema_version"] == REPORT, "report", "unsupported version")
    source = report["source"]
    require(source in ("github-api-read", "imported-github-metadata", "manual-url-intake"),
            "report", "unsupported source")
    scope = identity(report["scope_id"], "report.scope_id")
    at = timestamp(report["recorded_at"], "report.recorded_at")
    require(report["verified_live_sites"] is None and report["verified_ownership"] is None
            and report["grants_management_or_release_authority"] is False, "report", "authority or verification claims forbidden")
    cov = report["coverage"]
    if source == "manual-url-intake":
        shape(cov, "status basis visibility_completeness", "coverage")
        require(cov["status"] == "submitted-list-only" and cov["basis"] == "imported-claim", "coverage", "invalid intake coverage")
    else:
        shape(cov, "status basis repository_count visibility_completeness", "coverage")
        require(cov["status"] in ("exact-complete", "listing-exhausted", "capped", "partial", "imported-unknown"),
                "coverage", "invalid GitHub coverage")
        require(cov["basis"] == ("transport" if source == "github-api-read" else "imported-claim"),
                "coverage", "invalid basis")
    require(cov["visibility_completeness"] == "unknown", "coverage", "unsupported completeness")
    rows = report["observations"]
    require(isinstance(rows, list) and len(rows) <= MAX_OBSERVATIONS, "observations", "bounded array required")
    if source != "manual-url-intake":
        require(type(cov["repository_count"]) is int and cov["repository_count"] == len(rows),
                "coverage", "repository count mismatch")
    observations, candidates, subjects, names = [], [], set(), set()
    for row in rows:
        shape(row, "evidence_id kind recorded_at scope_id subject facts", "observation")
        require(row["recorded_at"] == at and row["scope_id"] == scope, "observation", "scope/time mismatch")
        facts = row["facts"]
        if source == "manual-url-intake":
            require(row["kind"] == "manual-endpoint-declaration", "observation", "wrong kind")
            shape(facts, "url", "manual facts")
            subject = facts["url"]
            require(endpoint_url(subject)[0] == subject, "manual facts", "URL not canonical")
            candidate = {"candidate_id": "url-" + digest(subject), "repository": None, "urls": [subject],
                         "signals": ["manual-endpoint-declaration"]}
        else:
            require(row["kind"] == "github-repository-metadata", "observation", "wrong kind")
            subject, candidate = github_facts(facts)
            require(facts["repository"] not in names, "observation", "duplicate repository name")
            names.add(facts["repository"])
        require(row["subject"] == subject and subject not in subjects, "observation", "duplicate or mismatched subject")
        subjects.add(subject)
        expected = evidence(row["kind"], at, scope, subject, facts)
        require(row == expected, "observation", "evidence digest mismatch")
        observations.append(expected)
        if candidate is not None:
            candidates.append({**candidate, "evidence_ids": [expected["evidence_id"]]})
    canonical = candidate_report(candidates, observations, source, at, scope, None, dict(cov))
    submitted = report["candidates"]
    require(isinstance(submitted, list) and len(submitted) <= MAX_OBSERVATIONS, "candidates", "bounded array required")
    by_id = {}
    for candidate in submitted:
        shape(candidate, "candidate_id repository urls signals evidence_ids matches status conflicting_url_claim", "candidate")
        cid = candidate["candidate_id"]
        require(isinstance(cid, str) and cid not in by_id, "candidate", "duplicate or invalid identity")
        matches = candidate["matches"]
        shape(matches, "source_site_ids endpoint_site_ids", "candidate.matches")
        for hints in matches.values():
            require(isinstance(hints, list) and len(hints) <= 10000, "candidate.matches", "invalid hints")
            for sid in hints:
                identity(sid, "candidate.matches")
            require(len(set(hints)) == len(hints), "candidate.matches", "duplicate hints")
        require(type(candidate["conflicting_url_claim"]) is bool, "candidate", "boolean required")
        by_id[cid] = {k: v for k, v in candidate.items() if k != "matches"}
    expected_by_id = {c["candidate_id"]: {k: v for k, v in c.items() if k != "matches"}
                      for c in canonical["candidates"]}
    require(by_id == expected_by_id, "candidate", "candidate derivation mismatch")
    require(report["url_collisions"] == canonical["url_collisions"], "report", "collision mismatch")
    require(isinstance(report["counts"], dict) and all(type(v) is int for v in report["counts"].values())
            and report["counts"] == canonical["counts"], "report", "count mismatch")
    # canonical contains empty matches; live hints are recomputed from current registry on query.
    return canonical
