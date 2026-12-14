"""K13 operator-only read models over existing private ledgers.

SQLite connections are opened read-only; no initialization or mutation of stores.
No source execution, live probes, credentials, provider actions or AI access.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat

from core.discovery.engine import digest
from core.forge import generator as g, pipeline as p
from core.governance import broker as governance
from core.health import ledger as health
from core.health.probe import utc_now
from core.manifest.contract import load_json
from core.registry.model import identity, normalize, statistics
from core.release import ledger as release
from core.resources import ledger as resources
from core.storage import ledger as assets
from core.tasks import ledger as tasks

CONFIG = "evesite-forge/operator-console/v1"
PATHS = ("registry_db", "preview_store", "release_db", "health_db",
         "health_scope", "resources_db", "governance_db")
MAX_ROWS = 50
EXPECTED_ERRORS = (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error)


class ConsoleError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise ConsoleError(reason)


def private_file(path):
    path = Path(path)
    parent = p.private_directory(path.parent)
    path = parent / path.name
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and not g.is_link(path, info) and info.st_nlink == 1,
          "private regular file required")
    if os.name == "posix":
        check(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
              "private owner-only file required")
    return path


def normalize_config(value):
    required = {"schema_version", "scope", *PATHS}
    check(isinstance(value, dict) and set(value) in (required, required | {"tasks_db"}),
          "invalid console configuration")
    check(value["schema_version"] == CONFIG and value["scope"] == "operator-all-registered",
          "explicit operator scope required")
    result = {**value, "tasks_db": value.get("tasks_db")}
    for key in (*PATHS, "tasks_db"):

        raw = result[key]
        if raw is None:
            check(key != "registry_db", "registry database required")
            continue
        check(isinstance(raw, str) and 0 < len(raw) <= 4096 and Path(raw).is_absolute(),
              "absolute private path required")
        result[key] = str(p.private_directory(Path(raw)) if key == "preview_store" else private_file(raw))
    check((result["health_db"] is None) == (result["health_scope"] is None),
          "health database and scope must be configured together")
    return result


@contextmanager
def readonly(path, app, version):
    path = private_file(path)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA busy_timeout=3000")
        check(db.execute("PRAGMA application_id").fetchone()[0] == app
              and db.execute("PRAGMA user_version").fetchone()[0] == version,
              "unexpected ledger identity/version")
        yield db
    finally:
        db.close()


def read_adapter(cls, db, attr="db", **fields):
    """Attach only a read-only connection to existing read methods.

    Normal constructors initialize/write-lock databases, so intentionally do
    not invoke them. Call only explicitly selected query methods below.
    """
    obj = cls.__new__(cls)
    setattr(obj, attr, db)
    for key, value in fields.items():
        setattr(obj, key, value)
    return obj


def section(path, callback):
    if path is None:
        return {"state": "not-configured", "data": None}
    try:
        return {"state": "recorded", "data": callback()}
    except EXPECTED_ERRORS:
        # Never expose private paths, exception messages or provider data.
        return {"state": "unavailable", "data": None}


def site_card(record, snapshot):
    m = record["manifest"]
    sid = m["site_id"]
    return {"site_id": sid, "title": m["title"], "site_type": m["site_type"],
            "purpose": m["classification"]["purpose"], "technology": m["classification"]["technology"],
            "audience": m["classification"]["audience"], "lifecycle": m["lifecycle"],
            "aliases": record["aliases"],
            "source_kind": m["source"]["kind"],
            "source_revision": m["source"]["revision"] or m["source"]["bundle_sha256"],
            "endpoints": [e["url"] for e in snapshot["endpoints"] if e["site_id"] == sid]}


def release_card(record):
    plan = record["plan"]
    return {"release_id": record["release_id"], "channel_id": record["channel_id"],
            "site_id": record["site_id"], "version": record["version"],
            "recorded_at": record["recorded_at"], "provider": plan["target"]["provider"],
            "target_id": plan["target"]["target_id"], "environment": plan["target"]["environment"],
            "artifact_sha256": plan["artifact_sha256"], "status": "planned-hold",
            "verified_deployed": None}


def query_options(q="", site_type="", lifecycle="", site_id=None):
    for val in (q, site_type, lifecycle):
        check(isinstance(val, str) and len(val) <= 120 and not any(ord(c) < 32 for c in val),
              "invalid filter")
    if site_id is not None:
        identity(site_id, "site_id")
    return {"q": q, "site_type": site_type, "lifecycle": lifecycle, "site_id": site_id}


class Dashboard:
    """Trusted operator configuration; no request-controlled filesystem paths."""
    def __init__(self, config):
        self.config = normalize_config(config)

    def _preview(self, sid):
        root = Path(self.config["preview_store"])
        objects = p.private_directory(root / "objects")
        with readonly(root / "previews.sqlite3", p.APP_ID, 1) as db:
            view = read_adapter(p.PreviewStore, db, root=root, objects=objects)
            current = view.current(sid)
            history = view.history(sid)[:MAX_ROWS]
            return {"current": None if current is None else {
                        "generation": current["generation"], "build_id": current["build_id"],
                        "artifact_sha256": current["receipt"]["artifact_sha256"],
                        "generator": current["receipt"]["generator"],
                        "source_pin_verified": current["receipt"]["source_pin_verified"],
                        "deployed": False},
                    "history": history, "history_limit": MAX_ROWS}

    def _release(self, sid=None):
        with readonly(self.config["release_db"], release.APP_ID, release.VERSION) as db:
            view = read_adapter(release.ReleaseLedger, db)
            records = view.list_releases(site_id=sid, limit=MAX_ROWS)
            result = []
            for row in records:
                item = release_card(row)
                receipts = view.list_receipts(row["release_id"], limit=1)
                item["latest_receipt_claim"] = (None if not receipts else {
                    "outcome": receipts[0]["claim"]["outcome"],
                    "observed_at": receipts[0]["claim"]["observed_at"],
                    "trust": receipts[0]["trust"]})
                item["rehearsal_head"] = view.status(row["channel_id"])["rehearsal_head"]
                result.append(item)
            return {"releases": result, "limit": MAX_ROWS, "verified_production_release": None}

    def _health(self, snapshot, now, sid):
        scope = load_json(private_file(self.config["health_scope"]))
        with readonly(self.config["health_db"], health.APP_ID, health.VERSION) as db:
            view = read_adapter(health.HealthLedger, db)
            summary = view.summary(snapshot, scope, as_of=now)
            selected = [row for row in summary["endpoints"] if sid is None or row["site_id"] == sid]
            return {"scope_endpoints": summary["scoped_endpoints"],
                    "freshness_counts": summary["freshness_counts"],
                    "fresh_outcome_counts": summary["fresh_outcome_counts"],
                    "endpoints": [{"site_id": row["site_id"], "url": row["url"],
                                   "freshness": row["freshness"], "age_seconds": row["age_seconds"],
                                   "outcome": row["current_observed_outcome"],
                                   "http_status": (row["latest_observation"]["http_status"]
                                                   if row["freshness"] == "fresh" and row["latest_observation"] else None)}
                                  for row in selected],
                    "verified_service_health": None, "verified_deployed_version": None}

    def _resources(self, snapshot, now):
        with readonly(self.config["resources_db"], resources.APP_ID, resources.VERSION) as db:
            view = read_adapter(resources.ResourceLedger, db)
            record = view.summary(snapshot, as_of=now)
            summary = record["summary"]
            if summary is None:
                return {"revision": 0, "summary": None}
            return {"revision": record["revision"], "trust": summary["trust"],
                    "coverage": {key: value for key, value in summary["coverage"].items()
                                 if isinstance(value, int)},
                    "domains": [{k: row[k] for k in ("domain_name","freshness","current_expiry_status")}
                                for row in summary["domains"][:MAX_ROWS]],
                    "tls": [{k: row[k] for k in ("hostname","freshness","current_expiry_status")}
                            for row in summary["tls"][:MAX_ROWS]],
                    "dns": [{k: row[k] for k in ("hostname","record_type","freshness","current_comparison")}
                            for row in summary["dns"][:MAX_ROWS]],
                    "cost_by_currency": summary["cost_by_currency"],
                    "verified_total_cost": None, "cost_completeness": "unknown",
                    "detail_limit": MAX_ROWS}

    def _audit(self):
        # The separately authenticated human operator console has explicit
        # audit-read scope; never load the K12 administration key or ticket rows.
        with readonly(self.config["governance_db"], governance.APP_ID, governance.VERSION) as db:
            rows = db.execute("""SELECT at,event,reason,principal_id,executor_id FROM audit
                ORDER BY seq DESC LIMIT ?""", (MAX_ROWS,)).fetchall()
            return {"events": [dict(row) for row in rows], "limit": MAX_ROWS}

    def _tasks(self, now):
        # Never initialize/migrate a ledger through the console, or expose
        # grants, task subject binding, claim ID, raw response or task key.
        with readonly(self.config["tasks_db"], tasks.APP_ID, tasks.VERSION) as db:
            view = read_adapter(tasks.TaskLedger, db)
            db.execute("BEGIN")
            try:
                summary = view.summary(as_of=now, limit=MAX_ROWS)
                result = {"total": summary["total"], "counts": summary["counts"],
                          "budget": summary["budget"], "concurrency": summary["concurrency"],
                          "items": [{"site_id": row["proposal"]["site_id"],
                                     "intent": row["proposal"]["intent"],
                                     **{k: row[k] for k in ("task_id","state","revision","attempts",
                                                           "max_attempts","updated_at","reason")}}
                                    for row in summary["items"]],
                          "limit": MAX_ROWS, "automatic_background_execution": False}
                db.execute("COMMIT")
                return result
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def overview(self, *, q="", site_type="", lifecycle="", site_id=None, now=None):
        opts = query_options(q,site_type,lifecycle,site_id)
        now = now or utc_now()
        with readonly(self.config["registry_db"], assets.APP_ID, assets.DB_VERSION) as db:
            view = read_adapter(assets.AssetStore, db, "conn")
            record = view.get_snapshot()
            snapshot = None
            if record is not None:
                snapshot = normalize(record["snapshot"])
                check(digest(snapshot) == record["digest"], "registry integrity mismatch")
            candidate_result = view.list_candidates(limit=MAX_ROWS)
            candidates = []
            for item in candidate_result["candidates"]:
                candidate = item["candidate"]
                candidates.append({"candidate_id": candidate["candidate_id"], "repository": candidate["repository"],
                                   "urls": candidate["urls"], "review_status": item["review_status"],
                                   "decision_registry_stale": item["decision_registry_stale"],
                                   "conflict_count": len(item["current_url_conflicts"]),
                                   "trust": item["trust"]})
        cards = [] if snapshot is None else [site_card(row,snapshot) for row in snapshot["sites"]]
        needle = q.casefold()
        filtered = [row for row in cards if (not needle or needle in
                    " ".join([row["site_id"],row["title"],*row["aliases"],*row["endpoints"]]).casefold())
                    and (not site_type or row["site_type"]==site_type)
                    and (not lifecycle or row["lifecycle"]==lifecycle)]
        selected = next((row for row in cards if row["site_id"]==site_id),None)
        if site_id is not None:
            check(selected is not None, "unknown canonical site")
        config = self.config
        preview = ({"state":"select-site","data":None} if config["preview_store"] and selected is None else
                   section(config["preview_store"], lambda:self._preview(site_id)))
        if snapshot is None:
            resource_view = {"state":"registry-unobserved","data":None}
            health_view = {"state":"registry-unobserved","data":None}
        else:
            resource_view = section(config["resources_db"],lambda:self._resources(snapshot,now))
            health_view = section(config["health_db"],lambda:self._health(snapshot,now,site_id))
        task_view = section(config["tasks_db"], lambda:self._tasks(now))
        task_view["total"] = task_view["data"]["total"] if task_view["data"] is not None else None
        return {"schema_version":"evesite-forge/operator-overview/v1","as_of":now,
                "scope":"operator-all-registered","read_only":True,
                "registry_revision":record["revision"] if record else 0,
                "statistics":statistics(snapshot) if snapshot is not None else None,
                "filters":opts,"site_types":sorted({r["site_type"] for r in cards}),
                "lifecycles":sorted({r["lifecycle"] for r in cards}),
                "matched_sites":len(filtered),"sites":filtered[:MAX_ROWS],"site_limit":MAX_ROWS,
                "selected_site":selected,"candidates":{"total":candidate_result["total"],"items":candidates,"limit":MAX_ROWS},
                "preview":preview,"release":section(config["release_db"],lambda:self._release(site_id)),
                "health":health_view,"resources":resource_view,"audit":section(config["governance_db"],self._audit),
                "tasks":task_view,
                "verified_production_release":None,"verified_live_websites":None,
                "external_execution_authorized":False}
