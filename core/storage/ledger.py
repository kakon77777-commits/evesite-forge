"""K04 local SQLite asset ledger and query API.

Private filesystem only. No network, model, GitHub write or release capability.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

from core.discovery.engine import digest, registry_index
from core.manifest.contract import load_json
from core.registry.model import identity, normalize, statistics, timestamp
from core.storage.intake import verify_report

ROOT = Path(__file__).resolve().parents[2]
DB_VERSION = 1
APP_ID = 0x45534631  # ESF1
MAX_QUERY = 500
DDL = (
    """CREATE TABLE snapshots (
        revision INTEGER PRIMARY KEY, digest TEXT NOT NULL, as_of TEXT NOT NULL,
        actor_ref TEXT NOT NULL, body TEXT NOT NULL
    )""",
    """CREATE TABLE site_names (
        name TEXT PRIMARY KEY, site_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('site','alias')),
        first_revision INTEGER NOT NULL REFERENCES snapshots(revision)
    )""",
    """CREATE TABLE deployment_slots (
        deployment_id TEXT PRIMARY KEY, provider TEXT NOT NULL,
        target_id TEXT NOT NULL, environment TEXT NOT NULL,
        first_revision INTEGER NOT NULL REFERENCES snapshots(revision),
        UNIQUE(provider,target_id,environment)
    )""",
    """CREATE TABLE reports (
        seq INTEGER PRIMARY KEY, report_id TEXT NOT NULL UNIQUE,
        recorded_at TEXT NOT NULL, body TEXT NOT NULL
    )""",
    """CREATE TABLE evidence (
        evidence_id TEXT PRIMARY KEY, body TEXT NOT NULL
    )""",
    """CREATE TABLE report_evidence (
        report_id TEXT NOT NULL REFERENCES reports(report_id),
        evidence_id TEXT NOT NULL REFERENCES evidence(evidence_id),
        PRIMARY KEY(report_id,evidence_id)
    )""",
    """CREATE TABLE occurrences (
        candidate_id TEXT NOT NULL, report_id TEXT NOT NULL REFERENCES reports(report_id),
        body TEXT NOT NULL, PRIMARY KEY(candidate_id,report_id)
    )""",
    """CREATE INDEX occurrence_candidate ON occurrences(candidate_id)""",
    """CREATE TABLE decisions (
        decision_id INTEGER PRIMARY KEY, candidate_id TEXT NOT NULL,
        report_id TEXT NOT NULL, disposition TEXT NOT NULL, actor_ref TEXT NOT NULL,
        reason_code TEXT NOT NULL, site_id TEXT, registry_revision INTEGER,
        recorded_at TEXT NOT NULL, previous_decision_id INTEGER REFERENCES decisions(decision_id),
        FOREIGN KEY(candidate_id,report_id) REFERENCES occurrences(candidate_id,report_id),
        FOREIGN KEY(registry_revision) REFERENCES snapshots(revision)
    )""",
    """CREATE INDEX decision_occurrence ON decisions(candidate_id,report_id,decision_id)""",
)


class StoreError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise StoreError(reason)


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def db_path(path, *, create=False):
    """Refuse checkout/Git paths and require a private existing directory.

    POSIX permissions are checked; Windows ACLs are the operator's responsibility.
    This guard is not a sandbox or defense against a malicious local administrator.
    """
    requested = Path(path).expanduser()
    check(not requested.is_symlink(), "database symlink forbidden")
    parent = requested.parent.resolve(strict=True)
    check(parent.is_dir(), "database parent must be a directory")
    target = parent / requested.name
    check(target != ROOT and ROOT not in target.parents, "database must be outside the source checkout")
    check(not any((p / ".git").exists() for p in (parent, *parent.parents)),
          "database must be outside Git working trees")
    check(not target.is_symlink(), "database symlink forbidden")
    if os.name == "posix":
        info = parent.stat()
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
              "database directory must be owner-only")
    if not target.exists():
        check(create, "database not initialized")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(target, flags, 0o600)
            os.close(fd)
        except FileExistsError:
            raise StoreError("database creation conflict") from None
    info = target.stat()
    check(stat.S_ISREG(info.st_mode), "database must be regular file")
    if os.name == "posix":
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0 and info.st_nlink == 1,
              "database must be owner-only, singly linked file")
    return target


def limit_check(limit, offset):
    check(type(limit) is int and 1 <= limit <= MAX_QUERY, "query limit outside bounds")
    check(type(offset) is int and offset >= 0, "invalid query offset")


class AssetStore:
    """Local application API; caller identity is recorded, not authenticated."""

    def __init__(self, path, *, create=False):
        path = db_path(path, create=create)
        self.conn = sqlite3.connect(path, timeout=5, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                version = self.conn.execute("PRAGMA user_version").fetchone()[0]
                app_id = self.conn.execute("PRAGMA application_id").fetchone()[0]
                if version == 0 and app_id == 0:
                    check(create, "database not initialized")
                    tables = self.conn.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
                    check(not tables, "unrecognized nonempty database")
                    for statement in DDL:
                        self.conn.execute(statement)
                    self.conn.execute(f"PRAGMA application_id={APP_ID}")
                    self.conn.execute(f"PRAGMA user_version={DB_VERSION}")
                else:
                    check(app_id == APP_ID and version == DB_VERSION, "unsupported database identity or version")
        except BaseException:
            self.conn.close()
            raise

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def transaction(self, *, write=True):
        self.conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def _head(self):
        row = self.conn.execute("SELECT * FROM snapshots ORDER BY revision DESC LIMIT 1").fetchone()
        return row

    @staticmethod
    def _revision(row):
        return row["revision"] if row is not None else 0

    @staticmethod
    def _snapshot(row):
        if row is None:
            return None
        return {"revision": row["revision"], "digest": row["digest"], "as_of": row["as_of"],
                "actor_ref": row["actor_ref"], "snapshot": json.loads(row["body"])}

    def get_snapshot(self, revision=None):
        if revision is None:
            row = self._head()
        else:
            check(type(revision) is int and revision > 0, "invalid revision")
            row = self.conn.execute("SELECT * FROM snapshots WHERE revision=?", (revision,)).fetchone()
            check(row is not None, "unknown revision")
        return self._snapshot(row)

    def save_snapshot(self, snapshot, *, expected_revision, actor_ref):
        canonical = normalize(snapshot)
        actor_ref = identity(actor_ref, "actor_ref")
        check(type(expected_revision) is int and expected_revision >= 0, "invalid expected revision")
        body, fingerprint = encode(canonical), digest(canonical)
        with self.transaction():
            old = self._head()
            actual = self._revision(old)
            check(expected_revision == actual, "stale registry revision")
            if old is not None and old["digest"] == fingerprint:
                check(old["body"] == body, "snapshot digest collision")
                return {"revision": actual, "digest": fingerprint, "created": False}
            if old is not None:
                check(canonical["as_of"] >= old["as_of"], "snapshot time regression")
                previous = json.loads(old["body"])
                previous_ids = {s["manifest"]["site_id"] for s in previous["sites"]}
                current_ids = {s["manifest"]["site_id"] for s in canonical["sites"]}
                check(previous_ids <= current_ids, "site removal forbidden; retire/archive instead")
                previous_names = {(name, s["manifest"]["site_id"]) for s in previous["sites"]
                                  for name in s["aliases"]}
                current_names = {(name, s["manifest"]["site_id"]) for s in canonical["sites"]
                                 for name in s["aliases"]}
                check(previous_names <= current_names, "historical aliases must be preserved")
            revision = actual + 1
            self.conn.execute("INSERT INTO snapshots VALUES (?,?,?,?,?)",
                              (revision, fingerprint, canonical["as_of"], actor_ref, body))
            for record in canonical["sites"]:
                sid = record["manifest"]["site_id"]
                for name, kind in [(sid, "site"), *((a, "alias") for a in record["aliases"])]:
                    row = self.conn.execute("SELECT site_id,kind FROM site_names WHERE name=?", (name,)).fetchone()
                    if row is None:
                        self.conn.execute("INSERT INTO site_names VALUES (?,?,?,?)", (name, sid, kind, revision))
                    else:
                        check((row["site_id"], row["kind"]) == (sid, kind), "historical name reassignment forbidden")
            for dep in canonical["deployments"]:
                key = dep["deployment_id"]
                slot = (dep["provider"], dep["target_id"], dep["environment"])
                existing = self.conn.execute("SELECT provider,target_id,environment FROM deployment_slots WHERE deployment_id=?",
                                             (key,)).fetchone()
                old_id = self.conn.execute("SELECT deployment_id FROM deployment_slots WHERE provider=? AND target_id=? AND environment=?",
                                           slot).fetchone()
                check(existing is None or tuple(existing) == slot, "historical deployment ID reassignment forbidden")
                check(old_id is None or old_id["deployment_id"] == key, "historical deployment slot reassignment forbidden")
                if existing is None:
                    self.conn.execute("INSERT INTO deployment_slots VALUES (?,?,?,?,?)", (key, *slot, revision))
            return {"revision": revision, "digest": fingerprint, "created": True}

    def history(self, *, limit=100, offset=0):
        limit_check(limit, offset)
        rows = self.conn.execute("SELECT revision,digest,as_of,actor_ref FROM snapshots ORDER BY revision DESC LIMIT ? OFFSET ?",
                                 (limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def stats(self, revision=None):
        snapshot = self.get_snapshot(revision)
        if snapshot is None:
            return {"revision": 0, "statistics": None, "inventory_completeness": "unknown"}
        return {"revision": snapshot["revision"], "digest": snapshot["digest"], "statistics": statistics(snapshot["snapshot"])}

    def list_sites(self, *, revision=None, site_type=None, lifecycle=None, limit=100, offset=0):
        limit_check(limit, offset)
        snapshot = self.get_snapshot(revision)
        if snapshot is None:
            return {"revision": 0, "total": 0, "sites": []}
        rows = [r for r in snapshot["snapshot"]["sites"]
                if (site_type is None or r["manifest"]["site_type"] == site_type)
                and (lifecycle is None or r["manifest"]["lifecycle"] == lifecycle)]
        return {"revision": snapshot["revision"], "total": len(rows), "sites": rows[offset:offset + limit]}

    def get_site(self, name, revision=None):
        identity(name, "site lookup")
        snapshot = self.get_snapshot(revision)
        check(snapshot is not None, "registry empty")
        raw = snapshot["snapshot"]
        for record in raw["sites"]:
            sid = record["manifest"]["site_id"]
            if name == sid or name in record["aliases"]:
                return {"revision": snapshot["revision"], "site": record,
                        "endpoints": [e for e in raw["endpoints"] if e["site_id"] == sid],
                        "domains": [d for d in raw["domains"] if sid in d["site_ids"]],
                        "deployments": [d for d in raw["deployments"] if sid in d["site_ids"]]}
        raise StoreError("unknown site identity")

    def import_report(self, report):
        canonical = verify_report(report)
        rid, body = digest(canonical), encode(canonical)
        with self.transaction():
            existing = self.conn.execute("SELECT body FROM reports WHERE report_id=?", (rid,)).fetchone()
            if existing is not None:
                check(existing["body"] == body, "report digest collision")
                return {"report_id": rid, "created": False, "candidates": len(canonical["candidates"])}
            self.conn.execute("INSERT INTO reports(report_id,recorded_at,body) VALUES (?,?,?)",
                              (rid, canonical["recorded_at"], body))
            for observation in canonical["observations"]:
                eid, encoded = observation["evidence_id"], encode(observation)
                prior = self.conn.execute("SELECT body FROM evidence WHERE evidence_id=?", (eid,)).fetchone()
                if prior is None:
                    self.conn.execute("INSERT INTO evidence VALUES (?,?)", (eid, encoded))
                else:
                    check(prior["body"] == encoded, "evidence digest collision")
                self.conn.execute("INSERT INTO report_evidence VALUES (?,?)", (rid, eid))
            for candidate in canonical["candidates"]:
                self.conn.execute("INSERT INTO occurrences VALUES (?,?,?)",
                                  (candidate["candidate_id"], rid, encode(candidate)))
            return {"report_id": rid, "created": True, "candidates": len(canonical["candidates"])}

    def get_report(self, report_id):
        row = self.conn.execute("SELECT body FROM reports WHERE report_id=?", (report_id,)).fetchone()
        check(row is not None, "unknown report")
        return {"report_id": report_id, "trust": "unattested-import", "report": json.loads(row["body"])}

    def _latest_occurrences(self):
        return self.conn.execute("""SELECT candidate_id,report_id,body,recorded_at FROM (
            SELECT o.*,r.recorded_at,r.seq,
                ROW_NUMBER() OVER(PARTITION BY o.candidate_id ORDER BY r.recorded_at DESC,r.seq DESC) AS rank
            FROM occurrences o JOIN reports r USING(report_id)
        ) WHERE rank=1 ORDER BY candidate_id""").fetchall()

    def _latest_decision(self, candidate_id, report_id):
        row = self.conn.execute("""SELECT * FROM decisions WHERE candidate_id=? AND report_id=?
            ORDER BY decision_id DESC LIMIT 1""", (candidate_id, report_id)).fetchone()
        return dict(row) if row is not None else None

    def _candidate_views(self):
        head = self._head()
        snapshot = self._snapshot(head)
        sources, endpoints = registry_index(snapshot["snapshot"] if snapshot else None)
        rows = self._latest_occurrences()
        views, claims = [], defaultdict(set)
        for row in rows:
            c = json.loads(row["body"])
            for url in c["urls"]:
                claims[url].add(c["candidate_id"])
            c["matches"] = {"source_site_ids": sorted(sources.get(c["repository"], set())),
                            "endpoint_site_ids": sorted({sid for u in c["urls"] for sid in endpoints.get(u, set())})}
            decision = self._latest_decision(row["candidate_id"], row["report_id"])
            views.append({"candidate": c, "report_id": row["report_id"], "recorded_at": row["recorded_at"],
                          "registry_revision": self._revision(head), "decision": decision,
                          "review_status": decision["disposition"] if decision else "needs-review",
                          "decision_registry_stale": bool(decision and (decision["registry_revision"] or 0) != self._revision(head)),
                          "trust": "unattested-import", "grants_authority": False})
        for view in views:
            c = view["candidate"]
            view["current_url_conflicts"] = [
                {"url": u, "candidate_ids": sorted(claims[u])} for u in c["urls"] if len(claims[u]) > 1
            ]
        return views

    def list_candidates(self, *, limit=100, offset=0):
        limit_check(limit, offset)
        with self.transaction(write=False):
            views = self._candidate_views()
            return {"total": len(views), "candidates": views[offset:offset + limit]}

    def get_candidate(self, candidate_id):
        with self.transaction(write=False):
            for view in self._candidate_views():
                if view["candidate"]["candidate_id"] == candidate_id:
                    return view
            raise StoreError("unknown candidate")

    def candidate_history(self, candidate_id, *, limit=100, offset=0):
        limit_check(limit, offset)
        with self.transaction(write=False):
            rows = self.conn.execute("""SELECT o.report_id,r.recorded_at,o.body FROM occurrences o
                JOIN reports r USING(report_id) WHERE candidate_id=?
                ORDER BY r.recorded_at DESC,r.seq DESC LIMIT ? OFFSET ?""",
                (candidate_id, limit, offset)).fetchall()
            return [{"report_id": r["report_id"], "recorded_at": r["recorded_at"],
                     "candidate": json.loads(r["body"]), "decision": self._latest_decision(candidate_id, r["report_id"])}
                    for r in rows]

    def decision_history(self, candidate_id, *, limit=100, offset=0):
        limit_check(limit, offset)
        rows = self.conn.execute("""SELECT * FROM decisions WHERE candidate_id=?
            ORDER BY decision_id DESC LIMIT ? OFFSET ?""", (candidate_id, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def review(self, candidate_id, report_id, *, disposition, actor_ref, reason_code,
               recorded_at, expected_revision, expected_previous=None, site_id=None):
        check(disposition in ("defer", "reject", "link-existing", "approve-registration"),
              "invalid disposition")
        actor_ref, reason_code = identity(actor_ref, "actor_ref"), identity(reason_code, "reason_code")
        timestamp(recorded_at, "decision.recorded_at")
        check(type(expected_revision) is int and expected_revision >= 0, "invalid expected revision")
        check(expected_previous is None or type(expected_previous) is int and expected_previous > 0,
              "invalid expected decision")
        with self.transaction():
            head = self._head()
            check(self._revision(head) == expected_revision, "stale registry revision")
            row = self.conn.execute("""SELECT o.report_id,r.recorded_at FROM occurrences o
                JOIN reports r USING(report_id) WHERE candidate_id=?
                ORDER BY r.recorded_at DESC,r.seq DESC LIMIT 1""", (candidate_id,)).fetchone()
            check(row is not None and row["report_id"] == report_id, "stale or unknown candidate occurrence")
            check(recorded_at >= row["recorded_at"], "decision predates evidence")
            if disposition == "link-existing":
                identity(site_id, "site_id")
                registered = set() if head is None else {r["manifest"]["site_id"] for r in json.loads(head["body"])["sites"]}
                check(site_id in registered, "link requires existing canonical site")
            else:
                check(site_id is None, "only link-existing accepts site_id")
            previous = self._latest_decision(candidate_id, report_id)
            check((previous["decision_id"] if previous else None) == expected_previous, "stale decision")
            check(previous is None or recorded_at >= previous["recorded_at"], "decision time regression")
            cur = self.conn.execute("""INSERT INTO decisions(candidate_id,report_id,disposition,actor_ref,reason_code,
                site_id,registry_revision,recorded_at,previous_decision_id) VALUES (?,?,?,?,?,?,?,?,?)""",
                (candidate_id, report_id, disposition, actor_ref, reason_code, site_id,
                 expected_revision or None, recorded_at, expected_previous))
            return {"decision_id": cur.lastrowid, "candidate_id": candidate_id, "report_id": report_id,
                    "disposition": disposition, "registry_revision": expected_revision, "grants_authority": False,
                    "registry_mutated": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    put = sub.add_parser("save")
    put.add_argument("file", type=Path)
    put.add_argument("--expected-revision", type=int, required=True)
    put.add_argument("--actor", required=True)
    for name in ("export", "stats"):
        command = sub.add_parser(name)
        command.add_argument("--revision", type=int)
    for name in ("history", "sites", "candidates"):
        command = sub.add_parser(name)
        command.add_argument("--limit", type=int, default=100)
        command.add_argument("--offset", type=int, default=0)
        if name == "sites":
            command.add_argument("--revision", type=int)
            command.add_argument("--site-type")
            command.add_argument("--lifecycle")
    site = sub.add_parser("site")
    site.add_argument("site_id")
    site.add_argument("--revision", type=int)
    imp = sub.add_parser("import-report")
    imp.add_argument("file", type=Path)
    for name in ("report", "candidate"):
        command = sub.add_parser(name)
        command.add_argument("id")
    for name in ("candidate-history", "decisions"):
        command = sub.add_parser(name)
        command.add_argument("id")
        command.add_argument("--limit", type=int, default=100)
        command.add_argument("--offset", type=int, default=0)
    review = sub.add_parser("review")
    review.add_argument("candidate_id")
    review.add_argument("report_id")
    review.add_argument("--disposition", required=True)
    review.add_argument("--actor", required=True)
    review.add_argument("--reason", required=True)
    review.add_argument("--recorded-at", required=True)
    review.add_argument("--expected-revision", required=True, type=int)
    review.add_argument("--expected-previous", type=int)
    review.add_argument("--site-id")
    args = parser.parse_args(argv)
    try:
        with AssetStore(args.db, create=args.command == "init") as store:
            cmd = args.command
            if cmd == "init":
                result = {"initialized": True, "db_version": DB_VERSION}
            elif cmd == "save":
                result = store.save_snapshot(load_json(args.file), expected_revision=args.expected_revision, actor_ref=args.actor)
            elif cmd == "export":
                result = store.get_snapshot(args.revision)
            elif cmd == "stats":
                result = store.stats(args.revision)
            elif cmd == "history":
                result = store.history(limit=args.limit, offset=args.offset)
            elif cmd == "sites":
                result = store.list_sites(revision=args.revision, site_type=args.site_type, lifecycle=args.lifecycle,
                                          limit=args.limit, offset=args.offset)
            elif cmd == "site":
                result = store.get_site(args.site_id, args.revision)
            elif cmd == "import-report":
                result = store.import_report(load_json(args.file))
            elif cmd == "report":
                result = store.get_report(args.id)
            elif cmd == "candidate":
                result = store.get_candidate(args.id)
            elif cmd == "candidates":
                result = store.list_candidates(limit=args.limit, offset=args.offset)
            elif cmd == "candidate-history":
                result = store.candidate_history(args.id, limit=args.limit, offset=args.offset)
            elif cmd == "decisions":
                result = store.decision_history(args.id, limit=args.limit, offset=args.offset)
            else:
                result = store.review(args.candidate_id, args.report_id, disposition=args.disposition, actor_ref=args.actor,
                                      reason_code=args.reason, recorded_at=args.recorded_at,
                                      expected_revision=args.expected_revision, expected_previous=args.expected_previous,
                                      site_id=args.site_id)
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
        # Do not echo source content, paths, database errors or private values.
        print(f"storage request rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
