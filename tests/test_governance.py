from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.governance import broker as b, executor as e
from core.storage.ledger import AssetStore
from core.forge import pipeline as p, generator as g
from core.manifest.contract import load_json

AT="2026-12-15T01:00:00Z"
END="2026-12-15T02:00:00Z"
KEY=b"synthetic-key-only-not-production"*2
PRINCIPAL="web-manager"
EXECUTOR="local-executor"


class CapabilityBroker(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.path=self.root/"governance.sqlite3"
        self.broker=b.Broker(self.path,create=True,operator_key=KEY)
        self.addCleanup(self.broker.close)
        self.req=b.request("registry.site.read","research-a","registry-local",{"revision":1,"digest":"a"*64})
        self.spec={"schema_version":b.GRANT,"principal_id":PRINCIPAL,"executor_id":EXECUTOR,
                   "request":self.req,"valid_from":AT,"expires_at":END,"max_uses":2}

    def grant(self,**kwargs):
        spec={**self.spec,**kwargs}
        return self.broker.grant(spec,operator_key=KEY,now=AT)["grant_id"]

    def issue(self,gid,req=None,**kwargs):
        options={"principal_id":PRINCIPAL,"now":AT}
        options.update(kwargs)
        return self.broker.issue(gid,self.req if req is None else req,**options)

    def consume(self,ticket,req=None,**kwargs):
        options={"principal_id":PRINCIPAL,"executor_id":EXECUTOR,"now":AT}
        options.update(kwargs)
        return self.broker.consume(ticket,self.req if req is None else req,**options)

    def test_default_deny_unknown_grant(self):
        self.assertEqual(self.issue("a"*64)["reason"],"unknown-grant")

    def test_operator_key_required(self):
        with self.assertRaises(ValueError):
            self.broker.grant(self.spec,operator_key=b"x"*32,now=AT)
        with self.assertRaises(ValueError):
            self.broker.audit(operator_key=b"x"*32)
        with self.assertRaises(ValueError):
            b.Broker(self.path,create=True,operator_key=b"x"*32)

    def test_unknown_and_privileged_operations_never_granted(self):
        for op in ("production.deploy","dns.write","billing.pay","grant.create","shell.exec","registry.write","health.probe"):
            with self.subTest(op=op),self.assertRaisesRegex(b.GovernanceError,"disabled"):
                self.grant(request={**self.req,"operation":op})

    def test_valid_grant_and_exact_one_use_ticket(self):
        gid=self.grant()
        issued=self.issue(gid)
        self.assertTrue(issued["allowed"])
        self.assertFalse(issued["external_execution_authorized"])
        consumed=self.consume(issued["ticket"])
        self.assertTrue(consumed["allowed"])
        self.assertFalse(consumed["external_execution_authorized"])
        self.assertEqual(self.consume(issued["ticket"])["reason"],"ticket-already-consumed")

    def test_scope_binding_each_dimension(self):
        gid=self.grant()
        for field,value in (("operation","preview.version.read"),("site_id","research-b"),
                            ("target_id","other-target"),("binding_sha256","b"*64)):
            with self.subTest(field=field):
                self.assertEqual(self.issue(gid,{**self.req,field:value})["reason"],"request-mismatch")
        self.assertEqual(self.broker.inspect_grant(gid,operator_key=KEY)["issued"],0)

    def test_wrong_principal_issue(self):
        self.assertEqual(self.issue(self.grant(),principal_id="other")["reason"],"principal-mismatch")

    def test_wrong_executor_and_principal_consume(self):
        token=self.issue(self.grant())["ticket"]
        self.assertEqual(self.consume(token,executor_id="other")["reason"],"identity-mismatch")
        self.assertEqual(self.consume(token,principal_id="other")["reason"],"identity-mismatch")
        self.assertTrue(self.consume(token)["allowed"])

    def test_mismatched_request_consume(self):
        token=self.issue(self.grant())["ticket"]
        self.assertEqual(self.consume(token,{**self.req,"binding_sha256":"f"*64})["reason"],"request-mismatch")
        self.assertTrue(self.consume(token)["allowed"])

    def test_ticket_expiration_and_future(self):
        token=self.issue(self.grant(),ttl_seconds=10)["ticket"]
        self.assertEqual(self.consume(token,now="2026-12-15T00:59:59Z")["reason"],"grant-inactive")
        self.assertEqual(self.consume(token,now="2026-12-15T01:00:10Z")["reason"],"ticket-inactive")

    def test_ticket_expiry_capped_by_grant(self):
        gid=self.grant(expires_at="2026-12-15T01:00:10Z")
        value=self.issue(gid,ttl_seconds=120)
        self.assertEqual(value["expires_at"],"2026-12-15T01:00:10Z")
        self.assertEqual(self.consume(value["ticket"],now=value["expires_at"])["reason"],"grant-inactive")

    def test_grant_future_and_expiry(self):
        gid=self.grant(valid_from="2026-12-15T01:10:00Z")
        self.assertEqual(self.issue(gid)["reason"],"grant-inactive")
        self.assertTrue(self.issue(gid,now="2026-12-15T01:10:00Z")["allowed"])
        self.assertEqual(self.issue(gid,now=END)["reason"],"grant-inactive")

    def test_lifetime_and_bounds(self):
        for args in ({"max_uses":0},{"max_uses":True},{"max_uses":101},
                     {"expires_at":"2026-12-17T01:00:00Z"},{"expires_at":AT}):
            with self.subTest(args=args),self.assertRaises(ValueError):
                self.grant(**args)
        with self.assertRaises(ValueError):
            self.issue(self.grant(),ttl_seconds=121)

    def test_quota_spent_on_issue_not_refunded(self):
        gid=self.grant(max_uses=1)
        self.issue(gid,ttl_seconds=1)
        self.assertEqual(self.issue(gid,now="2026-12-15T01:01:00Z")["reason"],"quota-exhausted")

    def test_revocation_invalidates_outstanding_ticket(self):
        gid=self.grant()
        token=self.issue(gid)["ticket"]
        self.assertTrue(self.broker.revoke(gid,operator_key=KEY,now=AT)["changed"])
        self.assertFalse(self.broker.revoke(gid,operator_key=KEY,now=AT)["changed"])
        self.assertEqual(self.consume(token)["reason"],"grant-revoked")
        self.assertEqual(self.issue(gid)["reason"],"grant-revoked")

    def test_disable_principal_all_grants(self):
        one,two=self.grant(),self.grant()
        token=self.issue(one)["ticket"]
        self.broker.disable_principal(PRINCIPAL,operator_key=KEY,now=AT)
        self.assertEqual(self.consume(token)["reason"],"principal-disabled")
        self.assertEqual(self.issue(two)["reason"],"principal-disabled")
        with self.assertRaisesRegex(b.GovernanceError,"principal disabled"):
            self.grant()

    def test_unknown_ticket(self):
        self.assertEqual(self.consume("e"*64)["reason"],"unknown-ticket")

    def test_replay_cross_connection_and_persistence(self):
        gid=self.grant()
        token=self.issue(gid)["ticket"]
        with b.Broker(self.path) as other:
            self.assertTrue(other.consume(token,self.req,principal_id=PRINCIPAL,executor_id=EXECUTOR,now=AT)["allowed"])
        self.assertEqual(self.consume(token)["reason"],"ticket-already-consumed")

    def test_quota_across_connections(self):
        gid=self.grant(max_uses=1)
        with b.Broker(self.path) as other:
            self.assertTrue(other.issue(gid,self.req,principal_id=PRINCIPAL,now=AT)["allowed"])
        self.assertEqual(self.issue(gid)["reason"],"quota-exhausted")

    def test_audit_no_raw_ticket_or_key(self):
        gid=self.grant()
        token=self.issue(gid)["ticket"]
        self.consume(token)
        self.consume(token)
        events=self.broker.audit(operator_key=KEY)
        self.assertEqual([r["event"] for r in events],["consume-denied","ticket-consumed","ticket-issued","grant-created"])
        serialized=json.dumps(events)
        self.assertNotIn(token,serialized)
        self.assertNotIn(KEY.decode(),serialized)
        raw=self.path.read_bytes()
        self.assertNotIn(token.encode(),raw)
        self.assertNotIn(KEY,raw)

    def test_unknown_fields_rejected(self):
        with self.assertRaisesRegex(b.GovernanceError,"unknown fields"):
            self.grant(request={**self.req,"force":True})

    def test_grant_tamper_detected(self):
        gid=self.grant()
        self.broker.db.execute("UPDATE grants SET body_sha256=? WHERE grant_id=?",("f"*64,gid))
        with self.assertRaisesRegex(b.GovernanceError,"integrity mismatch"):
            self.issue(gid)

    def test_db_checkout_guard(self):
        with self.assertRaisesRegex(ValueError,"outside the source"):
            b.Broker(ROOT/"forbidden-k12.sqlite3",create=True,operator_key=KEY)

    def test_cli_admin_grant_and_audit(self):
        key=self.root/"operator.key"
        key.write_bytes(KEY)
        if os.name=="posix":
            key.chmod(0o600)
        spec=deepcopy(self.spec)
        from datetime import timedelta
        from core.release.planner import canonical_time,instant,utc_now
        now=utc_now()
        spec["valid_from"]=now
        spec["expires_at"]=canonical_time(instant(now)+timedelta(minutes=5))
        file=self.root/"grant.json"
        file.write_text(json.dumps(spec),encoding="utf-8")
        def run(*command):
            proc=subprocess.run([sys.executable,"-m","core.governance.broker","--db",str(self.path),
                "--operator-key-file",str(key),*map(str,command)],cwd=ROOT,capture_output=True,text=True,timeout=30)
            self.assertEqual(proc.returncode,0,proc.stderr)
            return json.loads(proc.stdout)
        rec=run("grant",file)
        self.assertEqual(run("inspect-grant",rec["grant_id"])["issued"],0)
        self.assertEqual(run("audit")[0]["event"],"grant-created")


class ExecutorIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.broker=b.Broker(self.root/"governance.sqlite3",create=True,operator_key=KEY)
        self.addCleanup(self.broker.close)
        self.assets=AssetStore(self.root/"assets.sqlite3",create=True)
        self.addCleanup(self.assets.close)
        self.snapshot=load_json(ROOT/"examples/registry/synthetic-registry.json")
        self.assets.save_snapshot(self.snapshot,expected_revision=0,actor_ref="test-operator")
        self.preview_dir=self.root/"previews"
        self.preview_dir.mkdir(mode=0o700)
        self.previews=p.PreviewStore(self.preview_dir,create=True)
        self.addCleanup(self.previews.db.close)
        self.source=self.root/"source"
        shutil.copytree(ROOT/"examples/forge/product",self.source)
        self.manifest=load_json(self.source/"manifest.json")
        self.executor=e.LocalExecutor(self.broker,executor_id=EXECUTOR)

    def ticket(self,req):
        gid=self.broker.grant({"schema_version":b.GRANT,"principal_id":PRINCIPAL,"executor_id":EXECUTOR,
                               "request":req,"valid_from":AT,"expires_at":END,"max_uses":1},
                              operator_key=KEY,now=AT)["grant_id"]
        return self.broker.issue(gid,req,principal_id=PRINCIPAL,now=AT)["ticket"]

    def test_read_exact_site_redacts_shared_links(self):
        req,_=e.registry_input(self.assets,"research-a",1,target_id="registry-local")
        token=self.ticket(req)
        result=self.executor.read_site(self.assets,"research-a",1,ticket=token,principal_id=PRINCIPAL,now=AT)
        self.assertEqual(result["site"]["manifest"]["site_id"],"research-a")
        self.assertNotIn("research-b",json.dumps(result))
        self.assertTrue(all("site_ids" not in d for d in result["deployments"]))
        with self.assertRaisesRegex(b.GovernanceError,"already-consumed"):
            self.executor.read_site(self.assets,"research-a",1,ticket=token,principal_id=PRINCIPAL,now=AT)

    def test_read_cross_site_denied(self):
        req,_=e.registry_input(self.assets,"research-a",1,target_id="registry-local")
        token=self.ticket(req)
        with self.assertRaisesRegex(b.GovernanceError,"request-mismatch"):
            self.executor.read_site(self.assets,"research-b",1,ticket=token,principal_id=PRINCIPAL,now=AT)

    def test_read_revision_drift_denied(self):
        req,_=e.registry_input(self.assets,"research-a",1,target_id="registry-local")
        token=self.ticket(req)
        self.snapshot["as_of"]="2026-12-15T01:00:00Z"
        self.assets.save_snapshot(self.snapshot,expected_revision=1,actor_ref="test-operator")
        with self.assertRaisesRegex(b.GovernanceError,"request-mismatch"):
            self.executor.read_site(self.assets,"research-a",2,ticket=token,principal_id=PRINCIPAL,now=AT)

    def test_alias_not_authority(self):
        with self.assertRaisesRegex(b.GovernanceError,"unknown canonical"):
            e.registry_input(self.assets,"old-a",1,target_id="registry-local")

    def test_preview_historical_read(self):
        self.previews.build(self.manifest,self.source,"static",expected_generation=0)
        sid=self.manifest["site_id"]
        req,_=e.preview_input(self.previews,sid,1,target_id="preview-local")
        result=self.executor.read_preview(self.previews,sid,1,ticket=self.ticket(req),principal_id=PRINCIPAL,now=AT)
        self.assertFalse(result["receipt"]["deployed"])
        self.assertNotIn("artifact_directory",result)

    def test_preview_inspect_no_write(self):
        req,_,_=e.inspection_input(self.manifest,self.source,"static",target_id="staging-local")
        value=self.executor.inspect_preview(self.manifest,self.source,"static",ticket=self.ticket(req),
                                            principal_id=PRINCIPAL,now=AT)
        self.assertFalse(value["deployed"])
        self.assertIsNone(self.previews.head(self.manifest["site_id"]))
        self.assertEqual(list((self.preview_dir/"objects").iterdir()),[])

    def test_inspect_source_drift_denied_before_render(self):
        req,_,_=e.inspection_input(self.manifest,self.source,"static",target_id="staging-local")
        token=self.ticket(req)
        path=self.source/"source/docs/guide.md"
        path.write_text("changed",encoding="utf-8")
        with patch.object(g,"render_inputs",side_effect=AssertionError("must not render")):
            with self.assertRaisesRegex(b.GovernanceError,"request-mismatch"):
                self.executor.inspect_preview(self.manifest,self.source,"static",ticket=token,principal_id=PRINCIPAL,now=AT)

    def test_inspect_wrong_target_denied_before_render(self):
        req,_,_=e.inspection_input(self.manifest,self.source,"static",target_id="different-staging")
        with patch.object(g,"render_inputs",side_effect=AssertionError("must not render")):
            with self.assertRaisesRegex(b.GovernanceError,"request-mismatch"):
                self.executor.inspect_preview(self.manifest,self.source,"static",ticket=self.ticket(req),
                                              principal_id=PRINCIPAL,now=AT)


if __name__=="__main__":
    unittest.main(verbosity=2)
