"""K10 private local health observations and freshness queries.

No scheduler, automatic remediation, deployment authority or imported live claims.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import time

from core.discovery.engine import digest
from core.manifest.contract import load_json
from core.storage.ledger import db_path, encode
from core.health import probe as h

APP_ID = 0x45534648
VERSION = 1
OBS = "evesite-forge/health-observation/v1"


class HealthLedger:
    def __init__(self, path, *, create=False):
        self.db = sqlite3.connect(db_path(path, create=create), timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                if version == 0 and app == 0:
                    h.check(create, "health database not initialized")
                    h.check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                            "foreign database")
                    self.db.execute("""CREATE TABLE runs(
                        run_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL,
                        started_at TEXT NOT NULL, completed_at TEXT, plan_json TEXT NOT NULL)""")
                    self.db.execute("""CREATE TABLE reservations(
                        url TEXT PRIMARY KEY, last_start TEXT NOT NULL, cooldown_seconds INTEGER NOT NULL)""")
                    self.db.execute("""CREATE TABLE observations(
                        run_id TEXT NOT NULL REFERENCES runs(run_id), url TEXT NOT NULL,
                        observed_at TEXT NOT NULL, observation_id TEXT NOT NULL UNIQUE,
                        body TEXT NOT NULL, PRIMARY KEY(run_id,url))""")
                    self.db.execute("CREATE INDEX health_lookup ON observations(url,observed_at)")
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={VERSION}")
                else:
                    h.check(app == APP_ID and version == VERSION, "unsupported health database")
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

    def _reserve(self, plan, started):
        scope = plan["scope"]
        h.check(h.active(scope, started), "monitoring scope not active")
        run_id = digest({"plan_id": plan["plan_id"], "started_at": started})
        with self.transaction():
            h.check(self.db.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone() is None,
                    "duplicate health run")
            for endpoint in scope["endpoints"]:
                row = self.db.execute("SELECT * FROM reservations WHERE url=?", (endpoint["url"],)).fetchone()
                if row is not None:
                    elapsed = (h.instant(started) - h.instant(row["last_start"])).total_seconds()
                    h.check(elapsed >= max(scope["min_interval_seconds"], row["cooldown_seconds"]),
                            "endpoint cooldown active")
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?)",
                            (run_id, plan["plan_id"], started, None, encode(plan)))
            for endpoint in scope["endpoints"]:
                self.db.execute("""INSERT INTO reservations VALUES (?,?,?) ON CONFLICT(url) DO UPDATE SET
                    last_start=excluded.last_start,cooldown_seconds=excluded.cooldown_seconds""",
                    (endpoint["url"], started, scope["min_interval_seconds"]))
        return run_id

    def run(self, snapshot, scope, *, execute=False, transport=None, clock=None):
        """Explicit local execution. Injection seam is for trusted tests only."""
        h.check(execute is True, "explicit execution flag required")
        plan = h.make_plan(snapshot, scope)
        scope = plan["scope"]
        clock = clock or h.utc_now
        started = clock()
        run_id = self._reserve(plan, started)
        transport = transport or h.HTTPSProbe()
        last = started
        for endpoint in scope["endpoints"]:
            before = clock()
            h.check(h.instant(before) >= h.instant(last), "observation clock regression")
            t0 = time.monotonic()
            if h.active(scope, before):
                value = transport.probe(endpoint["url"], scope["timeout_seconds"])
                h.shape(value, "outcome http_status", "probe result")
                value = h.result(value["outcome"], value["http_status"])
                attempted = True
            else:
                value, attempted = h.result("scope-expired"), False
            elapsed = max(0, round((time.monotonic() - t0) * 1000))
            observed = clock()
            h.check(h.instant(observed) >= h.instant(before), "observation clock regression")
            body = {"schema_version": OBS, "run_id": run_id, "plan_id": plan["plan_id"],
                    "scope_sha256": plan["scope_sha256"], "registry_sha256": plan["registry_sha256"],
                    "vantage_id": scope["vantage_id"], "site_id": endpoint["site_id"], "url": endpoint["url"],
                    "started_at": before, "observed_at": observed, "elapsed_ms": elapsed,
                    "attempted": attempted, **value, "trust": "local-probe-record",
                    "verified_service_health": None, "verified_deployed_version": None}
            oid = digest(body)
            with self.transaction():
                self.db.execute("INSERT INTO observations VALUES (?,?,?,?,?)",
                                (run_id, endpoint["url"], observed, oid, encode(body)))
            last = observed
        with self.transaction():
            self.db.execute("UPDATE runs SET completed_at=? WHERE run_id=?", (last, run_id))
        return self.get_run(run_id)

    def _plan(self, row):
        plan = json.loads(row["plan_json"])
        value = {k: v for k, v in plan.items() if k != "plan_id"}
        h.check(plan["plan_id"] == row["plan_id"] == digest(value), "health plan integrity mismatch")
        h.check(row["run_id"] == digest({"plan_id": plan["plan_id"], "started_at": row["started_at"]}),
                "health run identity mismatch")
        h.check(plan["scope_sha256"] == digest(plan["scope"]), "scope fingerprint mismatch")
        return plan

    def _observation(self, row, plan):
        value = json.loads(row["body"])
        h.check(digest(value) == row["observation_id"] and value["run_id"] == row["run_id"]
                and value["url"] == row["url"] and value["observed_at"] == row["observed_at"],
                "health observation integrity mismatch")
        h.check(value["plan_id"] == plan["plan_id"] and value["scope_sha256"] == plan["scope_sha256"]
                and value["registry_sha256"] == plan["registry_sha256"]
                and value["vantage_id"] == plan["scope"]["vantage_id"], "observation plan mismatch")
        h.check({"site_id": value["site_id"], "url": value["url"]} in plan["scope"]["endpoints"],
                "observation outside plan")
        h.result(value["outcome"], value["http_status"])
        h.check(value["verified_service_health"] is None and value["verified_deployed_version"] is None
                and value["trust"] == "local-probe-record", "unexpected observation authority")
        return {"observation_id": row["observation_id"], **value}

    def get_run(self, run_id):
        with self.transaction(write=False):
            row = self.db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            h.check(row is not None, "unknown health run")
            plan = self._plan(row)
            observations = [self._observation(o, plan) for o in self.db.execute(
                "SELECT * FROM observations WHERE run_id=? ORDER BY url", (run_id,))]
            count = len(plan["scope"]["endpoints"])
            h.check(row["completed_at"] is None or len(observations) == count, "incomplete completed run")
            return {"run_id": run_id, "plan_id": plan["plan_id"], "started_at": row["started_at"],
                    "completed_at": row["completed_at"], "status": "completed" if row["completed_at"] else "incomplete",
                    "expected_endpoints": count, "observations": observations,
                    "observed_counts": dict(sorted(Counter(o["outcome"] for o in observations).items())),
                    "verified_live_websites": None}

    def history(self, *, limit=100, offset=0):
        h.bounded(limit, 1, 500, "limit")
        h.bounded(offset, 0, 2**63-1, "offset")
        return [dict(r) for r in self.db.execute("""SELECT run_id,plan_id,started_at,completed_at
            FROM runs ORDER BY started_at DESC,run_id DESC LIMIT ? OFFSET ?""", (limit, offset))]

    def summary(self, snapshot, scope, *, as_of=None):
        """Latest matching observation per endpoint. No inferred site uptime."""
        plan = h.make_plan(snapshot, scope)
        scope = plan["scope"]
        as_of = as_of if as_of is not None else h.utc_now()
        current = h.instant(as_of)
        views = []
        with self.transaction(write=False):
            for endpoint in scope["endpoints"]:
                # Only exact current plan, including scope and registry fingerprint.
                row = self.db.execute("""SELECT o.* FROM observations o JOIN runs r USING(run_id)
                    WHERE o.url=? AND r.plan_id=? AND o.observed_at<=?
                    ORDER BY o.observed_at DESC,o.observation_id DESC LIMIT 1""",
                    (endpoint["url"], plan["plan_id"], as_of)).fetchone()
                observation = None
                if row is not None:
                    run = self.db.execute("SELECT * FROM runs WHERE run_id=?", (row["run_id"],)).fetchone()
                    observation = self._observation(row, self._plan(run))
                age = int((current - h.instant(observation["observed_at"])).total_seconds()) if observation else None
                if not h.active(scope, as_of):
                    freshness = "scope-inactive"
                elif observation is None:
                    freshness = "unobserved"
                elif age >= scope["max_age_seconds"]:
                    freshness = "stale"
                else:
                    freshness = "fresh"
                views.append({**endpoint, "freshness": freshness, "age_seconds": age,
                              "latest_observation": observation,
                              "current_observed_outcome": observation["outcome"] if freshness == "fresh" else None})
        counts = Counter(v["freshness"] for v in views)
        outcomes = Counter(v["current_observed_outcome"] for v in views if v["current_observed_outcome"] is not None)
        return {"plan_id": plan["plan_id"], "as_of": as_of, "scoped_endpoints": len(views),
                "freshness_counts": dict(sorted(counts.items())),
                "fresh_outcome_counts": dict(sorted(outcomes.items())),
                "endpoints": views, "verified_live_websites": None,
                "verified_service_health": None, "verified_deployed_version": None,
                "automatic_remediation_enabled": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    for name in ("plan", "run", "summary"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--registry", type=Path, required=True)
        cmd.add_argument("--scope", type=Path, required=True)
        if name == "run":
            cmd.add_argument("--execute", action="store_true")
        if name == "summary":
            cmd.add_argument("--as-of")
    sub.add_parser("history")
    sub.add_parser("run-record").add_argument("run_id")
    args = parser.parse_args(argv)
    try:
        with HealthLedger(args.db, create=args.command == "init") as ledger:
            cmd = args.command
            if cmd == "init":
                value = {"initialized": True, "scope": "private-health-observations"}
            elif cmd == "history":
                value = ledger.history()
            elif cmd == "run-record":
                value = ledger.get_run(args.run_id)
            else:
                registry, scope = load_json(args.registry), load_json(args.scope)
                if cmd == "plan":
                    value = h.make_plan(registry, scope)
                elif cmd == "run":
                    value = ledger.run(registry, scope, execute=args.execute)
                else:
                    value = ledger.summary(registry, scope, as_of=args.as_of)
        print(json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as exc:
        print(f"health request rejected ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
