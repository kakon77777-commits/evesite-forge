from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.forge import generator as g, pipeline as p, parallel as a
from core.governance import broker as b, executor as e
from core.manager import gateway as w
from core.manifest.contract import load_json
from core.storage.ledger import AssetStore
from core.tasks import ledger as l, model as m

AT="2026-12-15T01:00:00Z"
LATER="2026-12-15T01:01:00Z"
END="2026-12-15T02:00:00Z"
KEY=b"synthetic-concurrency-test-key"*2


class ParallelBuilds(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=self.root/"previews"
        self.store.mkdir(mode=0o700)
        with p.PreviewStore(self.store,create=True):
            pass
        self.jobs=[self.job("site-a"),self.job("site-b")]

    def job(self,sid):
        source=self.root/sid
        shutil.copytree(ROOT/"examples/forge/product",source)
        manifest=load_json(source/"manifest.json")
        manifest["site_id"]=sid
        spec=load_json(source/"source/site.json")
        spec["site_id"]=sid
        (source/"source/site.json").write_text(json.dumps(spec),encoding="utf-8")
        return {"site_id":sid,"manifest":manifest,"source_base":source,"engine":"static","expected_generation":0}

    def batch(self,workers=2,budget=2*a.RESERVATION_BYTES):
        return a.build_batch(self.store,self.jobs,workers=workers,budget_bytes=budget)

    def test_render_concurrency_real_barrier(self):
        barrier=threading.Barrier(2,timeout=8)
        threads=set()
        lock=threading.Lock()
        original=g.render_inputs
        def render(*args):
            with lock:
                threads.add(threading.get_ident())
            barrier.wait()
            return original(*args)
        with patch.object(g,"render_inputs",side_effect=render):
            result=self.batch()
        self.assertEqual(result["counts"]["ok"],2)
        self.assertEqual(len(threads),2)
        self.assertEqual(result["limits"]["effective_workers"],2)
        self.assertEqual([r["site_id"] for r in result["results"]],["site-a","site-b"])

    def test_writer_lock_not_held_during_render(self):
        original=g.render_inputs
        def render(*args):
            # Separate connection must acquire write lock while render is active.
            db=sqlite3.connect(self.store/"previews.sqlite3",timeout=0.5,isolation_level=None)
            try:
                db.execute("BEGIN IMMEDIATE")
                db.execute("ROLLBACK")
            finally:
                db.close()
            return original(*args)
        with patch.object(g,"render_inputs",side_effect=render):
            result=self.batch(workers=1)
        self.assertEqual(result["counts"]["ok"],2)

    def test_nominal_budget_reduces_workers(self):
        result=self.batch(workers=8,budget=a.RESERVATION_BYTES)
        self.assertEqual(result["limits"]["effective_workers"],1)
        self.assertEqual(result["limits"]["nominal_reserved_bytes"],a.RESERVATION_BYTES)
        self.assertEqual(result["counts"]["ok"],2)

    def test_invalid_bounds_before_build(self):
        for workers,budget in ((0,a.RESERVATION_BYTES),(True,a.RESERVATION_BYTES),(9,a.RESERVATION_BYTES),
                               (1,a.RESERVATION_BYTES-1),(1,a.MAX_BUDGET_BYTES+1)):
            with self.subTest(workers=workers,budget=budget),self.assertRaises(p.PipelineError):
                self.batch(workers,budget)
        with p.PreviewStore(self.store) as store:
            self.assertIsNone(store.head("site-a"))

    def test_duplicate_site_rejected_before_build(self):
        self.jobs.append(self.jobs[0])
        with self.assertRaisesRegex(p.PipelineError,"duplicate"):
            self.batch()
        with p.PreviewStore(self.store) as store:
            self.assertIsNone(store.head("site-a"))

    def test_cache_hits_skip_render(self):
        self.batch()
        for job in self.jobs:
            job["expected_generation"]=1
        with patch.object(g,"render_inputs",side_effect=AssertionError("no render on hit")):
            result=self.batch()
        self.assertEqual(result["counts"]["cache_hits"],2)
        self.assertEqual(result["counts"]["rendered"],0)
        self.assertTrue(all(r["generation"]==1 for r in result["results"]))

    def test_failure_preserves_previous_head_and_other_progress(self):
        self.batch()
        for job in self.jobs:
            job["expected_generation"]=1
        before={}
        with p.PreviewStore(self.store) as store:
            before={j["site_id"]:store.current(j["site_id"])["build_id"] for j in self.jobs}
        (self.jobs[0]["source_base"]/"source/site.json").write_text("invalid",encoding="utf-8")
        self.jobs[1]["manifest"]["title"]="Changed B"
        result=self.batch()
        self.assertEqual(result["counts"]["failed"],1)
        self.assertEqual(result["counts"]["ok"],1)
        with p.PreviewStore(self.store) as store:
            self.assertEqual(store.current("site-a")["build_id"],before["site-a"])
            self.assertNotEqual(store.current("site-b")["build_id"],before["site-b"])
            self.assertEqual(store.current("site-b")["generation"],2)

    def test_competing_same_site_generation_only_one_commit(self):
        job=self.jobs[0]
        barrier=threading.Barrier(2,timeout=8)
        original=g.render_inputs
        def render(*args):
            barrier.wait()
            return original(*args)
        def build(title):
            manifest=deepcopy(job["manifest"])
            manifest["title"]=title
            try:
                with p.PreviewStore(self.store) as store:
                    return store.build(manifest,job["source_base"],"static",expected_generation=0)
            except p.PipelineError as exc:
                return str(exc)
        with patch.object(g,"render_inputs",side_effect=render),ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(build,["First","Second"]))
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        self.assertIn("stale preview generation",results)
        with p.PreviewStore(self.store) as store:
            self.assertEqual(len(store.history("site-a")),1)
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM builds").fetchone()[0],1)
            self.assertEqual(store.recover()["orphan_objects"],[])

    def test_renderer_change_rejected_before_promotion(self):
        with patch.object(p,"code_identity",side_effect=["a"*64,"b"*64]):
            with p.PreviewStore(self.store) as store, self.assertRaisesRegex(p.PipelineError,"renderer changed"):
                store.build(self.jobs[0]["manifest"],self.jobs[0]["source_base"],"static",expected_generation=0)
        with p.PreviewStore(self.store) as store:
            self.assertIsNone(store.head("site-a"))

    def test_corrupted_cache_isolated(self):
        self.batch()
        for j in self.jobs:
            j["expected_generation"]=1
        with p.PreviewStore(self.store) as store:
            current=store.current("site-a")
        (self.store/current["artifact_directory"]/"index.html").write_text("tampered")
        result=self.batch()
        self.assertEqual(result["counts"]["failed"],1)
        self.assertEqual(result["counts"]["cache_hits"],1)
        self.assertNotIn(str(self.root),json.dumps(result))

    def test_stress_distinct_sites_and_repeat(self):
        self.jobs.extend(self.job(f"site-{i:02d}") for i in range(12))
        first=self.batch(workers=4,budget=4*a.RESERVATION_BYTES)
        self.assertEqual(first["counts"]["ok"],14)
        for job in self.jobs:
            job["expected_generation"]=1
        second=self.batch(workers=4,budget=4*a.RESERVATION_BYTES)
        self.assertEqual(second["counts"]["cache_hits"],14)
        self.assertTrue(all(x["generation"]==1 for x in second["results"]))
        with p.PreviewStore(self.store) as store:
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM builds").fetchone()[0],14)

    def test_cli_partial_failure_exit(self):
        jobs=[]
        for j in self.jobs:
            file=j["source_base"]/"manifest.json"
            file.write_text(json.dumps(j["manifest"]),encoding="utf-8")
            jobs.append({**j,"manifest":str(file),"source_base":str(j["source_base"])})
        jobs[0]["manifest"]=str(self.root/"missing.json")
        request=self.root/"batch.json"
        request.write_text(json.dumps({"schema_version":p.BATCH,"jobs":jobs}),encoding="utf-8")
        proc=subprocess.run([sys.executable,"-m","core.forge.parallel","--store",str(self.store),
                             "--request",str(request),"--workers","2","--budget-mib","20"],
                            cwd=ROOT,capture_output=True,text=True,timeout=30)
        self.assertEqual(proc.returncode,1,proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["counts"]["ok"],1)


class ParallelTasks(unittest.TestCase):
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
        self.executor=e.LocalExecutor(self.broker,executor_id="executor-test")
        self.gateway=w.ManagerGateway(self.broker,self.executor,principal_id="manager-test",
                                      session_id="session-test",clock=lambda:AT)
        for handle,sid in (("site-a","research-a"),("site-b","research-b"),("site-c","product-c")):
            req,_=e.registry_input(self.assets,sid,1,target_id="registry-local")
            grant=self.broker.grant({"schema_version":b.GRANT,"principal_id":"manager-test",
                "executor_id":"executor-test","request":req,"valid_from":AT,"expires_at":END,"max_uses":10},
                operator_key=KEY,now=AT)
            self.gateway.bind_site(handle,self.assets,sid,1,grant_id=grant["grant_id"])
        self.policy={"schema_version":m.POLICY,"daily_attempt_limit":10,"lease_seconds":60,
                     "retry_delay_seconds":30,"max_parallel_sites":2}
        self.path=self.root/"tasks.sqlite3"
        self.ledger=l.TaskLedger(self.path,create=True,operator_key=KEY,policy=self.policy)
        self.addCleanup(self.ledger.close)

    def queue(self,handle,reason="routine-review"):
        task=self.ledger.submit(self.gateway,self.gateway.event_proposal(handle,"read-site",reason),now=AT)
        return self.ledger.review(task["task_id"],{"schema_version":m.REVIEW,"expected_revision":1,
            "decision":"approve","max_attempts":1,"not_before":AT,"deadline":END},
            operator_key=KEY,actor_ref="test-operator",now=AT)

    def test_distinct_site_claims_and_global_limit(self):
        for handle in ("site-a","site-b","site-c"):
            self.queue(handle)
        one=self.ledger.claim(self.gateway,now=AT)["claim"]
        with l.TaskLedger(self.path) as other:
            two=other.claim(self.gateway,now=AT)["claim"]
            self.assertEqual(other.claim(self.gateway,now=AT)["status"],"busy")
        self.assertNotEqual(one["task"]["proposal"]["site_id"],two["task"]["proposal"]["site_id"])
        self.assertEqual(self.ledger.summary(as_of=AT)["concurrency"]["running"],2)

    def test_same_site_excluded_across_connections(self):
        self.queue("site-a")
        self.queue("site-a","version-check")
        self.ledger.claim(self.gateway,now=AT)
        with l.TaskLedger(self.path) as other:
            self.assertEqual(other.claim(self.gateway,now=AT)["status"],"busy")

    def test_ambiguous_site_quarantine_other_site_continues(self):
        self.queue("site-a")
        first=self.ledger.claim(self.gateway,now=AT)["claim"]
        self.queue("site-a","version-check")
        self.queue("site-b")
        result=self.ledger.claim(self.gateway,now=LATER)
        self.assertEqual(result["claim"]["task"]["proposal"]["site_id"],"research-b")
        summary=self.ledger.summary(as_of=LATER)
        self.assertEqual(summary["concurrency"]["quarantined_site_ids"],["research-a"])
        self.assertEqual(self.ledger.get(first["task"]["task_id"])["reason"],"attempt-outcome-unknown")

    def test_reconcile_explicit_key_and_revision(self):
        self.queue("site-a")
        first=self.ledger.claim(self.gateway,now=AT)["claim"]["task"]
        self.queue("site-a","version-check")
        self.ledger.recover(now=LATER)
        self.assertEqual(self.ledger.claim(self.gateway,now=LATER)["status"],"busy")
        record=self.ledger.get(first["task_id"])
        for key,revision in ((b"x"*32,record["revision"]),(KEY,record["revision"]-1)):
            with self.subTest(revision=revision),self.assertRaises(ValueError):
                self.ledger.reconcile_ambiguous(first["task_id"],expected_revision=revision,
                    operator_key=key,actor_ref="test-operator",now=LATER)
        result=self.ledger.reconcile_ambiguous(first["task_id"],expected_revision=record["revision"],
                     operator_key=KEY,actor_ref="test-operator",now=LATER)
        self.assertTrue(result["created"])
        self.assertIsNone(result["verified_outcome"])
        self.assertEqual(self.ledger.get(first["task_id"])["state"],"escalated")
        self.assertEqual(self.ledger.claim(self.gateway,now=LATER)["status"],"claimed")
        self.assertEqual(self.ledger.summary(as_of=LATER)["concurrency"]["quarantined_site_ids"],[])

    def test_v1_migration_retains_history_and_default(self):
        legacy=self.root/"legacy.sqlite3"
        policy={k:v for k,v in self.policy.items() if k!="max_parallel_sites"}
        with l.TaskLedger(legacy,create=True,operator_key=KEY,policy=policy) as store:
            task=store.submit(self.gateway,self.gateway.event_proposal("site-a","read-site","routine-review"),now=AT)
            store.db.execute("DROP TABLE reconciliations")
            store.db.execute("PRAGMA user_version=1")
        with l.TaskLedger(legacy) as store:
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0],2)
            self.assertEqual(store.get(task["task_id"])["state"],"proposed")
            self.assertEqual(store.summary(as_of=AT)["concurrency"]["max_parallel_sites"],1)

    def test_policy_parallel_limit_bounded(self):
        for value in (0,True,9):
            with self.subTest(value=value),self.assertRaises(ValueError):
                m.policy({**self.policy,"max_parallel_sites":value})


if __name__=="__main__":
    unittest.main(verbosity=2)
