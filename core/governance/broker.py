"""K12 independent local capability broker, deny by default.

Operator key protects grant administration. Principal/executor identities must
come from a trusted transport, not an AI-provided claim. No remote execution.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import timedelta
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import sys

from core.discovery.engine import digest
from core.manifest.contract import load_json
from core.registry.model import identity
from core.release.planner import canonical_time, instant, key_check, load_key, utc_now
from core.storage.ledger import db_path, encode

APP_ID = 0x45534647
VERSION = 1
REQUEST = "evesite-forge/capability-request/v1"
GRANT = "evesite-forge/capability-grant/v1"
MAX_GRANT_SECONDS = 86400
MAX_TICKET_SECONDS = 120
MAX_USES = 100
HEX = re.compile(r"[0-9a-f]{64}")
# Only these local operations have an executor in K12. No generic shell, write,
# network, provider, credential, admin, payment or production capabilities.
OPERATIONS = {
    "registry.site.read": "L0",
    "preview.version.read": "L0",
    "preview.inspect": "L2",
    "wigl.synthetic.read": "L0",
}


class GovernanceError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise GovernanceError(reason)


def shape(value, keys, where):
    check(isinstance(value, dict) and set(value) == set(keys.split()),
          f"{where}: missing or unknown fields")


def integer(value, lo, hi, where):
    check(type(value) is int and lo <= value <= hi, f"{where}: integer outside bounds")
    return value


def hex_id(value, where):
    check(isinstance(value, str) and HEX.fullmatch(value), f"{where}: invalid identifier")
    return value


def now_text(value=None):
    value = value if value is not None else utc_now()
    instant(value)
    return value


def request(operation, site_id, target_id, binding):
    return normalize_request({"schema_version": REQUEST, "operation": operation,
                              "site_id": site_id, "target_id": target_id,
                              "binding_sha256": digest(binding)})


def normalize_request(value):
    shape(value, "schema_version operation site_id target_id binding_sha256", "request")
    check(value["schema_version"] == REQUEST, "unsupported request version")
    op = value["operation"]
    check(isinstance(op, str) and op in OPERATIONS, "operation disabled or unknown")
    identity(value["site_id"], "site_id")
    identity(value["target_id"], "target_id")
    hex_id(value["binding_sha256"], "binding_sha256")
    return dict(value)


def normalize_grant(value):
    shape(value, "schema_version principal_id executor_id request valid_from expires_at max_uses", "grant")
    check(value["schema_version"] == GRANT, "unsupported grant version")
    identity(value["principal_id"], "principal_id")
    identity(value["executor_id"], "executor_id")
    req = normalize_request(value["request"])
    start, end = instant(value["valid_from"]), instant(value["expires_at"])
    check(timedelta(0) < end - start <= timedelta(seconds=MAX_GRANT_SECONDS), "grant lifetime outside bounds")
    integer(value["max_uses"], 1, MAX_USES, "max_uses")
    return {**value, "request": req}


def secret_hash(value):
    return hashlib.sha256(value).hexdigest()


DDL = (
    "CREATE TABLE admin (singleton INTEGER PRIMARY KEY CHECK(singleton=1), key_hash TEXT NOT NULL)",
    """CREATE TABLE grants(
       grant_id TEXT PRIMARY KEY, body TEXT NOT NULL, body_sha256 TEXT NOT NULL,
       issued INTEGER NOT NULL DEFAULT 0, revoked_at TEXT)""",
    "CREATE TABLE disabled_principals(principal_id TEXT PRIMARY KEY, disabled_at TEXT NOT NULL)",
    """CREATE TABLE tickets(
       ticket_hash TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(grant_id),
       request_sha256 TEXT NOT NULL, issued_at TEXT NOT NULL, expires_at TEXT NOT NULL,
       consumed_at TEXT)""",
    """CREATE TABLE audit(
       seq INTEGER PRIMARY KEY, at TEXT NOT NULL, event TEXT NOT NULL, reason TEXT NOT NULL,
       principal_id TEXT, executor_id TEXT, grant_id TEXT, ticket_hash TEXT, request_sha256 TEXT)""",
)


class Broker:
    def __init__(self, path, *, create=False, operator_key=None):
        if create:
            key_check(operator_key)
        self.db = sqlite3.connect(db_path(path, create=create), timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if app == 0 and version == 0:
                    check(create, "broker not initialized")
                    check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                          "foreign database")
                    for statement in DDL:
                        self.db.execute(statement)
                    self.db.execute("INSERT INTO admin VALUES (1,?)", (secret_hash(operator_key),))
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={VERSION}")
                else:
                    check(app == APP_ID and version == VERSION, "unsupported broker database")
                    if create:
                        self._admin(operator_key)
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

    def _admin(self, key):
        key_check(key)
        row = self.db.execute("SELECT key_hash FROM admin WHERE singleton=1").fetchone()
        check(row is not None and hmac.compare_digest(row["key_hash"], secret_hash(key)),
              "operator authentication failed")

    def _event(self, at, event, reason, *, principal=None, executor=None, grant=None, ticket=None, req=None):
        self.db.execute("""INSERT INTO audit(at,event,reason,principal_id,executor_id,grant_id,ticket_hash,request_sha256)
            VALUES (?,?,?,?,?,?,?,?)""", (at,event,reason,principal,executor,grant,ticket,req))

    def _deny(self, at, event, reason, **refs):
        self._event(at, event, reason, **refs)
        return {"allowed": False, "reason": reason, "external_execution_authorized": False}

    def _grant(self, grant_id):
        row = self.db.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()
        if row is None:
            return None, None
        body = normalize_grant(json.loads(row["body"]))
        check(digest(body) == row["body_sha256"], "grant integrity mismatch")
        return row, body

    def _disabled(self, principal):
        return self.db.execute("SELECT 1 FROM disabled_principals WHERE principal_id=?",
                               (principal,)).fetchone() is not None

    def _active_reason(self, row, body, now):
        if row["revoked_at"] is not None:
            return "grant-revoked"
        if self._disabled(body["principal_id"]):
            return "principal-disabled"
        if not instant(body["valid_from"]) <= instant(now) < instant(body["expires_at"]):
            return "grant-inactive"
        return None

    def grant(self, value, *, operator_key, now=None):
        body, now = normalize_grant(value), now_text(now)
        check(instant(body["expires_at"]) > instant(now), "grant already expired")
        gid = secrets.token_hex(32)
        with self.transaction():
            self._admin(operator_key)
            check(not self._disabled(body["principal_id"]), "principal disabled")
            self.db.execute("INSERT INTO grants(grant_id,body,body_sha256) VALUES (?,?,?)",
                            (gid, encode(body), digest(body)))
            self._event(now,"grant-created","operator-approved",principal=body["principal_id"],
                        executor=body["executor_id"],grant=gid,req=digest(body["request"]))
        return {"grant_id": gid, "grant": body, "external_execution_authorized": False}

    def revoke(self, grant_id, *, operator_key, now=None):
        hex_id(grant_id, "grant_id")
        now = now_text(now)
        with self.transaction():
            self._admin(operator_key)
            row, body = self._grant(grant_id)
            check(row is not None, "unknown grant")
            changed = row["revoked_at"] is None
            if changed:
                self.db.execute("UPDATE grants SET revoked_at=? WHERE grant_id=?", (now,grant_id))
                self._event(now,"grant-revoked","operator-revocation",principal=body["principal_id"],
                            executor=body["executor_id"],grant=grant_id,req=digest(body["request"]))
            return {"grant_id":grant_id,"revoked":True,"changed":changed}

    def disable_principal(self, principal_id, *, operator_key, now=None):
        identity(principal_id,"principal_id")
        now = now_text(now)
        with self.transaction():
            self._admin(operator_key)
            changed = not self._disabled(principal_id)
            if changed:
                self.db.execute("INSERT INTO disabled_principals VALUES (?,?)", (principal_id,now))
                self._event(now,"principal-disabled","operator-revocation",principal=principal_id)
            return {"principal_id":principal_id,"disabled":True,"changed":changed}

    def issue(self, grant_id, req, *, principal_id, ttl_seconds=60, now=None):
        """Trusted mediator requests a ticket for an authenticated principal.

        The quota is spent at issuance (including expiry/failed consumption);
        no unbounded outstanding tickets or automatic refund.
        """
        hex_id(grant_id, "grant_id")
        identity(principal_id, "principal_id")
        req, now = normalize_request(req), now_text(now)
        integer(ttl_seconds, 1, MAX_TICKET_SECONDS, "ticket TTL")
        refs = {"principal":principal_id,"grant":grant_id,"req":digest(req)}
        with self.transaction():
            row, body = self._grant(grant_id)
            if row is None:
                return self._deny(now,"issue-denied","unknown-grant",**refs)
            if body["principal_id"] != principal_id:
                return self._deny(now,"issue-denied","principal-mismatch",**refs)
            if body["request"] != req:
                return self._deny(now,"issue-denied","request-mismatch",**refs)
            reason = self._active_reason(row,body,now)
            if reason:
                return self._deny(now,"issue-denied",reason,**refs)
            if row["issued"] >= body["max_uses"]:
                return self._deny(now,"issue-denied","quota-exhausted",**refs)
            token = secrets.token_hex(32)
            th = secret_hash(bytes.fromhex(token))
            expiry = canonical_time(min(instant(body["expires_at"]),instant(now)+timedelta(seconds=ttl_seconds)))
            self.db.execute("INSERT INTO tickets VALUES (?,?,?,?,?,NULL)",
                            (th,grant_id,refs["req"],now,expiry))
            self.db.execute("UPDATE grants SET issued=issued+1 WHERE grant_id=?", (grant_id,))
            self._event(now,"ticket-issued","scoped-ticket",executor=body["executor_id"],ticket=th,**refs)
            return {"allowed":True,"ticket":token,"expires_at":expiry,"executor_id":body["executor_id"],
                    "request_sha256":refs["req"],"external_execution_authorized":False}

    def consume(self, ticket, req, *, principal_id, executor_id, now=None):
        """Atomically consume once, rechecking live grant/identity/scope."""
        hex_id(ticket,"ticket")
        identity(principal_id,"principal_id")
        identity(executor_id,"executor_id")
        req, now = normalize_request(req), now_text(now)
        th = secret_hash(bytes.fromhex(ticket))
        refs = {"principal":principal_id,"executor":executor_id,"ticket":th,"req":digest(req)}
        with self.transaction():
            item = self.db.execute("SELECT * FROM tickets WHERE ticket_hash=?", (th,)).fetchone()
            if item is None:
                return self._deny(now,"consume-denied","unknown-ticket",**refs)
            refs["grant"] = item["grant_id"]
            row, body = self._grant(item["grant_id"])
            check(row is not None, "ticket grant missing")
            if item["consumed_at"] is not None:
                return self._deny(now,"consume-denied","ticket-already-consumed",**refs)
            if body["principal_id"] != principal_id or body["executor_id"] != executor_id:
                return self._deny(now,"consume-denied","identity-mismatch",**refs)
            if body["request"] != req or item["request_sha256"] != refs["req"]:
                return self._deny(now,"consume-denied","request-mismatch",**refs)
            reason = self._active_reason(row,body,now)
            if reason:
                return self._deny(now,"consume-denied",reason,**refs)
            if not instant(item["issued_at"]) <= instant(now) < instant(item["expires_at"]):
                return self._deny(now,"consume-denied","ticket-inactive",**refs)
            self.db.execute("UPDATE tickets SET consumed_at=? WHERE ticket_hash=?", (now,th))
            self._event(now,"ticket-consumed","local-operation-permitted",**refs)
            return {"allowed":True,"reason":"local-operation-permitted","grant_id":item["grant_id"],
                    "request_sha256":refs["req"],"external_execution_authorized":False}

    def audit(self, *, operator_key, limit=100, offset=0):
        integer(limit,1,500,"limit")
        integer(offset,0,2**63-1,"offset")
        with self.transaction():
            self._admin(operator_key)
            return [dict(row) for row in self.db.execute("SELECT * FROM audit ORDER BY seq DESC LIMIT ? OFFSET ?",
                                                        (limit,offset))]

    def inspect_grant(self, grant_id, *, operator_key):
        hex_id(grant_id,"grant_id")
        with self.transaction():
            self._admin(operator_key)
            row, body = self._grant(grant_id)
            check(row is not None,"unknown grant")
            return {"grant_id":grant_id,"grant":body,"issued":row["issued"],"revoked_at":row["revoked_at"],
                    "principal_disabled":self._disabled(body["principal_id"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True,type=Path)
    parser.add_argument("--operator-key-file",required=True,type=Path)
    sub = parser.add_subparsers(dest="command",required=True)
    sub.add_parser("init")
    sub.add_parser("grant").add_argument("file",type=Path)
    sub.add_parser("revoke").add_argument("grant_id")
    sub.add_parser("disable-principal").add_argument("principal_id")
    sub.add_parser("inspect-grant").add_argument("grant_id")
    audit = sub.add_parser("audit")
    audit.add_argument("--limit",type=int,default=100)
    audit.add_argument("--offset",type=int,default=0)
    args = parser.parse_args(argv)
    try:
        key = load_key(args.operator_key_file)
        with Broker(args.db,create=args.command=="init",operator_key=key if args.command=="init" else None) as broker:
            if args.command=="init":
                result={"initialized":True,"operations":OPERATIONS,"external_execution_authorized":False}
            elif args.command=="grant":
                result=broker.grant(load_json(args.file),operator_key=key)
            elif args.command=="revoke":
                result=broker.revoke(args.grant_id,operator_key=key)
            elif args.command=="disable-principal":
                result=broker.disable_principal(args.principal_id,operator_key=key)
            elif args.command=="inspect-grant":
                result=broker.inspect_grant(args.grant_id,operator_key=key)
            else:
                result=broker.audit(operator_key=key,limit=args.limit,offset=args.offset)
        print(json.dumps(result,ensure_ascii=True,sort_keys=True,indent=2))
        return 0
    except (OSError,ValueError,KeyError,TypeError,RecursionError,sqlite3.Error) as exc:
        print(f"governance request rejected ({type(exc).__name__})",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
