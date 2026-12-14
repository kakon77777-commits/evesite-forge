"""K16 private task ledger. Explicit operator review and single-step dispatch.

No background worker, model calls, payment, live health probes or provider writes.
An interrupted attempt is ambiguous and escalated, never silently replayed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import timedelta
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sqlite3
import sys

from core.discovery.engine import digest
from core.governance import broker as b
from core.manager import contract as c
from core.manifest.contract import load_json
from core.registry.model import identity
from core.release.planner import canonical_time, load_key, key_check
from core.storage.ledger import db_path, encode
from core.tasks import model as m

APP_ID = 0x45534654
VERSION = 2

RECONCILIATION_DDL = """CREATE TABLE reconciliations(
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id), recorded_at TEXT NOT NULL,
    actor_ref TEXT NOT NULL, reason TEXT NOT NULL)"""

DDL = (
    "CREATE TABLE settings(singleton INTEGER PRIMARY KEY CHECK(singleton=1), key_hash TEXT NOT NULL, policy TEXT NOT NULL, policy_sha256 TEXT NOT NULL)",
    """CREATE TABLE tasks(
       task_id TEXT PRIMARY KEY, proposal TEXT NOT NULL, subject TEXT NOT NULL,
       event_key TEXT, state TEXT NOT NULL, revision INTEGER NOT NULL,
       created_at TEXT NOT NULL, updated_at TEXT NOT NULL, max_attempts INTEGER,
       attempts INTEGER NOT NULL DEFAULT 0, not_before TEXT, deadline TEXT,
       claim_id TEXT, lease_until TEXT, reason TEXT NOT NULL,
       result_sha256 TEXT)""",
    """CREATE TABLE events(
       event_key TEXT PRIMARY KEY, event_sha256 TEXT NOT NULL, body TEXT NOT NULL,
       task_id TEXT NOT NULL REFERENCES tasks(task_id))""",
    """CREATE TABLE attempts(
       claim_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
       attempt INTEGER NOT NULL, started_at TEXT NOT NULL, day TEXT NOT NULL,
       finished_at TEXT, outcome TEXT, result_sha256 TEXT,
       UNIQUE(task_id,attempt))""",
    "CREATE INDEX attempt_day ON attempts(day)",
    RECONCILIATION_DDL,
    """CREATE TABLE transitions(
       seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(task_id),
       revision INTEGER NOT NULL, at TEXT NOT NULL, previous_state TEXT,
       state TEXT NOT NULL, actor_ref TEXT NOT NULL, reason TEXT NOT NULL,
       UNIQUE(task_id,revision))""",
)


class TaskLedger:
    def __init__(self, path, *, create=False, operator_key=None, policy=None):
        if create:
            key_check(operator_key)
            policy = m.policy(policy)
        self.db = sqlite3.connect(db_path(path, create=create), timeout=5, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            with self.transaction():
                app = self.db.execute("PRAGMA application_id").fetchone()[0]
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if app == 0 and version == 0:
                    m.check(create, "task ledger not initialized")
                    m.check(not self.db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall(),
                            "foreign database")
                    for statement in DDL:
                        self.db.execute(statement)
                    self.db.execute("INSERT INTO settings VALUES (1,?,?,?)",
                                    (hashlib.sha256(operator_key).hexdigest(), encode(policy), digest(policy)))
                    self.db.execute(f"PRAGMA application_id={APP_ID}")
                    self.db.execute(f"PRAGMA user_version={VERSION}")
                else:
                    m.check(app == APP_ID and version in (1, VERSION), "unsupported task database")
                    if version == 1:
                        # Existing v1 tasks and policy bytes remain unchanged.
                        self.db.execute(RECONCILIATION_DDL)
                        self.db.execute(f"PRAGMA user_version={VERSION}")
                    if create:
                        self._admin(operator_key)
                        m.check(self._policy() == policy, "existing task policy differs")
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

    def _policy(self):
        row = self.db.execute("SELECT policy,policy_sha256 FROM settings WHERE singleton=1").fetchone()
        value = m.policy(json.loads(row["policy"]))
        m.check(digest(value) == row["policy_sha256"], "task policy integrity mismatch")
        return value

    def _admin(self, key):
        key_check(key)
        row = self.db.execute("SELECT key_hash FROM settings WHERE singleton=1").fetchone()
        m.check(row is not None and hmac.compare_digest(row["key_hash"], hashlib.sha256(key).hexdigest()),
                "operator authentication failed")

    def _row(self, task_id):
        b.hex_id(task_id, "task_id")
        row = self.db.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        m.check(row is not None, "unknown task")
        return row

    def _record(self, row):
        proposal, subject = json.loads(row["proposal"]), json.loads(row["subject"])
        m.check(digest({k:v for k,v in proposal.items() if k!="proposal_id"}) == proposal["proposal_id"]
                and m.task_identity(proposal, subject, row["event_key"]) == row["task_id"],
                "task subject integrity mismatch")
        m.check(row["state"] in m.STATES, "invalid stored task state")
        last = self.db.execute("""SELECT state,revision FROM transitions WHERE task_id=?
             ORDER BY revision DESC LIMIT 1""", (row["task_id"],)).fetchone()
        m.check(last is not None and last["state"] == row["state"] and last["revision"] == row["revision"],
                "task transition integrity mismatch")
        return {"schema_version": m.TASK, "task_id": row["task_id"],
                "proposal": proposal, "subject": subject, "event_key": row["event_key"],
                **{k:row[k] for k in ("state","revision","created_at","updated_at","max_attempts","attempts",
                                       "not_before","deadline","lease_until","reason","result_sha256")},
                "external_execution_authorized": False, "deployed": False}

    def get(self, task_id):
        return self._record(self._row(task_id))

    def _transition(self, row, state, reason, actor, now, **updates):
        m.check(now >= row["updated_at"], "task clock regression")
        allowed = {"proposed":{"queued","escalated","rejected","cancelled"},
                   "queued":{"running","escalated","cancelled"},
                   "retry-wait":{"running","escalated","cancelled"},
                   "running":{"succeeded","retry-wait","escalated"}}
        m.check(state in allowed.get(row["state"],set()), "invalid task transition")
        rev = row["revision"] + 1
        vals = {"state":state,"revision":rev,"updated_at":now,"reason":reason,**updates}
        # Column names are supplied only by fixed internal call sites.
        self.db.execute("UPDATE tasks SET "+",".join(k+"=?" for k in vals)+" WHERE task_id=?",
                        (*vals.values(),row["task_id"]))
        self.db.execute("INSERT INTO transitions(task_id,revision,at,previous_state,state,actor_ref,reason) VALUES (?,?,?,?,?,?,?)",
                        (row["task_id"],rev,now,row["state"],state,actor,reason))
        return self.get(row["task_id"])

    def _insert(self, proposal, subject, event_key, now):
        tid = m.task_identity(proposal,subject,event_key)
        row = self.db.execute("SELECT * FROM tasks WHERE task_id=?",(tid,)).fetchone()
        if row is not None:
            return {**self._record(row),"created":False}
        m.check(self.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] < m.MAX_TASKS,
                "task capacity exhausted")
        self.db.execute("""INSERT INTO tasks(task_id,proposal,subject,event_key,state,revision,created_at,updated_at,reason)
            VALUES (?,?,?,?,'proposed',1,?,?,'awaiting-review')""",
            (tid,encode(proposal),encode(subject),event_key,now,now))
        self.db.execute("INSERT INTO transitions(task_id,revision,at,previous_state,state,actor_ref,reason) VALUES (?,?,?,NULL,?,?,?)",
                        (tid,1,now,"proposed",subject["principal_id"],"awaiting-review"))
        return {**self.get(tid),"created":True}

    def submit(self, gateway, proposal, *, now=None):
        """Trusted host intake, never directly available as an AI tool."""
        now=b.now_text(now)
        subject=gateway.task_subject(proposal)
        with self.transaction():
            return self._insert(proposal,subject,None,now)

    def ingest_event(self, gateway, value, *, now=None):
        """Explicit host-submitted event, not an authenticated remote sensor."""
        now=b.now_text(now)
        value=m.event(value)
        m.check(b.instant(value["occurred_at"]) <= b.instant(now),"future event")
        proposal=m.proposal_from_event(gateway,value)
        subject=gateway.task_subject(proposal)
        event_key=digest({"source_id":value["source_id"],"event_id":value["event_id"]})
        with self.transaction():
            old=self.db.execute("SELECT * FROM events WHERE event_key=?",(event_key,)).fetchone()
            if old is not None:
                m.check(old["event_sha256"]==digest(value) and old["body"]==encode(value)
                        and old["task_id"]==m.task_identity(proposal,subject,event_key),
                        "event identity conflict")
                return {**self.get(old["task_id"]),"created":False}
            rec=self._insert(proposal,subject,event_key,now)
            self.db.execute("INSERT INTO events VALUES (?,?,?,?)",
                            (event_key,digest(value),encode(value),rec["task_id"]))
            return rec

    def review(self, task_id, review, *, operator_key, actor_ref, now=None):
        now=b.now_text(now)
        identity(actor_ref,"actor_ref")
        review=m.review(review,now)
        with self.transaction():
            self._admin(operator_key)
            row=self._row(task_id)
            rec=self._record(row)
            m.check(row["state"]=="proposed" and row["revision"]==review["expected_revision"],
                    "stale or non-proposed task")
            if review["decision"]=="reject":
                return self._transition(row,"rejected","operator-rejected",actor_ref,now)
            if not m.executable(rec["proposal"]):
                return self._transition(row,"escalated","intent-not-executable",actor_ref,now)
            return self._transition(row,"queued","operator-reviewed",actor_ref,now,
                                    max_attempts=review["max_attempts"],not_before=review["not_before"],
                                    deadline=review["deadline"])

    def cancel(self, task_id, *, expected_revision, operator_key, actor_ref, now=None):
        now=b.now_text(now)
        b.integer(expected_revision,1,2**63-1,"revision")
        identity(actor_ref,"actor_ref")
        with self.transaction():
            self._admin(operator_key)
            row=self._row(task_id)
            m.check(row["revision"]==expected_revision and row["state"] in ("proposed","queued","retry-wait"),
                    "stale or noncancellable task")
            return self._transition(row,"cancelled","operator-cancelled",actor_ref,now)

    def _recover(self, now):
        changes=[]
        rows=self.db.execute("""SELECT * FROM tasks WHERE
            (state='running' AND (lease_until<=? OR deadline<=?)) OR
            (state IN ('queued','retry-wait') AND deadline<=?) ORDER BY task_id""",(now,now,now)).fetchall()
        for row in rows:
            if row["state"]=="running":
                self.db.execute("UPDATE attempts SET finished_at=?,outcome='ambiguous' WHERE claim_id=? AND finished_at IS NULL",
                                (now,row["claim_id"]))
                reason="attempt-outcome-unknown"
            else:
                reason="task-deadline-expired"
            changes.append(self._transition(row,"escalated",reason,"scheduler",now,claim_id=None,lease_until=None))
        return changes

    def recover(self, *, now=None):
        with self.transaction():
            return self._recover(b.now_text(now))

    def claim(self, gateway, *, now=None):
        """Reserve one attempt atomically; no automatic external action.

        Only the same authenticated host subject can claim its task. Daily
        attempts are spent before dispatch and never refunded.
        """
        now=b.now_text(now)
        with self.transaction():
            self._recover(now)
            policy=self._policy()
            spent=self.db.execute("SELECT COUNT(*) FROM attempts WHERE day=?",(now[:10],)).fetchone()[0]
            if spent>=policy["daily_attempt_limit"]:
                return {"status":"budget-exhausted","claim":None}
            running = [self._record(row)["proposal"]["site_id"] for row in
                       self.db.execute("SELECT * FROM tasks WHERE state='running'").fetchall()]
            limit = policy.get("max_parallel_sites",1)
            blocked = self._quarantined_sites()
            skipped = False
            rows=self.db.execute("""SELECT * FROM tasks WHERE state IN ('queued','retry-wait')
                AND not_before<=? AND deadline>? ORDER BY not_before,created_at,task_id""",(now,now)).fetchall()
            for row in rows:
                rec=self._record(row)
                try:
                    subject=gateway.task_subject(rec["proposal"])
                except (ValueError,KeyError,TypeError):
                    continue
                if subject!=rec["subject"]:
                    continue
                m.check(m.executable(rec["proposal"]) and row["attempts"]<row["max_attempts"],
                        "invalid queued task")
                # Site exclusivity and global budget checked under the same
                # SQLite writer lock, across all compliant host connections.
                sid = rec["proposal"]["site_id"]
                if sid in blocked or sid in running or len(running) >= limit:
                    skipped = True
                    continue
                cid=secrets.token_hex(32)
                lease=canonical_time(min(b.instant(row["deadline"]),b.instant(now)+timedelta(seconds=policy["lease_seconds"])))
                attempt=row["attempts"]+1
                self.db.execute("INSERT INTO attempts(claim_id,task_id,attempt,started_at,day) VALUES (?,?,?,?,?)",
                                (cid,row["task_id"],attempt,now,now[:10]))
                claimed=self._transition(row,"running","attempt-reserved","scheduler",now,
                                         attempts=attempt,claim_id=cid,lease_until=lease)
                return {"status":"claimed","claim":{"task":claimed,"claim_id":cid}}
            return {"status":"busy" if skipped else "idle","claim":None}

    def _quarantined_sites(self):
        rows=self.db.execute("""SELECT t.* FROM tasks t LEFT JOIN reconciliations r USING(task_id)
            WHERE t.state='escalated' AND t.reason='attempt-outcome-unknown' AND r.task_id IS NULL""").fetchall()
        return {self._record(row)["proposal"]["site_id"] for row in rows}

    def reconcile_ambiguous(self, task_id, *, expected_revision, operator_key, actor_ref, now=None):
        """Operator confirms former worker is stopped and outcome investigated.

        No success is inferred, no task requeued, and no budget refunded.
        """
        now=b.now_text(now)
        b.integer(expected_revision,1,2**63-1,"revision")
        identity(actor_ref,"actor_ref")
        with self.transaction():
            self._admin(operator_key)
            row=self._row(task_id)
            rec=self._record(row)
            m.check(row["revision"]==expected_revision and row["state"]=="escalated"
                    and row["reason"]=="attempt-outcome-unknown","not a matching ambiguous task")
            m.check(now>=row["updated_at"],"reconciliation clock regression")
            prior=self.db.execute("SELECT * FROM reconciliations WHERE task_id=?",(task_id,)).fetchone()
            if prior is None:
                self.db.execute("INSERT INTO reconciliations VALUES (?,?,?,?)",
                                (task_id,now,actor_ref,"operator-confirmed-worker-stopped"))
            return {"task_id":task_id,"site_id":rec["proposal"]["site_id"],
                    "created":prior is None,"state":"escalated",
                    "verified_outcome":None,"execution_authorized":False}

    def finish(self, task_id, claim_id, response, *, now=None):
        """Trusted dispatcher completion only. No raw result bodies persisted."""
        b.hex_id(claim_id,"claim_id")
        now=b.now_text(now)
        with self.transaction():
            row=self._row(task_id)
            m.check(row["state"]=="running" and row["claim_id"]==claim_id,"stale task claim")
            if now>=row["lease_until"] or now>=row["deadline"]:
                self._recover(now)
                return self.get(task_id)
            m.check(now>=row["updated_at"],"task clock regression")
            b.shape(response,"schema_version request_id status result reason external_execution_authorized deployed","tool response")
            m.check(response["schema_version"]==c.RESPONSE and response["request_id"]=="t-"+claim_id[:60]
                    and response["external_execution_authorized"] is False and response["deployed"] is False,
                    "response binding mismatch")
            status=response["status"]
            m.check(status in ("ok","denied","rejected","failed"),"invalid response status")
            m.check((status=="ok" and isinstance(response["result"],dict) and response["reason"] is None)
                    or (status!="ok" and response["result"] is None and isinstance(response["reason"],str)),
                    "invalid response shape")
            if status=="ok":
                m.check(response["result"].get("site_id")==self._record(row)["proposal"]["site_id"],
                        "response site mismatch")
                state,reason="succeeded","local-tool-completed"
            elif status=="failed" and response["reason"]=="operation-unavailable" and row["attempts"]<row["max_attempts"]:
                due=canonical_time(b.instant(now)+timedelta(seconds=self._policy()["retry_delay_seconds"]))
                if due<row["deadline"]:
                    state,reason="retry-wait","bounded-local-retry"
                else:
                    state,reason="escalated","retry-window-exhausted"
            else:
                state,reason="escalated",("capability-or-request-denied" if status in ("denied","rejected")
                                          else "attempt-budget-or-operation-failed")
            fingerprint=digest(response)
            self.db.execute("UPDATE attempts SET finished_at=?,outcome=?,result_sha256=? WHERE claim_id=?",
                            (now,status,fingerprint,claim_id))
            updates={"claim_id":None,"lease_until":None,"result_sha256":fingerprint}
            if state=="retry-wait":
                updates["not_before"]=due
            return self._transition(row,state,reason,"scheduler",now,**updates)

    def summary(self, *, as_of=None, limit=50):
        now=b.now_text(as_of)
        b.integer(limit,1,500,"limit")
        policy=self._policy()
        counts={state:0 for state in m.STATES}
        for row in self.db.execute("SELECT state,COUNT(*) AS n FROM tasks GROUP BY state"):
            m.check(row["state"] in counts,"invalid task state")
            counts[row["state"]]=row["n"]
        rows=self.db.execute("SELECT * FROM tasks ORDER BY updated_at DESC,task_id LIMIT ?",(limit,)).fetchall()
        spent=self.db.execute("SELECT COUNT(*) FROM attempts WHERE day=?",(now[:10],)).fetchone()[0]
        return {"total":sum(counts.values()),"counts":counts,"items":[self._record(row) for row in rows],
                "limit":limit,"budget":{"day_utc":now[:10],"attempt_limit":policy["daily_attempt_limit"],
                                        "attempts_spent":spent,"remaining":max(0,policy["daily_attempt_limit"]-spent)},
                "concurrency":{"max_parallel_sites":policy.get("max_parallel_sites",1),
                               "running":counts["running"],
                               "quarantined_site_ids":sorted(self._quarantined_sites())},
                "as_of":now,"automatic_background_execution":False,"external_execution_authorized":False}

    def history(self, task_id, *, limit=100):
        self.get(task_id)
        b.integer(limit,1,500,"limit")
        return [dict(row) for row in self.db.execute("""SELECT revision,at,previous_state,state,actor_ref,reason
            FROM transitions WHERE task_id=? ORDER BY revision DESC LIMIT ?""",(task_id,limit))]


def run_once(ledger, gateway, *, clock=None):
    """One explicit host step. Unexpected interruption leaves a recoverable claim."""
    clock=clock or b.utc_now
    selected=ledger.claim(gateway,now=clock())
    if selected["claim"] is None:
        return selected
    task=selected["claim"]["task"]
    cid=selected["claim"]["claim_id"]
    proposal=task["proposal"]
    # Recheck task deadline immediately before local execution. K12 independently
    # validates grant lifetime at ticket issue and consumption.
    now=clock()
    if now>=task["lease_until"] or now>=task["deadline"]:
        ledger.recover(now=now)
        return {"status":"completed","task":ledger.get(task["task_id"])}
    response=gateway.invoke({"schema_version":c.REQUEST,"request_id":"t-"+cid[:60],
                             "tool":m.INTENT_TOOL[proposal["intent"]],
                             "arguments":{"handle":proposal["subject_handle"]}})
    return {"status":"completed","task":ledger.finish(task["task_id"],cid,response,now=clock())}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,required=True)
    sub=parser.add_subparsers(dest="command",required=True)
    init=sub.add_parser("init")
    init.add_argument("--policy",type=Path,required=True)
    init.add_argument("--operator-key-file",type=Path,required=True)
    sub.add_parser("summary")
    sub.add_parser("task").add_argument("task_id")
    sub.add_parser("history").add_argument("task_id")
    sub.add_parser("recover")
    for name in ("review","cancel","reconcile-ambiguous"):
        cmd=sub.add_parser(name)
        cmd.add_argument("task_id")
        cmd.add_argument("--operator-key-file",type=Path,required=True)
        cmd.add_argument("--actor",required=True)
        if name=="review":
            cmd.add_argument("--review",type=Path,required=True)
        else:
            cmd.add_argument("--expected-revision",type=int,required=True)
    args=parser.parse_args(argv)
    try:
        key=load_key(args.operator_key_file) if hasattr(args,"operator_key_file") else None
        with TaskLedger(args.db,create=args.command=="init",operator_key=key,
                        policy=load_json(args.policy) if args.command=="init" else None) as ledger:
            if args.command=="init":
                result={"initialized":True,"automatic_background_execution":False}
            elif args.command=="summary":
                result=ledger.summary()
            elif args.command=="task":
                result=ledger.get(args.task_id)
            elif args.command=="history":
                result=ledger.history(args.task_id)
            elif args.command=="recover":
                result={"escalated":ledger.recover()}
            elif args.command=="review":
                result=ledger.review(args.task_id,load_json(args.review),operator_key=key,actor_ref=args.actor)
            elif args.command=="cancel":
                result=ledger.cancel(args.task_id,expected_revision=args.expected_revision,operator_key=key,actor_ref=args.actor)
            else:
                result=ledger.reconcile_ambiguous(args.task_id,expected_revision=args.expected_revision,
                                                   operator_key=key,actor_ref=args.actor)
        print(json.dumps(result,ensure_ascii=True,sort_keys=True,indent=2))
        return 0
    except (OSError,ValueError,KeyError,TypeError,RecursionError,sqlite3.Error) as exc:
        print(f"task request rejected ({type(exc).__name__})",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
