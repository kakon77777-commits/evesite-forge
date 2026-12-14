"""K11 private, append-only resource snapshots and local CLI."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys

from core.discovery.engine import digest
from core.manifest.contract import load_json
from core.registry.model import identity, normalize
from core.storage.ledger import db_path, encode
from core.resources import model as m

APP_ID = 0x45534652
VERSION = 1


class ResourceLedger:
    def __init__(self, path, *, create=False):
        self.db = sqlite3.connect(db_path(path, create=create), timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                if version == 0 and app == 0:
                    m.check(create, "resource database not initialized")
                    m.check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                            "foreign database")
                    self.db.execute("""CREATE TABLE snapshots(
                        revision INTEGER PRIMARY KEY, resource_sha256 TEXT NOT NULL, registry_sha256 TEXT NOT NULL,
                        as_of TEXT NOT NULL, actor_ref TEXT NOT NULL, registry_json TEXT NOT NULL, body TEXT NOT NULL)""")
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={VERSION}")
                else:
                    m.check(version == VERSION and app == APP_ID, "unsupported resource database")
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
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _row(self, revision=None):
        if revision is None:
            return self.db.execute("SELECT * FROM snapshots ORDER BY revision DESC LIMIT 1").fetchone()
        m.integer(revision, 1, 2**63-1, "revision")
        row = self.db.execute("SELECT * FROM snapshots WHERE revision=?", (revision,)).fetchone()
        m.check(row is not None, "unknown resource revision")
        return row

    def _record(self, row):
        if row is None:
            return None
        registry = normalize(json.loads(row["registry_json"]))
        value = m.normalize_resources(registry, json.loads(row["body"]))
        m.check(digest(registry) == row["registry_sha256"] and digest(value) == row["resource_sha256"]
                and value["as_of"] == row["as_of"], "resource snapshot integrity mismatch")
        return {"revision": row["revision"], "actor_ref": row["actor_ref"], "resource_sha256": row["resource_sha256"],
                "registry": registry, "resources": value, "trust": "unattested-resource-intake"}

    def save(self, registry, value, *, expected_revision, actor_ref):
        registry = normalize(registry)
        value = m.normalize_resources(registry, value)
        m.integer(expected_revision, 0, 2**63-1, "expected revision")
        identity(actor_ref, "actor_ref")
        fingerprint, body = digest(value), encode(value)
        with self.transaction():
            old = self._row()
            current = old["revision"] if old else 0
            m.check(current == expected_revision, "stale resource revision")
            if old is not None:
                self._record(old)
                m.check(value["as_of"] >= old["as_of"], "resource snapshot time regression")
                if old["resource_sha256"] == fingerprint:
                    m.check(old["body"] == body, "resource digest collision")
                    return {"revision": current, "resource_sha256": fingerprint, "created": False}
            revision = current + 1
            self.db.execute("INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)",
                            (revision, fingerprint, value["registry_sha256"], value["as_of"], actor_ref, encode(registry), body))
            return {"revision": revision, "resource_sha256": fingerprint, "created": True}

    def export(self, revision=None):
        return self._record(self._row(revision))

    def history(self, *, limit=100, offset=0):
        m.integer(limit, 1, 500, "limit")
        m.integer(offset, 0, 2**63-1, "offset")
        return [dict(r) for r in self.db.execute("""SELECT revision,resource_sha256,registry_sha256,as_of,actor_ref
            FROM snapshots ORDER BY revision DESC LIMIT ? OFFSET ?""", (limit, offset))]

    def summary(self, registry, *, revision=None, as_of=None, warning_days=30, max_age_seconds=86400):
        registry = normalize(registry)
        row = self.export(revision)
        if row is None:
            return {"revision": 0, "status": "unobserved", "summary": None, "verified_total_cost": None}
        m.check(row["resources"]["registry_sha256"] == digest(registry),
                "resource snapshot does not match requested registry; re-intake required")
        return {"revision": row["revision"], "status": "recorded",
                "summary": m.summarize(registry, row["resources"], as_of=as_of,
                                       warning_days=warning_days, max_age_seconds=max_age_seconds)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    put = sub.add_parser("save")
    put.add_argument("--registry", required=True, type=Path)
    put.add_argument("--resources", required=True, type=Path)
    put.add_argument("--expected-revision", required=True, type=int)
    put.add_argument("--actor", required=True)
    query = sub.add_parser("summary")
    query.add_argument("--registry", required=True, type=Path)
    query.add_argument("--revision", type=int)
    query.add_argument("--as-of")
    query.add_argument("--warning-days", type=int, default=30)
    query.add_argument("--max-age-seconds", type=int, default=86400)
    sub.add_parser("export").add_argument("--revision", type=int)
    sub.add_parser("history")
    args = parser.parse_args(argv)
    try:
        with ResourceLedger(args.db, create=args.command == "init") as store:
            if args.command == "init":
                value = {"initialized": True, "scope": "private-read-only-resource-intake"}
            elif args.command == "save":
                value = store.save(load_json(args.registry), load_json(args.resources),
                                   expected_revision=args.expected_revision, actor_ref=args.actor)
            elif args.command == "summary":
                value = store.summary(load_json(args.registry), revision=args.revision, as_of=args.as_of,
                                      warning_days=args.warning_days, max_age_seconds=args.max_age_seconds)
            elif args.command == "export":
                value = store.export(args.revision)
            else:
                value = store.history()
        print(json.dumps(value, sort_keys=True, ensure_ascii=True, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error) as exc:
        print(f"resource request rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
