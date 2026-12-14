"""K09 private release history, unattested provider receipts, and rollback rehearsal.

All real deployment state is unknown. No remote requests, provider execution,
publication, or production pointer writes. Local rehearsal pointers only.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import sys

from core.forge import generator as g, pipeline as p
from core.manifest.contract import load_json
from core.registry.model import endpoint_url
from core.release import planner as r
from core.storage.ledger import db_path

APP_ID = 0x45534639
VERSION = 1
RELEASE = "evesite-forge/release-record/v1"
CLAIM = "evesite-forge/provider-receipt-claim/v1"
ROLLBACK = "evesite-forge/rollback-rehearsal-plan/v1"
PROVIDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
MAX_PAGE = 500

DDL = (
    """CREATE TABLE releases(
        seq INTEGER PRIMARY KEY, release_id TEXT NOT NULL UNIQUE,
        channel_id TEXT NOT NULL, version INTEGER NOT NULL,
        site_id TEXT NOT NULL, plan_id TEXT NOT NULL UNIQUE,
        recorded_at TEXT NOT NULL, actor_ref TEXT NOT NULL, body TEXT NOT NULL,
        UNIQUE(channel_id,version))""",
    """CREATE TABLE provider_attempts(
        attempt_id TEXT PRIMARY KEY,
        release_id TEXT NOT NULL REFERENCES releases(release_id))""",
    """CREATE TABLE claims(
        seq INTEGER PRIMARY KEY, receipt_id TEXT NOT NULL UNIQUE,
        attempt_id TEXT NOT NULL REFERENCES provider_attempts(attempt_id),
        release_id TEXT NOT NULL REFERENCES releases(release_id),
        observed_at TEXT NOT NULL, body TEXT NOT NULL,
        UNIQUE(attempt_id,observed_at))""",
    """CREATE TABLE rehearsal_events(
        channel_id TEXT NOT NULL, generation INTEGER NOT NULL,
        release_id TEXT NOT NULL REFERENCES releases(release_id),
        previous_release_id TEXT REFERENCES releases(release_id),
        kind TEXT NOT NULL CHECK(kind IN ('release-rehearsal','rollback-rehearsal')),
        actor_ref TEXT NOT NULL, recorded_at TEXT NOT NULL, rollback_plan_id TEXT,
        PRIMARY KEY(channel_id,generation))""",
    """CREATE TABLE rehearsal_heads(
        channel_id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
        release_id TEXT NOT NULL REFERENCES releases(release_id),
        FOREIGN KEY(channel_id,generation) REFERENCES rehearsal_events(channel_id,generation))""",
)


class LedgerError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise LedgerError(reason)


def bound(limit, offset):
    check(type(limit) is int and 1 <= limit <= MAX_PAGE, "query limit outside bounds")
    check(type(offset) is int and 0 <= offset <= 2**63 - 1, "invalid offset")


def channel_identity(plan):
    target = plan["target"]
    # Bind destination and environment, not just a user-editable target name.
    return g.fingerprint({"site_id": plan["request"]["site_id"],
                          "target": {key: target[key] for key in
                                     ("target_id", "provider", "strategy", "environment",
                                      "scope", "mount_path", "destination")}})


def release_identity(plan):
    return g.fingerprint({"schema_version": RELEASE, "plan_id": r.plan_digest(plan)})


def at(value=None):
    value = value if value is not None else r.utc_now()
    r.instant(value)
    return value


def exact_generation(previews, plan, *, current=False):
    request = plan["request"]
    item = (previews.current(request["site_id"]) if current else
            previews.get_generation(request["site_id"], request["expected_generation"]))
    check(item is not None and item["generation"] == request["expected_generation"]
          and item["build_id"] == request["build_id"], "preview version changed or unavailable")
    receipt = item["receipt"]
    check(g.fingerprint(receipt) == plan["receipt_sha256"]
          and receipt["artifact_sha256"] == plan["artifact_sha256"]
          and receipt["artifact_files"] == plan["artifact_files"]
          and receipt["manifest_sha256"] == plan["manifest_sha256"]
          and receipt["projection_sha256"] == plan["projection_sha256"],
          "historical artifact does not match release plan")
    return item


def policy_matches(policy, plan):
    normalized = r.normalize_policy(policy)
    check(g.fingerprint(normalized) == plan["policy_sha256"], "release policy changed; new review required")
    target = next((t for t in normalized["targets"] if t["target_id"] == plan["request"]["target_id"]), None)
    check(target == plan["target"] and plan["request"]["site_id"] in target["allowed_site_ids"],
          "target outside current policy")
    return normalized


class ReleaseLedger:
    def __init__(self, path, *, create=False):
        path = db_path(path, create=create)
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                if version == 0 and app == 0:
                    check(create, "release ledger not initialized")
                    check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                          "foreign database")
                    for statement in DDL:
                        self.db.execute(statement)
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={VERSION}")
                else:
                    check(app == APP_ID and version == VERSION, "unsupported release database")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def transaction(self, *, write=True):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _release(self, release_id):
        r.sha(release_id, "release_id")
        row = self.db.execute("SELECT * FROM releases WHERE release_id=?", (release_id,)).fetchone()
        check(row is not None, "unknown release")
        plan = json.loads(row["body"])
        check(r.plan_digest(plan) == row["plan_id"] and release_identity(plan) == release_id
              and channel_identity(plan) == row["channel_id"] and plan["request"]["site_id"] == row["site_id"],
              "release record integrity mismatch")
        return {"schema_version": RELEASE, "release_id": release_id, "channel_id": row["channel_id"],
                "version": row["version"], "site_id": row["site_id"], "recorded_at": row["recorded_at"],
                "actor_ref": row["actor_ref"], "plan": plan, "status": "planned-hold",
                "verified_deployed": None, "execution_authorized": False}

    def get_release(self, release_id):
        return self._release(release_id)

    def register(self, previews, manifest, policy, request, *, actor_ref, recorded_at=None):
        """Regenerate the plan from the verified current K07 build; never trust imported plans."""
        actor_ref = r.logical_id(actor_ref, "actor_ref")
        recorded_at = at(recorded_at)
        plan = r.plan(previews, manifest, policy, request)
        rid, channel, body = release_identity(plan), channel_identity(plan), p.encode(plan)
        with self.transaction():
            row = self.db.execute("SELECT body FROM releases WHERE release_id=?", (rid,)).fetchone()
            if row is not None:
                check(row["body"] == body, "release digest collision")
                return {**self._release(rid), "created": False}
            last = self.db.execute("SELECT COALESCE(MAX(version),0) FROM releases WHERE channel_id=?",
                                   (channel,)).fetchone()[0]
            self.db.execute("""INSERT INTO releases(release_id,channel_id,version,site_id,plan_id,recorded_at,actor_ref,body)
                VALUES (?,?,?,?,?,?,?,?)""", (rid, channel, last + 1, request["site_id"], plan["plan_id"],
                                               recorded_at, actor_ref, body))
            return {**self._release(rid), "created": True}

    def list_releases(self, *, site_id=None, channel_id=None, limit=100, offset=0):
        bound(limit, offset)
        where, args = [], []
        if site_id is not None:
            where.append("site_id=?")
            args.append(r.logical_id(site_id, "site_id"))
        if channel_id is not None:
            where.append("channel_id=?")
            args.append(r.sha(channel_id, "channel_id"))
        sql = "SELECT release_id FROM releases" + (" WHERE " + " AND ".join(where) if where else "")
        with self.transaction(write=False):
            rows = self.db.execute(sql + " ORDER BY seq DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
            return [self._release(row["release_id"]) for row in rows]

    def _claim(self, value):
        r.shape(value, "schema_version release_id plan_id site_id target_id provider provider_deployment_id artifact_sha256 outcome observed_at endpoint", "receipt claim")
        check(value["schema_version"] == CLAIM, "unsupported receipt claim")
        record = self._release(value["release_id"])
        plan, req = record["plan"], record["plan"]["request"]
        target = plan["target"]
        check(target["provider"] in ("github-pages", "cloudflare-pages"), "external receipt requires external provider")
        check(value["provider"] == target["provider"] and value["site_id"] == req["site_id"]
              and value["target_id"] == req["target_id"] and value["plan_id"] == plan["plan_id"]
              and value["artifact_sha256"] == plan["artifact_sha256"], "receipt release binding mismatch")
        dep = value["provider_deployment_id"]
        check(isinstance(dep, str) and PROVIDER_ID.fullmatch(dep), "invalid provider deployment ID")
        check(value["outcome"] in ("pending", "succeeded", "failed", "cancelled", "unknown"),
              "unsupported receipt outcome")
        r.instant(value["observed_at"])
        endpoint = value["endpoint"]
        if endpoint is not None:
            endpoint, _ = endpoint_url(endpoint)
        canonical = {**value, "endpoint": endpoint}
        attempt = g.fingerprint({"provider": target["provider"], "destination": target["destination"],
                                 "provider_deployment_id": dep})
        return canonical, attempt

    def import_receipt(self, value):
        """Import a bounded claim, not an authenticated or verified provider response."""
        with self.transaction():
            claim, attempt = self._claim(value)
            receipt_id, body = g.fingerprint(claim), p.encode(claim)
            prior = self.db.execute("SELECT body FROM claims WHERE receipt_id=?", (receipt_id,)).fetchone()
            if prior is not None:
                check(prior["body"] == body, "receipt digest collision")
                created = False
            else:
                owner = self.db.execute("SELECT release_id FROM provider_attempts WHERE attempt_id=?", (attempt,)).fetchone()
                check(owner is None or owner["release_id"] == claim["release_id"],
                      "provider deployment ID already bound to another release")
                conflict = self.db.execute("SELECT receipt_id FROM claims WHERE attempt_id=? AND observed_at=?",
                                           (attempt, claim["observed_at"])).fetchone()
                check(conflict is None, "conflicting receipt observation")
                if owner is None:
                    self.db.execute("INSERT INTO provider_attempts VALUES (?,?)", (attempt, claim["release_id"]))
                self.db.execute("""INSERT INTO claims(receipt_id,attempt_id,release_id,observed_at,body)
                    VALUES (?,?,?,?,?)""", (receipt_id, attempt, claim["release_id"], claim["observed_at"], body))
                created = True
            return {"receipt_id": receipt_id, "attempt_id": attempt, "created": created,
                    "trust": "unattested-provider-claim", "verified_deployed": None,
                    "changes_production_pointer": False}

    def list_receipts(self, release_id, *, limit=100, offset=0):
        bound(limit, offset)
        with self.transaction(write=False):
            self._release(release_id)
            rows = self.db.execute("""SELECT * FROM claims WHERE release_id=?
                ORDER BY observed_at DESC,seq DESC LIMIT ? OFFSET ?""", (release_id, limit, offset)).fetchall()
            result = []
            for row in rows:
                value, attempt = self._claim(json.loads(row["body"]))
                check(g.fingerprint(value) == row["receipt_id"] and attempt == row["attempt_id"],
                      "receipt record integrity mismatch")
                result.append({"receipt_id": row["receipt_id"], "attempt_id": attempt, "claim": value,
                               "trust": "unattested-provider-claim", "verified_deployed": None})
            return result

    def _head(self, channel):
        r.sha(channel, "channel_id")
        row = self.db.execute("SELECT * FROM rehearsal_heads WHERE channel_id=?", (channel,)).fetchone()
        if row is not None:
            event = self.db.execute("""SELECT release_id FROM rehearsal_events WHERE channel_id=? AND generation=?""",
                                    (channel, row["generation"])).fetchone()
            check(event is not None and event["release_id"] == row["release_id"], "rehearsal head integrity mismatch")
        return dict(row) if row is not None else None

    def status(self, channel_id):
        with self.transaction(write=False):
            head = self._head(channel_id)
            return {"channel_id": channel_id, "rehearsal_head": head,
                    "verified_production_release": None, "verified_live": None,
                    "execution_authorized": False, "external_requests": 0}

    def rehearsal_history(self, channel_id, *, limit=100, offset=0):
        bound(limit, offset)
        r.sha(channel_id, "channel_id")
        return [dict(row) for row in self.db.execute("""SELECT * FROM rehearsal_events WHERE channel_id=?
            ORDER BY generation DESC LIMIT ? OFFSET ?""", (channel_id, limit, offset))]

    def _check_head(self, channel, expected):
        check(type(expected) is int and expected >= 0, "invalid expected rehearsal generation")
        head = self._head(channel)
        check((head["generation"] if head else 0) == expected, "stale rehearsal generation")
        return head

    def _event(self, record, head, kind, actor_ref, recorded_at, rollback_plan_id=None):
        channel, rid = record["channel_id"], record["release_id"]
        previous = head["release_id"] if head else None
        generation = head["generation"] + 1 if head else 1
        check(recorded_at >= record["recorded_at"], "event predates release registration")
        if head is not None:
            last = self.db.execute("SELECT recorded_at FROM rehearsal_events WHERE channel_id=? AND generation=?",
                                   (channel, head["generation"])).fetchone()[0]
            check(recorded_at >= last, "event time regression")
        self.db.execute("INSERT INTO rehearsal_events VALUES (?,?,?,?,?,?,?,?)",
                        (channel, generation, rid, previous, kind, actor_ref, recorded_at, rollback_plan_id))
        self.db.execute("""INSERT INTO rehearsal_heads VALUES (?,?,?) ON CONFLICT(channel_id)
            DO UPDATE SET generation=excluded.generation, release_id=excluded.release_id""", (channel, generation, rid))
        return {"channel_id": channel, "generation": generation, "release_id": rid,
                "previous_release_id": previous, "kind": kind, "rollback_plan_id": rollback_plan_id,
                "rehearsal_only": True, "execution_authorized": False, "deployed": False, "external_requests": 0}

    def rehearse_release(self, previews, policy, release_id, *, expected_generation, actor_ref, recorded_at=None):
        """Advance ONLY the local simulation pointer using the current preview."""
        actor_ref, recorded_at = r.logical_id(actor_ref, "actor_ref"), at(recorded_at)
        with self.transaction():
            record = self._release(release_id)
            head = self._check_head(record["channel_id"], expected_generation)
            policy_matches(policy, record["plan"])
            exact_generation(previews, record["plan"], current=True)
            check(head is None or head["release_id"] != release_id, "release already rehearsal head")
            return self._event(record, head, "release-rehearsal", actor_ref, recorded_at)

    def _rollback_plan(self, previews, policy, channel_id, to_release_id, expected_generation):
        head = self._check_head(channel_id, expected_generation)
        check(head is not None, "no rehearsal head; production state unknown")
        current = self._release(head["release_id"])
        target = self._release(to_release_id)
        check(target["channel_id"] == current["channel_id"] == channel_id, "rollback channel mismatch")
        check(target["release_id"] != current["release_id"], "rollback target already current")
        visited = self.db.execute("""SELECT 1 FROM rehearsal_events WHERE channel_id=? AND release_id=?
            AND generation<? LIMIT 1""", (channel_id, to_release_id, head["generation"])).fetchone()
        check(visited is not None, "rollback target has no prior rehearsal")
        policy_matches(policy, current["plan"])
        policy_matches(policy, target["plan"])
        # Reverify both exact historical artifacts. A broken object never becomes a
        # rollback target; a corrupted current rehearsal fails closed as well.
        exact_generation(previews, current["plan"])
        exact_generation(previews, target["plan"])
        body = {"schema_version": ROLLBACK, "channel_id": channel_id,
                "expected_rehearsal_generation": expected_generation,
                "from_release_id": current["release_id"], "to_release_id": target["release_id"],
                "target": target["plan"]["target"], "policy_sha256": target["plan"]["policy_sha256"],
                "from_build_id": current["plan"]["request"]["build_id"],
                "to_build_id": target["plan"]["request"]["build_id"],
                "artifact_sha256": target["plan"]["artifact_sha256"],
                "receipt_sha256": target["plan"]["receipt_sha256"],
                "blockers": sorted(set(target["plan"]["blockers"] + ["rehearsal-only-k09"])),
                "verified_production_release": None, "execution_authorized": False, "deployed": False}
        return {**body, "rollback_plan_id": g.fingerprint(body)}

    def rollback_plan(self, previews, policy, channel_id, to_release_id, *, expected_generation):
        with self.transaction(write=False):
            return self._rollback_plan(previews, policy, channel_id, to_release_id, expected_generation)

    def rehearse_rollback(self, previews, policy, channel_id, to_release_id, *, expected_generation,
                          expected_plan_id, actor_ref, recorded_at=None):
        """Recompute and compare exact plan, then append a local rollback event."""
        r.sha(expected_plan_id, "rollback_plan_id")
        actor_ref, recorded_at = r.logical_id(actor_ref, "actor_ref"), at(recorded_at)
        with self.transaction():
            plan = self._rollback_plan(previews, policy, channel_id, to_release_id, expected_generation)
            check(plan["rollback_plan_id"] == expected_plan_id, "rollback plan changed")
            return self._event(self._release(to_release_id), self._head(channel_id), "rollback-rehearsal",
                               actor_ref, recorded_at, expected_plan_id)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    reg = sub.add_parser("register")
    for field in ("store", "manifest", "policy", "request"):
        reg.add_argument("--" + field, required=True, type=Path)
    reg.add_argument("--actor", required=True)
    rows = sub.add_parser("releases")
    rows.add_argument("--site-id")
    rows.add_argument("--channel-id")
    sub.add_parser("release").add_argument("release_id")
    sub.add_parser("import-receipt").add_argument("file", type=Path)
    sub.add_parser("receipts").add_argument("release_id")
    sub.add_parser("status").add_argument("channel_id")
    sub.add_parser("history").add_argument("channel_id")
    for action in ("rehearse", "rollback-plan", "rollback-rehearse"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--store", required=True, type=Path)
        cmd.add_argument("--policy", required=True, type=Path)
        cmd.add_argument("--expected-generation", required=True, type=int)
        if action == "rehearse":
            cmd.add_argument("release_id")
        else:
            cmd.add_argument("channel_id")
            cmd.add_argument("to_release_id")
        if action != "rollback-plan":
            cmd.add_argument("--actor", required=True)
        if action == "rollback-rehearse":
            cmd.add_argument("--expected-plan-id", required=True)
    args = parser.parse_args(argv)
    try:
        with ReleaseLedger(args.db, create=args.command == "init") as ledger:
            cmd = args.command
            if cmd == "init":
                result = {"initialized": True, "scope": "release-planning-and-rehearsal-only"}
            elif cmd == "releases":
                result = ledger.list_releases(site_id=args.site_id, channel_id=args.channel_id)
            elif cmd == "release":
                result = ledger.get_release(args.release_id)
            elif cmd == "import-receipt":
                result = ledger.import_receipt(load_json(args.file))
            elif cmd == "receipts":
                result = ledger.list_receipts(args.release_id)
            elif cmd == "status":
                result = ledger.status(args.channel_id)
            elif cmd == "history":
                result = ledger.rehearsal_history(args.channel_id)
            else:
                with p.PreviewStore(args.store) as previews:
                    policy = load_json(args.policy)
                    if cmd == "register":
                        result = ledger.register(previews, load_json(args.manifest), policy,
                                                 load_json(args.request), actor_ref=args.actor)
                    elif cmd == "rehearse":
                        result = ledger.rehearse_release(previews, policy, args.release_id,
                            expected_generation=args.expected_generation, actor_ref=args.actor)
                    elif cmd == "rollback-plan":
                        result = ledger.rollback_plan(previews, policy, args.channel_id, args.to_release_id,
                            expected_generation=args.expected_generation)
                    else:
                        result = ledger.rehearse_rollback(previews, policy, args.channel_id, args.to_release_id,
                            expected_generation=args.expected_generation, expected_plan_id=args.expected_plan_id,
                            actor_ref=args.actor)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
        print(f"release ledger request rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
