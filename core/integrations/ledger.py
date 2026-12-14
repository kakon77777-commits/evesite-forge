"""K14 private append-only exchange packet ledger and explicit local CLI."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import sys

from core.discovery.engine import digest
from core.manifest.contract import load_json
from core.storage.ledger import db_path, encode
from core.registry.model import identity
from core.integrations import exchange as m

APP_ID=0x45534649
VERSION=1
MAX_QUERY=1000


class ExchangeLedger:
    def __init__(self,path,*,create=False):
        self.db=sqlite3.connect(db_path(path,create=create),timeout=5,isolation_level=None)
        self.db.row_factory=sqlite3.Row
        try:
            self.db.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                app=self.db.execute("PRAGMA application_id").fetchone()[0]
                version=self.db.execute("PRAGMA user_version").fetchone()[0]
                if app==0 and version==0:
                    m.check(create,"exchange ledger not initialized")
                    m.check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                            "foreign database")
                    self.db.execute("""CREATE TABLE packets(
                        seq INTEGER PRIMARY KEY, packet_id TEXT NOT NULL UNIQUE,
                        issuer_id TEXT NOT NULL, registry_sha256 TEXT NOT NULL, policy_sha256 TEXT NOT NULL,
                        observed_at TEXT NOT NULL, actor_ref TEXT NOT NULL, body TEXT NOT NULL)""")
                    self.db.execute("CREATE INDEX exchange_scope ON packets(registry_sha256,policy_sha256,observed_at)")
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={VERSION}")
                else:
                    m.check(app==APP_ID and version==VERSION,"unsupported exchange database")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self,*_):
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

    def save(self,registry,policy,packet,*,actor_ref):
        identity(actor_ref,"actor_ref")
        canonical=m.packet_for(registry,policy,packet)
        pid,body=digest(canonical),encode(canonical)
        with self.transaction():
            row=self.db.execute("SELECT body FROM packets WHERE packet_id=?",(pid,)).fetchone()
            if row is not None:
                m.check(row["body"]==body,"packet digest collision")
                created=False
            else:
                self.db.execute("""INSERT INTO packets(packet_id,issuer_id,registry_sha256,policy_sha256,observed_at,actor_ref,body)
                    VALUES (?,?,?,?,?,?,?)""",(pid,canonical["issuer_id"],canonical["registry_sha256"],
                    canonical["policy_sha256"],canonical["observed_at"],actor_ref,body))
                created=True
            return {"packet_id":pid,"created":created,"record_count":len(canonical["records"]),
                    "trust":"unattested-exchange","registry_mutated":False,"grants_authority":False}

    def _verified(self,row):
        value=json.loads(row["body"])
        m.check(digest(value)==row["packet_id"] and all(value[k]==row[k] for k in
                ("issuer_id","registry_sha256","policy_sha256","observed_at")),"packet integrity mismatch")
        return value

    def get(self,packet_id):
        m.sha(packet_id,"packet_id")
        row=self.db.execute("SELECT * FROM packets WHERE packet_id=?",(packet_id,)).fetchone()
        m.check(row is not None,"unknown packet")
        return {"packet_id":packet_id,"actor_ref":row["actor_ref"],"packet":self._verified(row),
                "trust":"unattested-exchange"}

    def history(self,*,limit=100,offset=0):
        m.check(type(limit) is int and 1<=limit<=500 and type(offset) is int and 0<=offset<=2**63-1,
                "invalid history bounds")
        return [dict(r) for r in self.db.execute("""SELECT packet_id,issuer_id,registry_sha256,policy_sha256,observed_at,actor_ref
            FROM packets ORDER BY seq DESC LIMIT ? OFFSET ?""",(limit,offset))]

    def current_packets(self,registry,policy,*,as_of,max_age_seconds):
        registry,policy=m.policy_for(registry,policy)
        from datetime import timedelta
        from core.release.planner import canonical_time
        m.check(type(max_age_seconds) is int and 60<=max_age_seconds<=86400*30,"invalid freshness bound")
        cutoff=canonical_time(m.instant(as_of)-timedelta(seconds=max_age_seconds))
        rows=self.db.execute("""SELECT * FROM packets WHERE registry_sha256=? AND policy_sha256=?
            AND observed_at>? AND observed_at<=? ORDER BY observed_at,seq LIMIT ?""",
            (digest(registry),digest(policy),cutoff,as_of,MAX_QUERY+1)).fetchall()
        m.check(len(rows)<=MAX_QUERY,"fresh packet query exceeds bound; narrow scope")
        return [self._verified(row) for row in rows]

    def candidates(self,registry,policy,*,as_of=None,max_age_seconds=86400):
        as_of=as_of or m.utc_now()
        values=self.current_packets(registry,policy,as_of=as_of,max_age_seconds=max_age_seconds)
        return m.candidates(registry,policy,values,as_of=as_of,max_age_seconds=max_age_seconds)

    def reviews(self,registry,policy,plan,*,as_of=None,max_age_seconds=86400):
        as_of=as_of or m.utc_now()
        values=self.current_packets(registry,policy,as_of=as_of,max_age_seconds=max_age_seconds)
        return m.review_summary(registry,policy,values,plan,as_of=as_of,max_age_seconds=max_age_seconds)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("init")
    sub.add_parser("history")
    sub.add_parser("packet").add_argument("packet_id")
    for action in ("adapt-catalog","save","candidates","review-status","handoff"):
        cmd=sub.add_parser(action)
        cmd.add_argument("--registry",type=Path,required=True)
        cmd.add_argument("--policy",type=Path,required=True)
        if action=="adapt-catalog":
            cmd.add_argument("--catalog",type=Path,required=True)
            cmd.add_argument("--issuer",required=True)
            cmd.add_argument("--observed-at",required=True)
        elif action=="save":
            cmd.add_argument("--packet",type=Path,required=True)
            cmd.add_argument("--actor",required=True)
        elif action=="handoff":
            cmd.add_argument("--issuer",required=True)
            cmd.add_argument("--site",required=True)
            cmd.add_argument("--plan",type=Path)
        else:
            cmd.add_argument("--as-of")
            cmd.add_argument("--max-age-seconds",type=int,default=86400)
            if action=="review-status":
                cmd.add_argument("--plan",type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        with ExchangeLedger(args.db,create=args.command=="init") as store:
            cmd=args.command
            if cmd=="init":
                result={"initialized":True,"scope":"private-unattested-exchange"}
            elif cmd=="history":
                result=store.history()
            elif cmd=="packet":
                result=store.get(args.packet_id)
            else:
                registry,policy=load_json(args.registry),load_json(args.policy)
                if cmd=="adapt-catalog":
                    result=m.adapt_catalog(registry,policy,args.issuer,load_json(args.catalog),observed_at=args.observed_at)
                elif cmd=="save":
                    result=store.save(registry,policy,load_json(args.packet),actor_ref=args.actor)
                elif cmd=="handoff":
                    result=m.handoff(registry,policy,args.issuer,args.site,plan=load_json(args.plan) if args.plan else None)
                elif cmd=="candidates":
                    result=store.candidates(registry,policy,as_of=args.as_of,max_age_seconds=args.max_age_seconds)
                else:
                    result=store.reviews(registry,policy,load_json(args.plan),as_of=args.as_of,max_age_seconds=args.max_age_seconds)
        print(json.dumps(result,ensure_ascii=True,sort_keys=True,indent=2))
        return 0
    except (OSError,ValueError,KeyError,TypeError,RecursionError,sqlite3.Error) as exc:
        print(f"exchange request rejected ({type(exc).__name__})",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
