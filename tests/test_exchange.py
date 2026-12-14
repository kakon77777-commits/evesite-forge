from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.discovery.engine import digest
from core.forge import pipeline as p
from core.integrations import exchange as m, ledger as l
from core.manifest.contract import load_json
from core.release import planner as r

AT="2026-12-15T01:00:00Z"
LATER="2026-12-15T02:00:00Z"
REG=ROOT/"examples/registry/synthetic-registry.json"


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.registry=load_json(REG)
        self.policy=load_json(ROOT/"examples/integrations/synthetic-policy.json")
        self.catalog=load_json(ROOT/"examples/integrations/synthetic-catalog.json")
        self.path=self.root/"exchange.sqlite3"
        self.ledger=l.ExchangeLedger(self.path,create=True)
        self.addCleanup(self.ledger.close)

    def packet(self,issuer,records,*,at=AT):
        registry,policy=m.policy_for(self.registry,self.policy)
        return {**m.packet_header(registry,policy,issuer,"a"*64,at),"records":records}

    def candidate(self,repo="example-org/site-source",url="https://example.com/a/"):
        return {"kind":"website-candidate","repository":repo,"url":url}

    def save(self,packet):
        return self.ledger.save(self.registry,self.policy,packet,actor_ref="operator-test")

    def plan(self):
        src=self.root/"source"
        shutil.copytree(ROOT/"examples/forge/product",src)
        manifest=load_json(src/"manifest.json")
        policy=load_json(ROOT/"examples/release/synthetic-policy.json")
        target=policy["targets"][0]
        manifest["governance"]["policy_id"]=policy["policy_id"]
        manifest["deployment"]={k:target[k] for k in ("provider","strategy","target_id","mount_path")}
        manifest["release"]["request"]="preview"
        self.registry["sites"].append({"manifest":manifest,"aliases":[]})
        for issuer in self.policy["issuers"]:
            if issuer["role"] in m.REVIEWS:
                issuer["site_ids"].append(manifest["site_id"])
        directory=self.root/"preview"
        directory.mkdir(mode=0o700)
        with p.PreviewStore(directory,create=True) as store:
            result=store.build(manifest,src,"static",expected_generation=0)
            request={"schema_version":r.REQUEST,"site_id":manifest["site_id"],"target_id":target["target_id"],
                     "expected_generation":result["generation"],"build_id":result["build_id"]}
            return r.plan(store,manifest,policy,request)

    def review(self,plan,issuer,disposition="clear",*,at=AT,ref="synthetic-review"):
        return self.packet(issuer,[{"kind":"release-review","site_id":plan["request"]["site_id"],
            "plan_id":plan["plan_id"],"artifact_sha256":plan["artifact_sha256"],
            "reference_id":ref,"disposition":disposition}],at=at)

    def test_catalog_projection_real_shape(self):
        result=m.adapt_catalog(self.registry,self.policy,"catalog",self.catalog,observed_at=AT)
        self.assertEqual(len(result["packet"]["records"]),1)
        self.assertEqual(result["packet"]["records"][0],self.candidate())
        self.assertEqual(result["skipped_counts"],{"outside_scope":1,"missing_url":1,"unsupported_url":0})
        self.assertFalse(result["automatic_registration"])
        raw=json.dumps(result)
        self.assertNotIn("DO-NOT-EXPORT",raw)
        self.assertNotIn("maintainer",raw)
        self.assertEqual(result["packet"]["source_sha256"],digest(self.catalog))

    def test_catalog_unknown_schema(self):
        self.catalog["schema"]="unknown"
        with self.assertRaisesRegex(m.ExchangeError,"unsupported catalog"):
            m.adapt_catalog(self.registry,self.policy,"catalog",self.catalog,observed_at=AT)

    def test_catalog_unsafe_url_redacted(self):
        self.catalog["repositories"][0]["canonical_website"]="https://user:secret@example.com/?token=secret"
        result=m.adapt_catalog(self.registry,self.policy,"catalog",self.catalog,observed_at=AT)
        self.assertEqual(result["skipped_counts"]["unsupported_url"],1)
        self.assertNotIn("secret",json.dumps(result))

    def test_catalog_duplicate_scoped_repo(self):
        self.catalog["repositories"].append(deepcopy(self.catalog["repositories"][0]))
        with self.assertRaisesRegex(m.ExchangeError,"duplicate scoped"):
            m.adapt_catalog(self.registry,self.policy,"catalog",self.catalog,observed_at=AT)

    def test_canonical_policy_and_packet(self):
        value=self.packet("catalog",[self.candidate(url="https://EXAMPLE.COM:443/a/")])
        canonical=m.packet_for(self.registry,self.policy,value)
        self.assertEqual(canonical["records"],[self.candidate()])
        self.policy["issuers"].reverse()
        self.assertEqual(m.packet_for(self.registry,self.policy,value),canonical)

    def test_policy_rejects_outside_site_and_duplicate_issuer(self):
        self.policy["issuers"][1]["site_ids"].append("missing")
        with self.assertRaisesRegex(m.ExchangeError,"outside registry"):
            m.policy_for(self.registry,self.policy)
        self.policy["issuers"][1]["site_ids"].pop()
        self.policy["issuers"].append(deepcopy(self.policy["issuers"][0]))
        with self.assertRaisesRegex(m.ExchangeError,"duplicate issuer"):
            m.policy_for(self.registry,self.policy)

    def test_scope_and_role_denied(self):
        with self.assertRaisesRegex(m.ExchangeError,"repository outside"):
            self.save(self.packet("catalog",[self.candidate(repo="outside-org/site")]))
        with self.assertRaisesRegex(m.ExchangeError,"outside issuer role"):
            self.save(self.packet("security",[self.candidate()]))

    def test_unknown_fields_and_authority_claims_rejected(self):
        value=self.packet("catalog",[self.candidate()])
        value["execution_authorized"]=True
        with self.assertRaisesRegex(m.ExchangeError,"unknown fields"):
            self.save(value)
        value.pop("execution_authorized")
        value["records"][0]["token"]="synthetic"
        with self.assertRaisesRegex(m.ExchangeError,"unknown fields"):
            self.save(value)

    def test_registry_and_policy_hash_mismatch(self):
        value=self.packet("catalog",[self.candidate()])
        changed=deepcopy(self.registry)
        changed["as_of"]=AT
        with self.assertRaisesRegex(m.ExchangeError,"registry fingerprint"):
            self.ledger.save(changed,self.policy,value,actor_ref="operator-test")
        self.policy["policy_id"]="changed-policy"
        with self.assertRaisesRegex(m.ExchangeError,"policy fingerprint"):
            self.save(value)

    def test_duplicate_record_rejected(self):
        with self.assertRaisesRegex(m.ExchangeError,"duplicate or conflicting"):
            self.save(self.packet("catalog",[self.candidate(),self.candidate(url="https://EXAMPLE.COM:443/a/")]))

    def test_artifact_reference_roles_and_dispositions(self):
        for issuer in ("research","software","design","capability"):
            row={"kind":"artifact-reference","site_id":"research-a","artifact_sha256":"b"*64,
                 "reference_id":"synthetic-reference","disposition":"reviewed"}
            saved=self.save(self.packet(issuer,[row]))
            self.assertFalse(saved["grants_authority"])
        self.assertEqual(len(self.ledger.history()),4)
        row["site_id"]="product-c"
        with self.assertRaisesRegex(m.ExchangeError,"site outside"):
            self.save(self.packet("design",[row]))

    def test_idempotent_persistence_and_no_registry_mutation(self):
        first=self.save(self.packet("catalog",[self.candidate()]))
        second=self.save(self.packet("catalog",[self.candidate()]))
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["packet_id"],second["packet_id"])
        self.assertFalse(first["registry_mutated"])
        with l.ExchangeLedger(self.path) as other:
            self.assertEqual(other.get(first["packet_id"])["trust"],"unattested-exchange")
            result=other.candidates(self.registry,self.policy,as_of=AT)
        self.assertEqual(result["candidates"][0]["source_site_hints"],["research-a","research-b"])
        self.assertEqual(result["candidates"][0]["endpoint_site_hints"],["research-a"])

    def test_candidate_collision_and_freshness(self):
        self.save(self.packet("catalog",[self.candidate(),self.candidate(repo="example-org/product-source")]))
        fresh=self.ledger.candidates(self.registry,self.policy,as_of=AT)
        self.assertEqual(len(fresh["candidates"]),2)
        self.assertTrue(all(x["conflicting_repository_claims"] for x in fresh["candidates"]))
        stale=self.ledger.candidates(self.registry,self.policy,as_of=LATER,max_age_seconds=60)
        self.assertEqual(stale["candidates"],[])
        future=self.ledger.candidates(self.registry,self.policy,as_of="2026-12-15T00:59:59Z")
        self.assertEqual(future["candidates"],[])

    def test_policy_change_does_not_reuse_old_packets(self):
        self.save(self.packet("catalog",[self.candidate()]))
        self.policy["policy_id"]="new-policy"
        self.assertEqual(self.ledger.candidates(self.registry,self.policy,as_of=AT)["candidates"],[])

    def test_handoff_minimal_and_exact_recipient(self):
        result=m.handoff(self.registry,self.policy,"research","research-a")
        self.assertEqual(result["site"]["site_id"],"research-a")
        self.assertFalse(result["grants_authority"])
        self.assertNotIn("repository",json.dumps(result))
        self.assertNotIn("https://",json.dumps(result))
        self.assertNotIn("source",json.dumps(result))
        with self.assertRaisesRegex(m.ExchangeError,"recipient scope"):
            m.handoff(self.registry,self.policy,"research","product-c")

    def test_review_handoff_exact_plan(self):
        plan=self.plan()
        value=m.handoff(self.registry,self.policy,"compliance",plan["request"]["site_id"],plan=plan)
        self.assertEqual(value["review_subject"]["artifact_sha256"],plan["artifact_sha256"])
        self.assertEqual(value["review_subject"]["plan_id"],plan["plan_id"])
        self.assertNotIn("destination",json.dumps(value))
        with self.assertRaisesRegex(m.ExchangeError,"exact release plan"):
            m.handoff(self.registry,self.policy,"compliance","research-a")

    def test_review_missing_and_all_clear_still_hold(self):
        plan=self.plan()
        summary=self.ledger.reviews(self.registry,self.policy,plan,as_of=AT)
        self.assertEqual({x["reported_disposition"] for x in summary["reviews"]},{"missing"})
        self.save(self.review(plan,"security"))
        self.save(self.review(plan,"compliance"))
        summary=self.ledger.reviews(self.registry,self.policy,plan,as_of=AT)
        self.assertEqual({x["reported_disposition"] for x in summary["reviews"]},{"clear"})
        self.assertFalse(summary["execution_authorized"])
        self.assertEqual(summary["status"],"hold")

    def test_review_conflict_and_later_deny(self):
        plan=self.plan()
        self.save(self.review(plan,"security","clear"))
        self.save(self.review(plan,"security","hold",ref="other-review"))
        summary=self.ledger.reviews(self.registry,self.policy,plan,as_of=AT)
        security=next(x for x in summary["reviews"] if x["role"]=="security-review")
        self.assertEqual(security["reported_disposition"],"conflict")
        self.save(self.review(plan,"security","deny",at=LATER))
        summary=self.ledger.reviews(self.registry,self.policy,plan,as_of=LATER)
        security=next(x for x in summary["reviews"] if x["role"]=="security-review")
        self.assertEqual(security["reported_disposition"],"deny")

    def test_review_wrong_plan_or_artifact_not_reused(self):
        plan=self.plan()
        value=self.review(plan,"security")
        value["records"][0]["artifact_sha256"]="f"*64
        self.save(value)
        summary=self.ledger.reviews(self.registry,self.policy,plan,as_of=AT)
        self.assertEqual({x["reported_disposition"] for x in summary["reviews"]},{"missing"})

    def test_review_missing_role_explicit(self):
        plan=self.plan()
        self.policy["issuers"]=[x for x in self.policy["issuers"] if x["role"]!="security-review"]
        summary=self.ledger.reviews(self.registry,self.policy,plan,as_of=AT)
        self.assertEqual(summary["missing_roles"],["security-review"])
        self.assertFalse(summary["execution_authorized"])

    def test_review_expired_claim_not_current(self):
        plan=self.plan()
        self.save(self.review(plan,"security"))
        result=self.ledger.reviews(self.registry,self.policy,plan,as_of=LATER,max_age_seconds=60)
        self.assertEqual({x["reported_disposition"] for x in result["reviews"]},{"missing"})

    def test_review_manifest_drift_denied(self):
        plan=self.plan()
        self.registry["sites"][-1]["manifest"]["title"]="Different"
        with self.assertRaisesRegex(m.ExchangeError,"manifest differs"):
            self.ledger.reviews(self.registry,self.policy,plan,as_of=AT)

    def test_packet_tamper_detected(self):
        saved=self.save(self.packet("catalog",[self.candidate()]))
        self.ledger.db.execute("UPDATE packets SET body='{}'")
        with self.assertRaisesRegex(m.ExchangeError,"integrity mismatch"):
            self.ledger.get(saved["packet_id"])

    def test_checkout_database_rejected(self):
        with self.assertRaisesRegex(ValueError,"outside the source"):
            l.ExchangeLedger(ROOT/"forbidden-k14.sqlite3",create=True)

    def test_cli_candidates(self):
        self.save(self.packet("catalog",[self.candidate()]))
        proc=subprocess.run([sys.executable,"-m","core.integrations.ledger","--db",str(self.path),
            "candidates","--registry",str(REG),"--policy",str(ROOT/"examples/integrations/synthetic-policy.json"),
            "--as-of",AT],cwd=ROOT,capture_output=True,text=True,timeout=30)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(len(json.loads(proc.stdout)["candidates"]),1)


if __name__=="__main__":
    unittest.main(verbosity=2)
