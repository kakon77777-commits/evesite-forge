import base64
from copy import deepcopy
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.console import views as v, server as s
from core.discovery.engine import digest, import_capture
from core.forge import pipeline as p
from core.governance import broker as b
from core.health import ledger as h, probe
from core.manifest.contract import load_json
from core.registry.model import normalize
from core.release import ledger as r, planner
from core.resources import ledger as resources
from core.storage.ledger import AssetStore

AT="2026-12-15T01:00:00Z"
KEY=b"ab"*32
ADMIN=b"synthetic-k12-key-only"*2
REG=ROOT/"examples/registry/synthetic-registry.json"


class FakeProbe:
    def probe(self,url,timeout_seconds):
        return probe.result("http-success",200)


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.asset_path=self.root/"assets.sqlite3"
        self.snapshot=load_json(REG)
        with AssetStore(self.asset_path,create=True) as store:
            store.save_snapshot(self.snapshot,expected_revision=0,actor_ref="operator-test")
            capture=load_json(ROOT/"examples/discovery/synthetic-github-capture.json")
            store.import_report(import_capture(capture,self.snapshot))
        self.config={"schema_version":v.CONFIG,"scope":"operator-all-registered",
                     "registry_db":str(self.asset_path),"preview_store":None,"release_db":None,
                     "health_db":None,"health_scope":None,"resources_db":None,"governance_db":None}

    def dashboard(self):
        return v.Dashboard(self.config)

    def private_json(self,name,value):
        file=self.root/name
        file.write_text(json.dumps(value),encoding="utf-8")
        if os.name=="posix":
            file.chmod(0o600)
        return file

    def test_counts_filters_and_candidates(self):
        data=self.dashboard().overview(q="old-a",now=AT)
        self.assertEqual(data["statistics"]["counts"]["websites"],3)
        self.assertEqual(data["matched_sites"],1)
        self.assertEqual(data["sites"][0]["site_id"],"research-a")
        self.assertEqual(data["candidates"]["total"],2)
        self.assertIsNone(data["verified_live_websites"])
        self.assertIsNone(data["tasks"]["total"])

    def test_filter_type_and_lifecycle(self):
        result=self.dashboard().overview(site_type="research",lifecycle="operating",now=AT)
        self.assertEqual(result["matched_sites"],2)
        self.assertEqual(self.dashboard().overview(site_type="research",lifecycle="candidate",now=AT)["matched_sites"],0)

    def test_selected_site_canonical_only(self):
        data=self.dashboard().overview(site_id="research-a",now=AT)
        self.assertEqual(data["selected_site"]["site_id"],"research-a")
        self.assertEqual(len(data["selected_site"]["endpoints"]),3)
        with self.assertRaises(v.ConsoleError):
            self.dashboard().overview(site_id="old-a",now=AT)

    def test_optional_ledgers_not_configured_unknown(self):
        data=self.dashboard().overview(now=AT)
        for name in ("preview","release","health","resources","audit"):
            self.assertEqual(data[name],{"state":"not-configured","data":None})
        self.assertFalse(data["external_execution_authorized"])

    def test_empty_registry_does_not_infer_zero(self):
        empty=self.root/"empty.sqlite3"
        with AssetStore(empty,create=True):
            pass
        self.config["registry_db"]=str(empty)
        data=self.dashboard().overview(now=AT)
        self.assertIsNone(data["statistics"])
        self.assertEqual(data["registry_revision"],0)
        self.assertEqual(data["health"]["state"],"registry-unobserved")

    def test_config_rejects_relative_path_or_unapproved_scope(self):
        for patch_value in ({"registry_db":"relative.db"},{"scope":"all"},{"health_db":str(self.asset_path)},
                            {"token":"secret"}):
            with self.subTest(patch_value=patch_value),self.assertRaises(ValueError):
                v.Dashboard({**self.config,**patch_value})

    def test_checkout_file_rejected(self):
        with self.assertRaises(ValueError):
            v.private_file(REG)

    def test_readonly_sqlite_and_no_file_mutation(self):
        before=hashlib.sha256(self.asset_path.read_bytes()).hexdigest()
        with v.readonly(self.asset_path,0x45534631,1) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM snapshots")
        self.dashboard().overview(now=AT)
        self.assertEqual(hashlib.sha256(self.asset_path.read_bytes()).hexdigest(),before)

    def test_registry_tamper_fails_closed(self):
        with sqlite3.connect(self.asset_path) as db:
            db.execute("UPDATE snapshots SET digest=?",("f"*64,))
        with self.assertRaisesRegex(v.ConsoleError,"integrity mismatch"):
            self.dashboard().overview(now=AT)

    def test_optional_wrong_database_unavailable(self):
        self.config["release_db"]=str(self.asset_path)
        self.assertEqual(self.dashboard().overview(now=AT)["release"],{"state":"unavailable","data":None})

    def test_private_preview_and_release_views(self):
        src=self.root/"source"
        shutil.copytree(ROOT/"examples/forge/product",src)
        manifest=load_json(src/"manifest.json")
        policy=load_json(ROOT/"examples/release/synthetic-policy.json")
        target=policy["targets"][0]
        manifest["governance"]["policy_id"]=policy["policy_id"]
        manifest["deployment"]={k:target[k] for k in ("provider","strategy","target_id","mount_path")}
        manifest["release"]["request"]="preview"
        # Add fixture site to registry; preview and release use exact same ID.
        self.snapshot["sites"].append({"manifest":manifest,"aliases":[]})
        with AssetStore(self.asset_path) as store:
            store.save_snapshot(self.snapshot,expected_revision=1,actor_ref="operator-test")
        directory=self.root/"previews"
        directory.mkdir(mode=0o700)
        release_path=self.root/"release.sqlite3"
        with p.PreviewStore(directory,create=True) as preview, r.ReleaseLedger(release_path,create=True) as ledger:
            built=preview.build(manifest,src,"static",expected_generation=0)
            req={"schema_version":planner.REQUEST,"site_id":manifest["site_id"],"target_id":target["target_id"],
                 "build_id":built["build_id"],"expected_generation":built["generation"]}
            registered=ledger.register(preview,manifest,policy,req,actor_ref="operator-test",recorded_at=AT)
        self.config.update(preview_store=str(directory),release_db=str(release_path))
        data=self.dashboard().overview(site_id=manifest["site_id"],now=AT)
        self.assertEqual(data["preview"]["data"]["current"]["generation"],1)
        self.assertFalse(data["preview"]["data"]["current"]["deployed"])
        self.assertEqual(data["release"]["data"]["releases"][0]["release_id"],registered["release_id"])
        self.assertIsNone(data["release"]["data"]["verified_production_release"])
        self.assertNotIn(str(directory),json.dumps(data))
        self.assertEqual(self.dashboard().overview(now=AT)["preview"]["state"],"select-site")

    def test_health_resource_and_audit_integration(self):
        health_path=self.root/"health.sqlite3"
        scope=load_json(ROOT/"examples/health/synthetic-scope.json")
        scope_path=self.private_json("health-scope.json",scope)
        with h.HealthLedger(health_path,create=True) as store:
            store.run(self.snapshot,scope,execute=True,transport=FakeProbe(),clock=lambda:AT)
        resource_path=self.root/"resources.sqlite3"
        fixture=load_json(ROOT/"examples/resources/synthetic-resource-template.json")
        fixture["registry_sha256"]=digest(normalize(self.snapshot))
        with resources.ResourceLedger(resource_path,create=True) as store:
            store.save(self.snapshot,fixture,expected_revision=0,actor_ref="operator-test")
        broker_path=self.root/"governance.sqlite3"
        with b.Broker(broker_path,create=True,operator_key=ADMIN) as broker:
            req=b.request("registry.site.read","research-a","registry-local",{"revision":1})
            grant=broker.grant({"schema_version":b.GRANT,"principal_id":"web-manager","executor_id":"local-executor",
                                "request":req,"valid_from":AT,"expires_at":"2026-12-15T02:00:00Z","max_uses":1},
                               operator_key=ADMIN,now=AT)
            ticket=broker.issue(grant["grant_id"],req,principal_id="web-manager",now=AT)["ticket"]
        self.config.update(health_db=str(health_path),health_scope=str(scope_path),
                           resources_db=str(resource_path),governance_db=str(broker_path))
        data=self.dashboard().overview(now=AT)
        self.assertEqual(data["health"]["data"]["fresh_outcome_counts"],{"http-success":2})
        self.assertEqual(data["resources"]["data"]["cost_by_currency"]["USD"]["fixed_monthly_equivalent"],
                         {"numerator_minor":1750,"denominator":3})
        self.assertEqual(data["audit"]["data"]["events"][0]["event"],"ticket-issued")
        body=json.dumps(data)
        for secret in (ADMIN.decode(),ticket,"ticket_hash","key_hash"):
            self.assertNotIn(secret,body)
        page=s.render(data)
        self.assertIn("網域、DNS、TLS 與成本",page)
        self.assertIn("35/6",page)

    def test_html_escapes_untrusted_text(self):
        self.snapshot["sites"][0]["manifest"]["title"]='<script>alert(1)</script>'
        with AssetStore(self.asset_path) as store:
            store.save_snapshot(self.snapshot,expected_revision=1,actor_ref="operator-test")
        page=s.render(self.dashboard().overview(now=AT,q="<script>"))
        self.assertIn("&lt;script&gt;",page)
        self.assertNotIn("<script",page)
        self.assertIn('action="/"',page)

    def test_query_strict_and_no_arbitrary_paths(self):
        path,query=s.query("/?q=research&type=research&site=research-a")
        self.assertEqual(path,"/")
        self.assertEqual(query["site_id"],"research-a")
        for path in ("/?file=/etc/passwd","/?q=a&q=b","//evil.example/","/style.css?x=1","/?q=%FF"):
            with self.subTest(path=path),self.assertRaises(ValueError):
                s.query(path)

    def test_key_file_exact_format(self):
        path=self.root/"console.key"
        path.write_bytes(KEY)
        if os.name=="posix":
            path.chmod(0o600)
        self.assertEqual(s.key_bytes(path),KEY)
        path.write_bytes(b"password")
        with self.assertRaises(v.ConsoleError):
            s.key_bytes(path)

    def test_http_auth_readonly_and_security_headers(self):
        server=s.ConsoleServer(self.dashboard(),KEY,port=0)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join,3)
        self.addCleanup(server.shutdown)
        auth="Basic "+base64.b64encode(b"operator:"+KEY).decode("ascii")

        def call(path="/",method="GET",headers=None):
            conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=5)
            try:
                conn.request(method,path,headers=headers or {})
                response=conn.getresponse()
                return response.status,dict(response.getheaders()),response.read()
            finally:
                conn.close()

        status,headers,body=call()
        self.assertEqual(status,401)
        self.assertIn("Basic",headers["WWW-Authenticate"])
        self.assertEqual(call(headers={"Authorization":"Basic invalid"})[0],401)
        self.assertEqual(call("/style.css")[0],401)
        status,headers,body=call(headers={"Authorization":auth})
        self.assertEqual(status,200)
        self.assertIn("網站清冊".encode(),body)
        self.assertEqual(headers["Cache-Control"],"no-store")
        self.assertEqual(headers["X-Frame-Options"],"DENY")
        self.assertIn("default-src 'none'",headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin",headers)
        status,_,body=call("/api/overview",headers={"Authorization":auth})
        self.assertEqual(status,200)
        self.assertTrue(json.loads(body)["read_only"])
        self.assertEqual(call("/style.css",headers={"Authorization":auth})[0],200)
        self.assertEqual(call("/unknown",headers={"Authorization":auth})[0],404)
        self.assertEqual(call("/?file=secret",headers={"Authorization":auth})[0],400)
        self.assertEqual(call(method="POST",headers={"Authorization":auth})[0],405)
        self.assertEqual(call(headers={"Authorization":auth,"Host":"evil.example"})[0],400)
        self.assertEqual(call(headers={"Authorization":auth,"Origin":"https://evil.example"})[0],403)
        self.assertEqual(call(headers={"Authorization":auth,"Sec-Fetch-Site":"cross-site"})[0],403)
        self.assertEqual(call(headers={"Authorization":auth,"Content-Length":"1"})[0],400)
        self.assertEqual(call(headers={"Authorization":auth,"Host":server.host_header})[0],200)
        self.assertEqual(server.server_address[0],"127.0.0.1")

    def test_render_missing_data_is_not_zero(self):
        page=s.render(self.dashboard().overview(now=AT))
        self.assertIn("實際上線數量未知",page)
        self.assertIn("Production HOLD",page)
        self.assertIn("K16",page)


if __name__=="__main__":
    unittest.main(verbosity=2)
