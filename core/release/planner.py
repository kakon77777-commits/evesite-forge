"""K08 offline release planning and digest-bound approval.

No provider write API, shell execution, deployment, DNS change or automatic
authority. Policy and HMAC key are supplied by a trusted local operator.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import sys

from core.discovery.engine import repository
from core.forge import generator as g, pipeline as p
from core.manifest.contract import load_json, validate, portable_path
from core.registry.model import identity, timestamp

POLICY = "evesite-forge/release-policy/v1"
REQUEST = "evesite-forge/release-request/v1"
PLAN = "evesite-forge/release-plan/v1"
APPROVAL = "evesite-forge/local-plan-approval/v1"
MAX_TARGETS = 100
MAX_TTL = 86400
HASH = re.compile(r"[0-9a-f]{64}")


class ReleaseError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise ReleaseError(reason)


def shape(value, keys, where):
    check(isinstance(value, dict) and set(value) == set(keys.split()),
          f"{where}: missing or unknown fields")


def logical_id(value, where):
    return identity(value, where)


def sha(value, where):
    check(isinstance(value, str) and HASH.fullmatch(value), f"{where}: invalid SHA-256")
    return value


def instant(value):
    timestamp(value, "time")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_time(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_policy(policy):
    shape(policy, "schema_version policy_id targets", "policy")
    check(policy["schema_version"] == POLICY, "unsupported policy version")
    logical_id(policy["policy_id"], "policy_id")
    rows = policy["targets"]
    check(isinstance(rows, list) and 1 <= len(rows) <= MAX_TARGETS, "bounded targets required")
    ids, destinations = set(), set()
    targets = []
    for target in rows:
        shape(target, "target_id provider strategy environment mount_path scope destination allowed_site_ids", "target")
        tid = logical_id(target["target_id"], "target_id")
        check(tid not in ids, "duplicate target ID")
        ids.add(tid)
        provider, strategy, env, scope = (target[k] for k in ("provider", "strategy", "environment", "scope"))
        check(provider in ("github-pages", "cloudflare-pages", "local"), "unsupported provider")
        check(env in ("preview", "production"), "unsupported environment")
        mount = target["mount_path"]
        if strategy == "subpath":
            check(isinstance(mount, str) and portable_path(mount), "invalid mount path")
            check(scope == "shared-root", "subpath requires shared-root scope")
        else:
            check(mount is None, "mount only valid for subpath")
            check(scope == "dedicated-root", "non-subpath requires dedicated-root scope")
        destination = target["destination"]
        if provider == "github-pages":
            shape(destination, "repository", "GitHub Pages destination")
            destination = {"repository": repository(destination["repository"])}
            check(strategy in ("subpath", "subdomain", "domain"), "unsupported Pages strategy")
        elif provider == "cloudflare-pages":
            shape(destination, "account_ref project", "Cloudflare Pages destination")
            destination = {key: logical_id(destination[key], key) for key in ("account_ref", "project")}
            check(strategy in ("subpath", "subdomain", "domain"), "unsupported Pages strategy")
        else:
            shape(destination, "directory_id", "local destination")
            destination = {"directory_id": logical_id(destination["directory_id"], "directory_id")}
            check(strategy == "local" and env == "preview", "local target is preview only")
        allowed = target["allowed_site_ids"]
        check(isinstance(allowed, list) and 1 <= len(allowed) <= 500, "bounded site scope required")
        names = [logical_id(s, "allowed site") for s in allowed]
        check(len(names) == len(set(names)), "duplicate site scope")
        if scope == "dedicated-root":
            check(len(names) == 1, "dedicated target must bind exactly one site")
        # Providers in K08 have no proven independent physical environment
        # boundary. One destination per policy prevents ambiguous ownership.
        destkey = (provider, g.fingerprint(destination))
        check(destkey not in destinations, "duplicate provider destination")
        destinations.add(destkey)
        targets.append({**target, "destination": destination, "allowed_site_ids": sorted(names)})
    return {"schema_version": POLICY, "policy_id": policy["policy_id"],
            "targets": sorted(targets, key=lambda t: t["target_id"])}


def normalize_request(request):
    shape(request, "schema_version site_id target_id expected_generation build_id", "request")
    check(request["schema_version"] == REQUEST, "unsupported request version")
    logical_id(request["site_id"], "site_id")
    logical_id(request["target_id"], "target_id")
    check(type(request["expected_generation"]) is int and request["expected_generation"] > 0,
          "positive expected generation required")
    sha(request["build_id"], "build_id")
    return dict(request)


def adapter_plan(target):
    """Declarative steps only, never commands or remote requests."""
    provider = target["provider"]
    common = ["reverify-current-generation", "reverify-exact-artifact", "verify-release-authorization"]
    if provider == "github-pages":
        steps = common + ["verify-repository-and-pages-settings", "prepare-complete-pages-root",
                          "verify-environment-protection", "submit-pages-artifact", "collect-provider-receipt"]
    elif provider == "cloudflare-pages":
        steps = common + ["verify-account-project-and-environment", "prepare-complete-static-project",
                          "submit-pages-artifact", "collect-provider-receipt"]
    else:
        steps = common + ["resolve-private-directory-allowlist", "prepare-isolated-local-preview",
                          "record-local-preview-receipt"]
    blockers = ["provider-execution-disabled-k08"]
    if target["scope"] == "shared-root":
        blockers.append("complete-shared-root-composition-not-implemented")
    if target["environment"] == "preview" and provider != "local":
        blockers.append("provider-private-preview-access-unverified")
    if target["strategy"] == "domain":
        blockers.append("domain-binding-and-ownership-unverified")
    return {"provider": provider, "steps": steps, "blockers": sorted(blockers),
            "mode": "dry-run-only", "external_requests": 0}


def plan(store, manifest, policy, request):
    """Bind an explicit local policy to the current integrity-checked K07 build."""
    request = normalize_request(request)
    policy = normalize_policy(policy)
    check(not validate(manifest), "invalid manifest")
    sid = manifest["site_id"]
    check(sid == request["site_id"], "site identity mismatch")
    check(manifest["governance"]["policy_id"] == policy["policy_id"], "manifest policy mismatch")
    target = next((t for t in policy["targets"] if t["target_id"] == request["target_id"]), None)
    check(target is not None and sid in target["allowed_site_ids"], "site/target outside policy")
    desired = manifest["deployment"]
    for field in ("provider", "strategy", "target_id", "mount_path"):
        check(desired[field] == target[field], "manifest deployment target mismatch")
    check(manifest["release"]["request"] == "preview", "explicit preview build intent required")
    if target["environment"] == "production":
        check(manifest["classification"]["audience"] == "public", "production audience must be public")
        check(manifest["source"]["visibility"] != "unknown", "source visibility unknown")
        check(manifest["lifecycle"] not in ("retired", "archived", "unknown"), "lifecycle incompatible with release")
    current = store.current(sid)
    check(current is not None, "site has no preview build")
    check(current["generation"] == request["expected_generation"] and current["build_id"] == request["build_id"],
          "stale preview build or generation")
    receipt = current["receipt"]
    check(receipt["manifest_sha256"] == g.fingerprint(manifest), "manifest does not match built artifact")
    check(receipt["source_pin_verified"] is False and receipt["publication_approved"] is False
          and receipt["deployed"] is False, "unexpected preview authority")
    adapter = adapter_plan(target)
    blockers = adapter["blockers"] + ["source-pin-not-attested", "production-authority-not-attested"]
    body = {
        "schema_version": PLAN, "request": request, "policy_id": policy["policy_id"],
        "policy_sha256": g.fingerprint(policy), "target": target,
        "manifest_sha256": receipt["manifest_sha256"],
        "projection_sha256": receipt["projection_sha256"],
        "artifact_sha256": receipt["artifact_sha256"],
        "receipt_sha256": g.fingerprint(receipt),
        "artifact_files": receipt["artifact_files"], "adapter": adapter,
        "blockers": sorted(set(blockers)), "execution_authorized": False, "deployed": False,
    }
    return {**body, "plan_id": g.fingerprint(body)}


def plan_digest(plan_value):
    check(isinstance(plan_value, dict) and plan_value.get("schema_version") == PLAN, "invalid plan")
    value = dict(plan_value)
    pid = sha(value.pop("plan_id", None), "plan_id")
    check(g.fingerprint(value) == pid, "plan digest mismatch")
    check(value.get("execution_authorized") is False and value.get("deployed") is False, "unexpected plan authority")
    return pid


def key_check(key):
    check(isinstance(key, bytes) and 32 <= len(key) <= 128, "local approval key must be 32–128 bytes")
    return key


def load_key(path):
    """Operator-only file outside checkout. Windows ACL remains manual."""
    path = Path(path)
    parent = p.private_directory(path.parent)
    path = parent / path.name
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not g.is_link(path, info),
          "approval key must be an unlinked regular file")
    if os.name == "posix":
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0, "approval key must be owner-only")
    with path.open("rb") as stream:
        return key_check(stream.read(129))


def mac(body, key):
    return hmac.new(key_check(key), p.encode(body).encode("utf-8"), hashlib.sha256).hexdigest()


def approve(plan_value, *, expected_plan_id, key, actor_ref, ttl_seconds, now=None):
    """Record operator's local intent approval. Not a production grant."""
    pid = plan_digest(plan_value)
    check(pid == expected_plan_id, "plan changed; inspect before approving")
    logical_id(actor_ref, "actor_ref")
    check(type(ttl_seconds) is int and 1 <= ttl_seconds <= MAX_TTL, "approval TTL outside bounds")
    issued = instant(now or utc_now())
    body = {"schema_version": APPROVAL, "plan_id": pid, "actor_ref": actor_ref,
            "issued_at": canonical_time(issued),
            "expires_at": canonical_time(issued + timedelta(seconds=ttl_seconds)),
            "purpose": "dry-run-plan-review"}
    return {**body, "hmac_sha256": mac(body, key)}


def verify_approval(plan_value, approval, key, *, now=None):
    pid = plan_digest(plan_value)
    shape(approval, "schema_version plan_id actor_ref issued_at expires_at purpose hmac_sha256", "approval")
    check(approval["schema_version"] == APPROVAL and approval["purpose"] == "dry-run-plan-review",
          "invalid approval purpose or version")
    check(approval["plan_id"] == pid, "approval plan mismatch")
    logical_id(approval["actor_ref"], "actor_ref")
    signature = sha(approval["hmac_sha256"], "approval HMAC")
    body = {k: v for k, v in approval.items() if k != "hmac_sha256"}
    check(hmac.compare_digest(signature, mac(body, key)), "approval authentication failed")
    issued, expires, current = instant(body["issued_at"]), instant(body["expires_at"]), instant(now or utc_now())
    check(timedelta(0) < expires - issued <= timedelta(seconds=MAX_TTL), "invalid approval lifetime")
    check(issued <= current < expires, "approval expired or not yet valid")
    return True


def evaluate(plan_value, approval=None, key=None, *, now=None):
    pid = plan_digest(plan_value)
    approved = False
    status = "missing"
    if approval is not None:
        check(key is not None, "approval key required")
        approved = verify_approval(plan_value, approval, key, now=now)
        status = "local-plan-review-verified"
    blockers = list(plan_value["blockers"])
    if not approved:
        blockers.append("local-plan-approval-missing")
    return {"plan_id": pid, "approval_status": status, "local_plan_review_verified": approved,
            "execution_authorized": False, "deployed": False, "status": "hold",
            "blockers": sorted(set(blockers)), "external_requests": 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for action in ("plan", "approve", "check"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--store", required=True, type=Path)
        cmd.add_argument("--manifest", required=True, type=Path)
        cmd.add_argument("--policy", required=True, type=Path)
        cmd.add_argument("--request", required=True, type=Path)
        if action == "approve":
            cmd.add_argument("--expected-plan-id", required=True)
            cmd.add_argument("--key-file", required=True, type=Path)
            cmd.add_argument("--actor", required=True)
            cmd.add_argument("--ttl-seconds", type=int, required=True)
        if action == "check":
            cmd.add_argument("--approval", type=Path)
            cmd.add_argument("--key-file", type=Path)
    args = parser.parse_args(argv)
    try:
        with p.PreviewStore(args.store) as store:
            result = plan(store, load_json(args.manifest), load_json(args.policy), load_json(args.request))
            if args.command == "approve":
                result = approve(result, expected_plan_id=args.expected_plan_id, key=load_key(args.key_file),
                                 actor_ref=args.actor, ttl_seconds=args.ttl_seconds)
            elif args.command == "check":
                check((args.approval is None) == (args.key_file is None), "approval and key must be supplied together")
                result = evaluate(result, load_json(args.approval) if args.approval else None,
                                  load_key(args.key_file) if args.key_file else None)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, p.sqlite3.Error) as exc:
        print(f"release request rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
