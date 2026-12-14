import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.governance import broker as b, executor as e
from core.manager import gateway as w, contract as c
from core.tasks import model as m, ledger as l
from core.storage.ledger import AssetStore
from core.manifest.contract import load_json

AT="2026-12-15T01:00:00Z"
LATER="2026-12-15T01:00:30Z"
EXPIRED="2026-12-15T01:01:00Z"
END="2026-12-15T02:00:00Z"
KEY=b"synthetic-governance-test-key"*2
TASK_KEY=b"synthetic-task-test-key"*2
POLICY={"schema_version":m.POLICY,"daily_attempt_limit":10,"lease_seconds":60,"retry_delay_seconds":30}


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.assets=AssetStore(self.root/"assets.sqlite3",create=True)
        self.addCleanup(self.assets.close)
        self.assets.save_snapshot(load_json(ROOT/"examples/registry/synthetic-registry.json"),
                                  expected_revision=0,actor_ref="test-operator")
        self.broker=b.Broker(self.root/"broker.sqlite3",create=True,operator_key=KEY)
        self.addCleanup(self.broker.close)
        self.executor=e.LocalExecutor(self.broker,executor_id="test-executor")
        req,_=e.registry_input(self.assets,"research-a",1,target_id="registry-local")
        self.gid=self.broker.grant({"schema_version":b.GRANT,"principal_id":"test-manager",
              "executor_id":"test-executor","request":req,"valid_from":AT,"expires_at":END,"max_uses":20},
              operator_key=KEY,now=AT)["grant_id"]
        self.clock=AT
        self.gateway=self.make_gateway()
        self.path=self.root/"tasks.sqlite3"
        self.ledger=l.TaskLedger(self.path,create=True,operator_key=TASK_KEY,policy=POLICY)
        self.addCleanup(self.ledger.close)

    def make_gateway(self,principal="test-manager",session="test-session"):
        gateway=w.ManagerGateway(self.broker,self.executor,principal_id=principal,session_id=session,
                                 clock=lambda:self.clock)
        gateway.bind_site("site-a",self.assets,"research-a",1,grant_id=self.gid)
        return gateway

    def proposal(self,intent="read-site",reason="routine-review"):
        return self.gateway.event_proposal("site-a",intent,reason)

    def submit(self,intent="read-site",reason="routine-review"):
        return self.ledger.submit(self.gateway,self.proposal(intent,reason),now=AT)

    def approve(self,task,attempts=2,deadline=END,**kwargs):
        review={"schema_version":m.REVIEW,"expected_revision":task["revision"],"decision":"approve",
                "max_attempts":attempts,"not_before":AT,"deadline":deadline}
        review.update(kwargs)
        return self.ledger.review(task["task_id"],review,operator_key=TASK_KEY,actor_ref="test-operator",now=AT)

    def step(self):
        return l.run_once(self.ledger,self.gateway,clock=lambda:self.clock)

    def event(self,**kwargs):
        return {**{"schema_version":m.EVENT,"source_id":"synthetic-source","event_id":"event-a",
                   "kind":"routine-review","occurred_at":AT,"handle":"site-a"},**kwargs}

    def test_proposal_idempotent_not_executable_before_review(self):
        one,two=self.submit(),self.submit()
        self.assertTrue(one["created"])
        self.assertFalse(two["created"])
        self.assertEqual(one["task_id"],two["task_id"])
        self.assertEqual(self.step()["status"],"idle")
        self.assertEqual(self.broker.inspect_grant(self.gid,operator_key=KEY)["issued"],0)

    def test_forged_proposal_rejected(self):
        prop=self.proposal()
        prop["site_id"]="research-b"
        with self.assertRaises(ValueError):
            self.ledger.submit(self.gateway,prop,now=AT)
        self.assertEqual(self.ledger.summary(as_of=AT)["total"],0)

    def test_event_idempotence_and_conflict(self):
        one=self.ledger.ingest_event(self.gateway,self.event(),now=AT)
        two=self.ledger.ingest_event(self.gateway,self.event(),now=AT)
        self.assertEqual(one["task_id"],two["task_id"])
        self.assertFalse(two["created"])
        with self.assertRaisesRegex(m.TaskError,"event identity conflict"):
            self.ledger.ingest_event(self.gateway,self.event(kind="reported-anomaly"),now=AT)

    def test_event_future_and_unknown_rejected(self):
        for value in (self.event(occurred_at=END),self.event(kind="run-shell")):
            with self.assertRaises(ValueError):
                self.ledger.ingest_event(self.gateway,value,now=AT)

    def test_event_anomaly_proposal_only(self):
        task=self.ledger.ingest_event(self.gateway,self.event(kind="reported-anomaly"),now=AT)
        self.assertEqual(task["proposal"]["intent"],"observe-health")
        self.assertEqual(task["state"],"proposed")
        self.assertEqual(self.approve(task)["state"],"escalated")
        self.assertEqual(self.step()["status"],"idle")

    def test_unsupported_or_mismatched_intent_escalates(self):
        for intent in ("review-release","read-preview","inspect-preview"):
            task=self.submit(intent)
            self.assertEqual(self.approve(task)["reason"],"intent-not-executable")

    def test_wrong_operator_key_cannot_approve(self):
        task=self.submit()
        review={"schema_version":m.REVIEW,"expected_revision":1,"decision":"approve",
                "max_attempts":1,"not_before":AT,"deadline":END}
        with self.assertRaisesRegex(m.TaskError,"authentication failed"):
            self.ledger.review(task["task_id"],review,operator_key=KEY,actor_ref="test-operator",now=AT)
        self.assertEqual(self.ledger.get(task["task_id"])["state"],"proposed")

    def test_approve_cas_and_success_real_gateway(self):
        task=self.submit()
        queued=self.approve(task)
        self.assertEqual(queued["state"],"queued")
        with self.assertRaisesRegex(m.TaskError,"stale"):
            self.approve(task)
        result=self.step()["task"]
        self.assertEqual(result["state"],"succeeded")
        self.assertEqual(result["attempts"],1)
        self.assertIsNotNone(result["result_sha256"])
        self.assertFalse(result["deployed"])
        self.assertEqual(self.broker.audit(operator_key=KEY)[0]["event"],"ticket-consumed")
        self.assertEqual([x["state"] for x in self.ledger.history(task["task_id"])],
                         ["succeeded","running","queued","proposed"])

    def test_reject_and_cancel_are_terminal(self):
        task=self.submit()
        review={"schema_version":m.REVIEW,"expected_revision":1,"decision":"reject",
                "max_attempts":None,"not_before":None,"deadline":None}
        self.assertEqual(self.ledger.review(task["task_id"],review,operator_key=TASK_KEY,
                         actor_ref="test-operator",now=AT)["state"],"rejected")
        other=self.approve(self.submit(reason="version-check"))
        self.assertEqual(self.ledger.cancel(other["task_id"],expected_revision=2,operator_key=TASK_KEY,
                         actor_ref="test-operator",now=AT)["state"],"cancelled")
        self.assertEqual(self.step()["status"],"idle")

    def test_review_limits_and_future_due(self):
        task=self.submit()
        for kwargs in ({"attempts":4},{"deadline":AT},{"deadline":"2026-12-17T01:00:00Z"}):
            with self.assertRaises(ValueError):
                self.approve(task,**kwargs)
        self.approve(task,not_before=LATER)
        self.assertEqual(self.step()["status"],"idle")
        self.clock=LATER
        self.assertEqual(self.step()["task"]["state"],"succeeded")

    def test_revoked_grant_never_retried(self):
        task=self.approve(self.submit())
        self.broker.revoke(self.gid,operator_key=KEY,now=AT)
        result=self.step()["task"]
        self.assertEqual(result["state"],"escalated")
        self.assertEqual(result["reason"],"capability-or-request-denied")
        self.assertEqual(self.step()["status"],"idle")

    def test_bounded_retry_then_escalate(self):
        task=self.approve(self.submit(),attempts=2)
        with patch.object(self.executor,"read_site",side_effect=OSError("/private/secret")):
            result=self.step()["task"]
            self.assertEqual(result["state"],"retry-wait")
            self.assertEqual(self.step()["status"],"idle")
            self.clock=LATER
            result=self.step()["task"]
        self.assertEqual(result["state"],"escalated")
        self.assertEqual(result["attempts"],2)
        self.assertNotIn("/private/secret",json.dumps(result))
        self.assertEqual(self.step()["status"],"idle")

    def test_retry_then_success(self):
        self.approve(self.submit())
        with patch.object(self.executor,"read_site",side_effect=OSError("temporary failure")):
            self.assertEqual(self.step()["task"]["state"],"retry-wait")
        self.clock=LATER
        self.assertEqual(self.step()["task"]["state"],"succeeded")

    def test_retry_window_exhausted(self):
        self.approve(self.submit(),deadline=LATER)
        with patch.object(self.executor,"read_site",side_effect=OSError("failed")):
            self.assertEqual(self.step()["task"]["reason"],"retry-window-exhausted")

    def test_unclaimed_expiry(self):
        task=self.approve(self.submit(),deadline=LATER)
        self.clock=LATER
        self.assertEqual(self.step()["status"],"idle")
        self.assertEqual(self.ledger.get(task["task_id"])["reason"],"task-deadline-expired")

    def test_expired_lease_ambiguous_no_replay(self):
        task=self.approve(self.submit())
        claim=self.ledger.claim(self.gateway,now=AT)["claim"]
        self.assertEqual(self.ledger.get(task["task_id"])["state"],"running")
        self.clock=EXPIRED
        self.assertEqual(self.step()["status"],"idle")
        current=self.ledger.get(task["task_id"])
        self.assertEqual(current["reason"],"attempt-outcome-unknown")
        self.assertEqual(current["attempts"],1)
        with self.assertRaisesRegex(m.TaskError,"stale task claim"):
            self.ledger.finish(task["task_id"],claim["claim_id"],{},now=EXPIRED)

    def test_late_finish_is_ambiguous(self):
        task=self.approve(self.submit())
        claim=self.ledger.claim(self.gateway,now=AT)["claim"]
        result=self.ledger.finish(task["task_id"],claim["claim_id"],{},now=EXPIRED)
        self.assertEqual(result["state"],"escalated")

    def test_claim_exclusive_across_connections(self):
        one=self.approve(self.submit())
        two=self.approve(self.submit(reason="version-check"))
        self.ledger.claim(self.gateway,now=AT)
        with l.TaskLedger(self.path) as other:
            self.assertEqual(other.claim(self.gateway,now=AT)["status"],"busy")
        self.assertEqual(self.ledger.summary(as_of=AT)["counts"]["running"],1)

    def test_wrong_principal_or_session_cannot_claim(self):
        self.approve(self.submit())
        for gateway in (self.make_gateway(principal="other"),self.make_gateway(session="other")):
            self.assertEqual(self.ledger.claim(gateway,now=AT)["status"],"idle")

    def test_reconstructed_same_session_can_resume(self):
        task=self.approve(self.submit())
        with l.TaskLedger(self.path) as other:
            result=l.run_once(other,self.make_gateway(),clock=lambda:AT)
            self.assertEqual(result["task"]["task_id"],task["task_id"])
            self.assertEqual(result["task"]["state"],"succeeded")

    def test_daily_budget_nonrefundable(self):
        self.approve(self.submit())
        self.approve(self.submit(reason="version-check"))
        with patch.object(self.ledger,"_policy",return_value={**POLICY,"daily_attempt_limit":1}):
            self.assertEqual(self.step()["task"]["state"],"succeeded")
            self.assertEqual(self.step()["status"],"budget-exhausted")
            self.assertEqual(self.ledger.summary(as_of=AT)["budget"]["remaining"],0)

    def test_failure_response_binding(self):
        task=self.approve(self.submit())
        claim=self.ledger.claim(self.gateway,now=AT)["claim"]
        with self.assertRaisesRegex(m.TaskError,"response binding"):
            self.ledger.finish(task["task_id"],claim["claim_id"],c.response("wrong","ok",result={"site_id":"research-a"}),now=AT)
        self.assertEqual(self.ledger.get(task["task_id"])["state"],"running")

    def test_no_cancellation_running(self):
        task=self.approve(self.submit())
        claim=self.ledger.claim(self.gateway,now=AT)["claim"]
        with self.assertRaisesRegex(m.TaskError,"noncancellable"):
            self.ledger.cancel(task["task_id"],expected_revision=claim["task"]["revision"],operator_key=TASK_KEY,
                               actor_ref="test-operator",now=AT)

    def test_no_secret_or_result_body_in_ledger(self):
        self.approve(self.submit())
        self.step()
        raw=self.path.read_bytes()
        self.assertNotIn(self.gid.encode(),raw)
        self.assertNotIn(KEY,raw)
        self.assertNotIn(TASK_KEY,raw)
        self.assertNotIn(b"endpoint_audiences",raw)

    def test_task_tamper_detected(self):
        task=self.submit()
        self.ledger.db.execute("UPDATE tasks SET state='queued' WHERE task_id=?",(task["task_id"],))
        with self.assertRaisesRegex(m.TaskError,"transition integrity"):
            self.ledger.get(task["task_id"])

    def test_task_db_outside_checkout(self):
        with self.assertRaisesRegex(ValueError,"outside the source"):
            l.TaskLedger(ROOT/"forbidden-k16.sqlite3",create=True,operator_key=TASK_KEY,policy=POLICY)


if __name__=="__main__":
    unittest.main(verbosity=2)
