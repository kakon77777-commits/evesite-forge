import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.discovery.engine import digest
from core.forge import generator as g, pipeline as p
from core.governance import broker as b, executor as e
from core.manager import contract as c, gateway as w
from core.manifest.contract import load_json
from core.storage.ledger import AssetStore

AT = "2026-12-15T01:00:00Z"
END = "2026-12-15T02:00:00Z"
KEY = b"synthetic-test-only-key-material" * 2
PRINCIPAL = "manager-test"
EXECUTOR = "executor-test"


class ManagerTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.broker = b.Broker(self.root / "broker.sqlite3", create=True, operator_key=KEY)
        self.addCleanup(self.broker.close)
        self.assets = AssetStore(self.root / "assets.sqlite3", create=True)
        self.addCleanup(self.assets.close)
        self.registry = load_json(ROOT / "examples/registry/synthetic-registry.json")
        self.assets.save_snapshot(self.registry, expected_revision=0, actor_ref="operator-test")
        self.src = self.root / "source"
        shutil.copytree(ROOT / "examples/forge/product", self.src)
        self.manifest = load_json(self.src / "manifest.json")
        self.previews_dir = self.root / "previews"
        self.previews_dir.mkdir(mode=0o700)
        self.previews = p.PreviewStore(self.previews_dir, create=True)
        self.addCleanup(self.previews.db.close)
        self.executor = e.LocalExecutor(self.broker, executor_id=EXECUTOR)
        self.now = AT
        self.gateway = self.new_gateway()

    def new_gateway(self, principal=PRINCIPAL):
        return w.ManagerGateway(self.broker, self.executor, principal_id=principal,
                                session_id="session-test", clock=lambda: self.now)

    def grant(self, req, **kwargs):
        spec = {"schema_version":b.GRANT, "principal_id":PRINCIPAL, "executor_id":EXECUTOR,
                "request":req, "valid_from":AT, "expires_at":END, "max_uses":2}
        return self.broker.grant({**spec, **kwargs}, operator_key=KEY, now=AT)["grant_id"]

    def bind_site(self, **grant_options):
        req, _ = e.registry_input(self.assets, "research-a", 1, target_id="registry-local")
        gid = self.grant(req, **grant_options)
        self.gateway.bind_site("site-a", self.assets, "research-a", 1, grant_id=gid)
        return gid

    def bind_inspect(self):
        req, _, _ = e.inspection_input(self.manifest, self.src, "static", target_id="staging-local")
        gid = self.grant(req)
        self.gateway.bind_inspection("inspect-a", self.manifest, self.src, "static", grant_id=gid)
        return gid

    def message(self, tool, args, rid="request-a"):
        return {"schema_version":c.REQUEST,"request_id":rid,"tool":tool,"arguments":args}

    def call(self, tool, args, rid="request-a"):
        return self.gateway.invoke(self.message(tool,args,rid))

    def test_catalog_closed_tools_and_no_credentials(self):
        gid = self.bind_site()
        result = self.call("tools.list", {})["result"]
        self.assertEqual(len(result["tools"]), 6)
        self.assertEqual(result["handles"], [{"handle":"site-a","site_id":"research-a",
                                              "tool":"registry.site.read","grant_state":"not-evaluated"}])
        raw = json.dumps(result)
        self.assertNotIn(gid, raw)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn("research-b", raw)
        self.assertFalse(result["external_execution_authorized"])

    def test_registry_read_consumes_real_ticket_and_minimizes(self):
        gid = self.bind_site()
        result = self.call("registry.site.read", {"handle":"site-a"})
        self.assertEqual(result["status"],"ok")
        self.assertEqual(result["result"]["site_id"],"research-a")
        self.assertEqual(result["result"]["endpoint_count"],3)
        self.assertIsNone(result["result"]["verified_live"])
        raw = json.dumps(result)
        for forbidden in (gid, "research-b", "https://", "repository", "manifest\"", "ticket", str(self.root)):
            self.assertNotIn(forbidden,raw)
        self.assertEqual(self.broker.inspect_grant(gid,operator_key=KEY)["issued"],1)
        self.assertEqual(self.broker.audit(operator_key=KEY)[0]["event"],"ticket-consumed")

    def test_historical_preview_read(self):
        self.previews.build(self.manifest,self.src,"static",expected_generation=0)
        sid = self.manifest["site_id"]
        req, _ = e.preview_input(self.previews,sid,1,target_id="preview-local")
        gid = self.grant(req)
        self.gateway.bind_preview("version-a",self.previews,sid,1,grant_id=gid)
        result = self.call("preview.version.read",{"handle":"version-a"})
        self.assertEqual(result["status"],"ok")
        self.assertEqual(result["result"]["generation"],1)
        self.assertFalse(result["result"]["deployed"])
        self.assertNotIn("artifact_files",result["result"])
        self.assertNotIn("artifact_directory",result["result"])
        self.assertNotIn("projection_files",result["result"])

    def test_inspect_only_in_memory(self):
        self.bind_inspect()
        result = self.call("preview.inspect",{"handle":"inspect-a"})
        self.assertEqual(result["status"],"ok")
        self.assertEqual(result["result"]["artifact_file_count"],3)
        self.assertIsNone(self.previews.head(self.manifest["site_id"]))
        self.assertEqual(list((self.previews_dir/"objects").iterdir()),[])

    def test_proposal_not_execution_or_queue(self):
        gid = self.bind_site()
        args = {"handle":"site-a","intent":"review-release","reason_code":"operator-followup"}
        first = self.call("proposal.create",args)["result"]
        second = self.call("proposal.create",args,"request-b")["result"]
        self.assertEqual(first,second)
        self.assertEqual(first["proposal_id"],digest({k:v for k,v in first.items() if k!="proposal_id"}))
        self.assertTrue(first["requires_operator_review"])
        self.assertFalse(first["enqueued"])
        self.assertFalse(first["execution_authorized"])
        self.assertEqual(self.broker.inspect_grant(gid,operator_key=KEY)["issued"],0)

    def test_model_cannot_self_grant_or_run_commands(self):
        for tool in ("grant.create","shell.exec","production.deploy","dns.write","billing.pay","health.probe",
                     "registry.write","../private","executor.call"):
            result=self.call(tool,{"handle":"site-a"})
            self.assertEqual(result["status"],"rejected")
            self.assertEqual(result["reason"],"invalid-request")

    def test_extra_arguments_rejected(self):
        self.bind_site()
        for field,value in (("principal_id","admin"),("executor_id","root"),("grant_id","x"),
                            ("ticket","x"),("path","/etc/passwd"),("site_id","research-b"),
                            ("revision",2),("url","https://example.com"),("now",AT)):
            result=self.call("registry.site.read",{"handle":"site-a",field:value})
            self.assertEqual(result["status"],"rejected")

    def test_unknown_handle_and_wrong_tool_same_denial(self):
        gid=self.bind_site()
        unknown=self.call("registry.site.read",{"handle":"missing"})
        wrong=self.call("preview.inspect",{"handle":"site-a"},"request-b")
        self.assertEqual(unknown["reason"],wrong["reason"])
        self.assertEqual(self.broker.inspect_grant(gid,operator_key=KEY)["issued"],0)

    def test_wrong_principal_denied(self):
        self.gateway=self.new_gateway("other-manager")
        gid=self.bind_site()
        result=self.call("registry.site.read",{"handle":"site-a"})
        self.assertEqual(result["status"],"denied")
        self.assertEqual(self.broker.inspect_grant(gid,operator_key=KEY)["issued"],0)

    def test_revocation_after_binding_denied(self):
        gid=self.bind_site()
        self.broker.revoke(gid,operator_key=KEY,now=AT)
        self.assertEqual(self.call("registry.site.read",{"handle":"site-a"})["status"],"denied")

    def test_disabled_principal_denied(self):
        self.bind_site()
        self.broker.disable_principal(PRINCIPAL,operator_key=KEY,now=AT)
        self.assertEqual(self.call("registry.site.read",{"handle":"site-a"})["status"],"denied")

    def test_expired_grant_denied(self):
        self.bind_site()
        self.now=END
        self.assertEqual(self.call("registry.site.read",{"handle":"site-a"})["status"],"denied")

    def test_quota_and_duplicate_request_no_extra_issue(self):
        gid=self.bind_site(max_uses=1)
        self.assertEqual(self.call("registry.site.read",{"handle":"site-a"})["status"],"ok")
        self.assertEqual(self.call("registry.site.read",{"handle":"site-a"})["reason"],"duplicate-request-id")
        self.assertEqual(self.call("registry.site.read",{"handle":"site-a"},"request-b")["status"],"denied")
        self.assertEqual(self.broker.inspect_grant(gid,operator_key=KEY)["issued"],1)

    def test_revoke_between_issue_and_consume(self):
        gid=self.bind_site()
        real=self.broker.issue
        def issue_then_revoke(*args,**kwargs):
            value=real(*args,**kwargs)
            self.broker.revoke(gid,operator_key=KEY,now=AT)
            return value
        with patch.object(self.broker,"issue",side_effect=issue_then_revoke):
            result=self.call("registry.site.read",{"handle":"site-a"})
        self.assertEqual(result["status"],"denied")
        self.assertIsNone(result["result"])

    def test_source_drift_fails_before_render(self):
        self.bind_inspect()
        (self.src/"source/docs/guide.md").write_text("modified",encoding="utf-8")
        with patch.object(g,"render_inputs",side_effect=AssertionError("must not render")):
            result=self.call("preview.inspect",{"handle":"inspect-a"})
        self.assertEqual(result["status"],"denied")
        self.assertIsNone(result["result"])

    def test_manifest_bound_copy_not_mutable_by_caller(self):
        self.bind_inspect()
        self.manifest["title"]="changed by caller"
        result=self.call("preview.inspect",{"handle":"inspect-a"})
        self.assertEqual(result["status"],"ok")

    def test_pinned_old_registry_revision_not_silent_latest(self):
        self.bind_site()
        self.registry["as_of"]=AT
        self.registry["sites"][0]["manifest"]["title"]="updated"
        self.assets.save_snapshot(self.registry,expected_revision=1,actor_ref="operator-test")
        result=self.call("registry.site.read",{"handle":"site-a"})
        self.assertEqual(result["result"]["registry_revision"],1)

    def test_error_details_never_exposed(self):
        self.bind_inspect()
        with patch.object(self.executor,"inspect_preview",side_effect=OSError("/private/secret-key")):
            result=self.call("preview.inspect",{"handle":"inspect-a"})
        self.assertEqual(result["status"],"failed")
        self.assertNotIn("secret",json.dumps(result))
        self.assertIsNone(result["result"])

    def test_session_sealed_after_first_call(self):
        gid=self.bind_site()
        self.call("tools.list",{})
        with self.assertRaisesRegex(c.ContractError,"sealed"):
            self.gateway.bind_site("later",self.assets,"research-a",1,grant_id=gid)

    def test_session_cap_fail_closed_without_eviction(self):
        with patch.object(c,"MAX_SESSION_CALLS",2):
            self.call("tools.list",{},"a")
            self.call("tools.list",{},"b")
            self.assertEqual(self.call("tools.list",{},"c")["reason"],"session-call-limit")
            self.assertEqual(self.call("tools.list",{},"a")["reason"],"duplicate-request-id")

    def test_wire_protocol_and_duplicate_json_keys(self):
        req=self.message("tools.list",{})
        result=json.loads(self.gateway.process(json.dumps(req).encode("utf-8")))
        self.assertEqual(result["schema_version"],c.RESPONSE)
        self.assertEqual(result["status"],"ok")
        for raw in (b"\xff",b"{}",b"x"*(c.MAX_REQUEST_BYTES+1),
                    b'{"schema_version":"evesite-forge/manager-tool-request/v1","request_id":"a","tool":"tools.list","tool":"production.deploy","arguments":{}}'):
            with self.subTest(raw=raw[:20]):
                self.assertEqual(json.loads(self.gateway.process(raw))["status"],"rejected")

    def test_proposal_no_arbitrary_instructions(self):
        self.bind_site()
        args={"handle":"site-a","intent":"review-release","reason_code":"operator-followup","command":"publish"}
        self.assertEqual(self.call("proposal.create",args)["status"],"rejected")
        args.pop("command")
        args["intent"]="production.deploy"
        self.assertEqual(self.call("proposal.create",args)["status"],"rejected")


if __name__=="__main__":
    unittest.main(verbosity=2)
