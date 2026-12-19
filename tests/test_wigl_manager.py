"""WIGL-10 real local broker, manager gateway and durable task integration."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.infrastructure_governance import manager as wigl
from core.governance import broker as b, executor as e
from core.manager import contract as c, gateway as g
from core.tasks import ledger as l, model as m
from core.storage.ledger import AssetStore
from core.infrastructure_governance.baseline import digest

ROOT=Path(__file__).resolve().parents[1]
REG=json.loads((ROOT/"examples/registry/synthetic-registry.json").read_text())
AT="2026-12-20T01:00:00Z"
END="2026-12-20T02:00:00Z"
KEY=b"synthetic-only-wigl-broker-test"*2
TASK_KEY=b"synthetic-only-wigl-task-test"*2
POLICY={"schema_version":m.POLICY,"daily_attempt_limit":10,"lease_seconds":60,"retry_delay_seconds":30}
TOOL="wigl.synthetic.read"

class ManagerIntegration(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.assets=AssetStore(self.root/"assets.sqlite3",create=True)
        self.addCleanup(self.assets.close)
        self.assets.save_snapshot(REG,expected_revision=0,actor_ref="test-operator")
        self.broker=b.Broker(self.root/"broker.sqlite3",create=True,operator_key=KEY)
        self.addCleanup(self.broker.close)
        self.executor=e.LocalExecutor(self.broker,executor_id="wigl-executor")
        self.req,self.report=wigl.report_input(self.assets,"research-a",1,target_id="wigl-local")
        self.gid=self.grant()
        self.gateway=self.new_gateway()
        self.ledger=l.TaskLedger(self.root/"tasks.sqlite3",create=True,operator_key=TASK_KEY,policy=POLICY)
        self.addCleanup(self.ledger.close)

    def grant(self,**overrides):
        return self.broker.grant({"schema_version":b.GRANT,"principal_id":"wigl-manager",
          "executor_id":"wigl-executor","request":self.req,"valid_from":AT,"expires_at":END,
          "max_uses":2,**overrides},operator_key=KEY,now=AT)["grant_id"]

    def new_gateway(self,principal="wigl-manager",gid=None):
        gw=g.ManagerGateway(self.broker,self.executor,principal_id=principal,session_id="wigl-session",clock=lambda:AT)
        gw.bind_wigl("synthetic-a",self.assets,"research-a",1,grant_id=gid or self.gid)
        return gw

    def call(self,tool=TOOL,args=None,rid="request-a"):
        return self.gateway.invoke({"schema_version":c.REQUEST,"request_id":rid,"tool":tool,
              "arguments":{"handle":"synthetic-a"} if args is None else args})

    def submit(self,intent="read-wigl"):
        p=self.call("proposal.create",{"handle":"synthetic-a","intent":intent,"reason_code":"routine-review"})["result"]
        return self.ledger.submit(self.gateway,p,now=AT)

    def approve(self,task):
        return self.ledger.review(task["task_id"],{"schema_version":m.REVIEW,"expected_revision":task["revision"],
              "decision":"approve","max_attempts":1,"not_before":AT,"deadline":END},
              operator_key=TASK_KEY,actor_ref="test-operator",now=AT)

    def test_suite_has_ten_replayed_stages(self):
        r=self.report
        self.assertEqual([i["stage"] for i in r["stages"]],[f"WIGL-{i:02}" for i in range(10)])
        self.assertEqual(r["learning_state"],"rollback-rehearsed")
        self.assertEqual(r["report_sha256"],digest({k:v for k,v in r.items() if k!="report_sha256"}))
        self.assertEqual(r,wigl.report_input(self.assets,"research-a",1,target_id="wigl-local")[1])
        self.assertFalse(r["production_enabled"]);self.assertFalse(r["external_execution_authorized"])

    def test_catalog_and_real_consumption(self):
        catalog=self.call("tools.list",{})["result"]
        self.assertIn(TOOL,[t["name"] for t in catalog["tools"]])
        x=self.call(rid="request-b")
        self.assertEqual(x["status"],"ok");self.assertEqual(x["result"],self.report)
        self.assertEqual(self.broker.inspect_grant(self.gid,operator_key=KEY)["issued"],1)
        self.assertEqual(self.broker.audit(operator_key=KEY)[0]["event"],"ticket-consumed")
        raw=json.dumps(x)
        for forbidden in (self.gid,"research-b","https://",str(self.root),"source_ip","principal_id","ticket"):
            self.assertNotIn(forbidden,raw)

    def test_replay_and_quota(self):
        self.assertEqual(self.call()["status"],"ok")
        self.assertEqual(self.call()["status"],"rejected")
        self.assertEqual(self.call(rid="request-b")["status"],"ok")
        self.assertEqual(self.call(rid="request-c")["status"],"denied")

    def test_revocation(self):
        self.broker.revoke(self.gid,operator_key=KEY,now=AT)
        self.assertEqual(self.call()["status"],"denied")

    def test_principal_mismatch(self):
        self.gateway=self.new_gateway("different-principal")
        self.assertEqual(self.call()["status"],"denied")

    def test_wrong_target_grant(self):
        req=copy.deepcopy(self.req);req["target_id"]="other-target"
        self.gateway=self.new_gateway(gid=self.grant(request=req))
        self.assertEqual(self.call()["status"],"denied")

    def test_scope_drift(self):
        req=copy.deepcopy(self.req);req["binding_sha256"]="f"*64
        with patch.object(wigl,"report_input",return_value=(req,self.report)):
            self.assertEqual(self.call()["status"],"denied")

    def test_non_synthetic_or_modified_registry(self):
        for patch_value in ("imported","synthetic"):
            reg=copy.deepcopy(REG);reg["provenance"]["kind"]=patch_value
            reg["provenance"]["reference"]="different"
            head=self.assets.get_snapshot()
            rev=0 if head is None else head["revision"]
            self.assets.save_snapshot(reg,expected_revision=rev,actor_ref="test-operator")
            with self.assertRaises(ValueError):
                wigl.report_input(self.assets,"research-a",rev+1,target_id="wigl-local")

    def test_alias_not_canonical(self):
        with self.assertRaises(ValueError):wigl.report_input(self.assets,"old-a",1,target_id="wigl-local")

    def test_closed_arguments_and_tools(self):
        for k,v in (("path","/private"),("site_id","research-b"),("grant_id",self.gid),("fixture",{})):
            self.assertEqual(self.call(args={"handle":"synthetic-a",k:v})["status"],"rejected")
        self.assertEqual(self.call("wigl.rule.apply")["status"],"rejected")
        self.assertEqual(self.call("registry.site.read")["status"],"denied")

    def test_durable_task_receipt(self):
        task=self.submit()
        again=self.ledger.submit(self.gateway,task["proposal"],now=AT)
        self.assertFalse(again["created"]);self.assertEqual(again["task_id"],task["task_id"])
        self.assertEqual(l.run_once(self.ledger,self.gateway,clock=lambda:AT)["status"],"idle")
        self.assertEqual(self.approve(task)["state"],"queued")
        result=l.run_once(self.ledger,self.gateway,clock=lambda:AT)["task"]
        self.assertEqual(result["state"],"succeeded");self.assertEqual(result["attempts"],1)
        self.assertIsNotNone(result["result_sha256"]);self.assertFalse(result["deployed"])
        self.assertEqual(l.run_once(self.ledger,self.gateway,clock=lambda:AT)["status"],"idle")
        self.assertEqual(self.broker.inspect_grant(self.gid,operator_key=KEY)["issued"],1)

    def test_revoked_task_escalates(self):
        self.approve(self.submit());self.broker.revoke(self.gid,operator_key=KEY,now=AT)
        r=l.run_once(self.ledger,self.gateway,clock=lambda:AT)["task"]
        self.assertEqual(r["state"],"escalated")

    def test_wrong_intent_escalates(self):
        self.assertEqual(self.approve(self.submit("read-site"))["state"],"escalated")

    def test_event_maps_read_wigl(self):
        r=self.ledger.ingest_event(self.gateway,{"schema_version":m.EVENT,"event_id":"event-a",
                  "source_id":"synthetic-source","kind":"routine-review","occurred_at":AT,
                  "handle":"synthetic-a"},now=AT)
        self.assertEqual(r["proposal"]["intent"],"read-wigl")
        self.assertEqual(r["state"],"proposed")

    def test_protocol_utf8(self):
        msg={"schema_version":c.REQUEST,"request_id":"emlp-reference","tool":TOOL,
             "arguments":{"handle":"synthetic-a"}}
        result=json.loads(self.gateway.process(json.dumps(msg).encode("utf-8")))
        self.assertEqual(result["status"],"ok");self.assertEqual(result["result"],self.report)

    def test_fixture_drift_recomputes_and_denies(self):
        original=wigl._case
        def changed(name):
            case=original(name)
            if name=="observation":
                case["value"]+=1
            return case
        with patch.object(wigl,"_case",side_effect=changed):
            self.assertEqual(self.call()["status"],"denied")
        # A failed consume does not release the report and issuance is spent.
        self.assertEqual(self.broker.inspect_grant(self.gid,operator_key=KEY)["issued"],1)
        self.assertEqual(self.call(rid="request-b")["status"],"ok")

    def test_cross_site_grant(self):
        req,_=wigl.report_input(self.assets,"research-b",1,target_id="wigl-local")
        self.gateway=self.new_gateway(gid=self.grant(request=req))
        self.assertEqual(self.call()["status"],"denied")

    def test_expired_grant(self):
        self.gateway._clock=lambda:END
        self.assertEqual(self.call()["status"],"denied")

    def test_task_restart_exact_binding(self):
        task=self.approve(self.submit())
        gw=self.new_gateway()
        path=self.root/"tasks.sqlite3"
        with l.TaskLedger(path) as resumed:
            result=l.run_once(resumed,gw,clock=lambda:AT)["task"]
        self.assertEqual(result["state"],"succeeded")
        self.assertEqual(self.ledger.get(task["task_id"])["result_sha256"],result["result_sha256"])
