"""K19 full-chain synthetic acceptance. No real external requests.

Runs in a new private temporary directory, using committed synthetic fixtures.
Outputs evidence only after the checks execute. Failure exits nonzero.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from core.console import views, server
from core.discovery.engine import digest, import_capture
from core.forge import pipeline as p, parallel as parallel
from core.governance import broker as b, executor as e
from core.handoff import bundle as h
from core.health import ledger as health, probe
from core.integrations import exchange as x, ledger as exchange
from core.manager import gateway as manager
from core.manifest.contract import load_json, migrate_legacy
from core.registry.model import normalize
from core.release import planner as planner, ledger as release
from core.resources import ledger as resources
from core.storage.ledger import AssetStore
from core.tasks import ledger as tasks, model as tm

ROOT = Path(__file__).resolve().parents[2]
AT = "2026-12-15T01:00:00Z"
END = "2026-12-15T02:00:00Z"
# Synthetic keys only; never used in actual operator configuration.
KEY = b"k19-synthetic-governance-test-only" * 2
TASK_KEY = b"k19-synthetic-task-test-only" * 2
PLAN_KEY = b"k19-synthetic-plan-test-only" * 2
VERSION = "evesite-forge/synthetic-acceptance/v1"


class AcceptanceError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise AcceptanceError(reason)


class FakeHealth:
    def probe(self, url, timeout_seconds):
        return probe.result("http-success", 200)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    path.chmod(0o600)


def stage_source(root, manifest, source, label):
    raw = h.package(manifest, source, "static", producer_ref="synthetic-k19")
    pins = h.inspect_receipt(raw)
    target = root / label
    expected = {"expected_archive_sha256": pins["archive_sha256"], "expected_handoff_id": pins["handoff_id"]}
    h.accept(raw, target, accept=True, **expected)
    require(h.verify_stage(target, **expected) == pins, "handoff verification")
    return target, pins, load_json(target / "manifest.json")


def release_manifest(manifest, policy):
    # Explicit synthetic operator target binding, not an authority transfer.
    value = deepcopy(manifest)
    value["governance"]["policy_id"] = policy["policy_id"]
    value["deployment"] = {k: policy["targets"][0][k] for k in
                           ("provider", "strategy", "target_id", "mount_path")}
    value["release"]["request"] = "preview"
    return value


def request(manifest, result):
    return {"schema_version": planner.REQUEST, "site_id": manifest["site_id"],
            "target_id": manifest["deployment"]["target_id"],
            "expected_generation": result["generation"], "build_id": result["build_id"]}


def run():
    checks = []

    def record(name, evidence):
        checks.append({"id": name, "status": "pass", "evidence": evidence})

    with tempfile.TemporaryDirectory(prefix="esf-k19-") as tmp:
        root = Path(tmp)
        src = root / "source"
        shutil.copytree(ROOT / "examples/forge/product", src)
        original = load_json(src / "manifest.json")
        snapshot = load_json(ROOT / "examples/registry/synthetic-registry.json")
        # Real legacy repository data, local source migration only; no live endpoint verification.
        legacy = migrate_legacy()
        require({m["site_id"] for m in legacy} == {"gwsm","theory-interface"}, "legacy identities")
        record("legacy-source-compatibility", {"reference_manifests": len(legacy), "live_verified": False})

        store_dir = root / "previews"
        store_dir.mkdir(mode=0o700)
        policy = load_json(ROOT / "examples/release/synthetic-policy.json")
        stage1, pins1, manifest1 = stage_source(root, original, src, "accepted-one")
        m1 = release_manifest(manifest1, policy)
        # Rebinding only in memory; original staged archive remains unmodified.
        sid = m1["site_id"]
        snapshot["sites"].append({"manifest": m1, "aliases": []})
        asset_db = root / "assets.sqlite3"
        release_db = root / "release.sqlite3"

        with AssetStore(asset_db, create=True) as assets, \
             p.PreviewStore(store_dir, create=True) as previews, \
             release.ReleaseLedger(release_db, create=True) as releases:
            assets.save_snapshot(snapshot, expected_revision=0, actor_ref="operator-test")
            capture = load_json(ROOT / "examples/discovery/synthetic-github-capture.json")
            assets.import_report(import_capture(capture,snapshot))
            first = previews.build(m1, stage1, "static", expected_generation=0)
            require(previews.current(sid)["receipt"]["projection_sha256"] == pins1["projection_sha256"], "intake/build projection")
            require(previews.build(m1,stage1,"static",expected_generation=1)["cache"] == "hit", "warm cache")
            record("handoff-and-preview", {"source_bundle_verified": True,"cache_hit": True,
                                            "producer_authenticated": False,"build_id": first["build_id"]})
            req1 = request(m1,first)
            rel1 = releases.register(previews,m1,policy,req1,actor_ref="operator-test",recorded_at=AT)
            approval = planner.approve(rel1["plan"],expected_plan_id=rel1["plan"]["plan_id"],key=PLAN_KEY,
                                      actor_ref="operator-test",ttl_seconds=60,now=AT)
            decision = planner.evaluate(rel1["plan"],approval,PLAN_KEY,now=AT)
            require(decision["local_plan_review_verified"] and not decision["execution_authorized"], "release authority")
            releases.rehearse_release(previews,policy,rel1["release_id"],expected_generation=0,
                                      actor_ref="operator-test",recorded_at=AT)

            spec = load_json(src / "source/site.json")
            spec["pages"][0]["summary"] = "Synthetic revised version."
            write_json(src / "source/site.json",spec)
            stage2,pins2,manifest2 = stage_source(root,original,src,"accepted-two")
            m2 = release_manifest(manifest2,policy)
            second = previews.build(m2,stage2,"static",expected_generation=1)
            require(second["artifact_sha256"] != first["artifact_sha256"],"changed artifact")
            require(previews.current(sid)["receipt"]["projection_sha256"] == pins2["projection_sha256"],"second projection")
            snapshot["sites"][-1]["manifest"] = m2
            snapshot["as_of"] = AT
            assets.save_snapshot(snapshot,expected_revision=1,actor_ref="operator-test")
            rel2 = releases.register(previews,m2,policy,request(m2,second),actor_ref="operator-test",recorded_at=AT)
            releases.rehearse_release(previews,policy,rel2["release_id"],expected_generation=1,
                                      actor_ref="operator-test",recorded_at=AT)
            rollback = releases.rollback_plan(previews,policy,rel2["channel_id"],rel1["release_id"],expected_generation=2)
            rolled = releases.rehearse_rollback(previews,policy,rel2["channel_id"],rel1["release_id"],
                expected_generation=2,expected_plan_id=rollback["rollback_plan_id"],actor_ref="operator-test",recorded_at=AT)
            require(rolled["generation"] == 3 and rolled["release_id"] == rel1["release_id"],"rehearsal rollback")
            require(previews.current(sid)["generation"] == 2 and releases.status(rel2["channel_id"])["verified_production_release"] is None,
                    "production/preview separation")
            claim = {"schema_version":release.CLAIM,"release_id":rel2["release_id"],"plan_id":rel2["plan"]["plan_id"],
                     "site_id":sid,"target_id":m2["deployment"]["target_id"],"provider":"github-pages",
                     "provider_deployment_id":"synthetic-k19-attempt","artifact_sha256":second["artifact_sha256"],
                     "outcome":"succeeded","observed_at":AT,"endpoint":"https://example.com/"}
            imported = releases.import_receipt(claim)
            require(imported["verified_deployed"] is None and not imported["changes_production_pointer"],"unattested receipt")
            record("release-rehearsal-and-rollback",{"release_versions":2,"rehearsal_generation":3,
                    "preview_generation":2,"verified_production_release":None,"external_requests":0})

            # K14 independently scoped upstream claims; even unanimous clear stays HOLD.
            ep = load_json(ROOT/"examples/integrations/synthetic-policy.json")
            for issuer in ep["issuers"]:
                if issuer["role"] in x.REVIEWS:
                    issuer["site_ids"].append(sid)
            reg, ep = x.policy_for(snapshot,ep)
            with exchange.ExchangeLedger(root/"exchange.sqlite3",create=True) as ex:
                catalog = load_json(ROOT/"examples/integrations/synthetic-catalog.json")
                adapted = x.adapt_catalog(reg,ep,"catalog",catalog,observed_at=AT)
                ex.save(reg,ep,adapted["packet"],actor_ref="operator-test")
                for issuer in ("compliance","security"):
                    packet = {**x.packet_header(reg,ep,issuer,"a"*64,AT),"records":[{
                        "kind":"release-review","site_id":sid,"reference_id":"synthetic-review",
                        "plan_id":rel2["plan"]["plan_id"],"artifact_sha256":second["artifact_sha256"],"disposition":"clear"}]}
                    ex.save(reg,ep,packet,actor_ref="operator-test")
                reviewed=ex.reviews(reg,ep,rel2["plan"],as_of=AT)
                require(len(reviewed["reviews"])==2 and all(v["reported_disposition"]=="clear" for v in reviewed["reviews"])
                        and not reviewed["execution_authorized"],"upstream review hold")
                require(len(ex.candidates(reg,ep,as_of=AT)["candidates"])==1,"catalog projection")
            record("enterprise-exchange",{"fresh_review_claims":2,"release_status":"hold","authenticated":False})

            health_db=root/"health.sqlite3"
            health_scope=load_json(ROOT/"examples/health/synthetic-scope.json")
            scope_file=root/"scope.json"
            write_json(scope_file,health_scope)
            with health.HealthLedger(health_db,create=True) as monitor:
                observed=monitor.run(snapshot,health_scope,execute=True,transport=FakeHealth(),clock=lambda:AT)
                require(observed["observed_counts"]=={"http-success":2},"synthetic health")
            resource_db=root/"resources.sqlite3"
            fixture=load_json(ROOT/"examples/resources/synthetic-resource-template.json")
            fixture["registry_sha256"]=digest(normalize(snapshot))
            with resources.ResourceLedger(resource_db,create=True) as resource:
                resource.save(snapshot,fixture,expected_revision=0,actor_ref="operator-test")
                report=resource.summary(snapshot,as_of=AT)["summary"]
                require(report["verified_total_cost"] is None and report["cost_by_currency"]["USD"]["fixed_monthly_equivalent"]
                        =={"numerator_minor":1750,"denominator":3},"resource semantics")
            record("health-and-resource-evidence",{"mocked_health_responses":2,"verified_live_websites":None,
                                                  "verified_total_cost":None})

            governance_db=root/"governance.sqlite3"
            task_db=root/"tasks.sqlite3"
            with b.Broker(governance_db,create=True,operator_key=KEY) as broker, \
                 tasks.TaskLedger(task_db,create=True,operator_key=TASK_KEY,policy={
                     "schema_version":tm.POLICY,"daily_attempt_limit":10,"lease_seconds":60,
                     "retry_delay_seconds":30,"max_parallel_sites":2}) as ledger:
                executor=e.LocalExecutor(broker,executor_id="executor-test")
                req,_=e.preview_input(previews,sid,2,target_id="preview-local")
                grant=broker.grant({"schema_version":b.GRANT,"principal_id":"manager-test","executor_id":"executor-test",
                    "request":req,"valid_from":AT,"expires_at":END,"max_uses":2},operator_key=KEY,now=AT)["grant_id"]
                gateway=manager.ManagerGateway(broker,executor,principal_id="manager-test",session_id="k19-session",clock=lambda:AT)
                gateway.bind_preview("version-current",previews,sid,2,grant_id=grant)
                prop=gateway.event_proposal("version-current","read-preview","routine-review")
                task=ledger.submit(gateway,prop,now=AT)
                require(not ledger.submit(gateway,prop,now=AT)["created"],"durable idempotence")
                require(tasks.run_once(ledger,gateway,clock=lambda:AT)["status"]=="idle","review gate")
                def approve(item):
                    return ledger.review(item["task_id"],{"schema_version":tm.REVIEW,"expected_revision":1,
                        "decision":"approve","max_attempts":1,"not_before":AT,"deadline":END},
                        operator_key=TASK_KEY,actor_ref="operator-test",now=AT)
                approve(task)
                result=tasks.run_once(ledger,gateway,clock=lambda:AT)["task"]
                require(result["state"]=="succeeded","manager task completed")
                blocked=ledger.submit(gateway,gateway.event_proposal("version-current","read-preview","version-check"),now=AT)
                approve(blocked)
                broker.revoke(grant,operator_key=KEY,now=AT)
                failed=tasks.run_once(ledger,gateway,clock=lambda:AT)["task"]
                require(failed["state"]=="escalated" and failed["reason"]=="capability-or-request-denied","revocation")
                require(ledger.summary(as_of=AT)["budget"]["attempts_spent"]==2,"attempt budget")
            record("manager-task-and-governance",{"succeeded":1,"escalated_after_revocation":1,
                    "attempts_spent":2,"actual_model_provider":None})

            # Independent second site builds alongside a cache-hit for current product.
            composition=ROOT/"examples/composition/research"
            other=load_json(composition/"manifest.json")
            batch=parallel.build_batch(store_dir,[
                {"site_id":sid,"manifest":m2,"source_base":stage2,"engine":"static","expected_generation":2},
                {"site_id":other["site_id"],"manifest":other,"source_base":composition,"engine":"composition","expected_generation":0}
            ],workers=2,budget_bytes=2*parallel.RESERVATION_BYTES)
            require(batch["counts"]=={"ok":2,"failed":0,"cache_hits":1,"rendered":1},"parallel mixed batch")
            record("parallel-mixed-engines",{"counts":batch["counts"],"elapsed_ms":batch["elapsed_ms"]})

        # Actual K13 read model over the integrated private ledgers, including K19 task panel.
        config={"schema_version":views.CONFIG,"scope":"operator-all-registered","registry_db":str(asset_db),
                "preview_store":str(store_dir),"release_db":str(release_db),"health_db":str(health_db),
                "health_scope":str(scope_file),"resources_db":str(resource_db),"governance_db":str(governance_db),
                "tasks_db":str(task_db)}
        before=hashlib.sha256(task_db.read_bytes()).hexdigest()
        overview=views.Dashboard(config).overview(site_id=sid,now=AT)
        require(overview["statistics"]["counts"]["websites"]==4,"registered count")
        require(overview["tasks"]["total"]==2 and overview["tasks"]["data"]["counts"]["succeeded"]==1
                and overview["tasks"]["data"]["counts"]["escalated"]==1,"task panel")
        require(overview["preview"]["data"]["current"]["generation"]==2,"preview panel")
        require(overview["release"]["data"]["verified_production_release"] is None,"release panel")
        require(overview["health"]["data"]["verified_service_health"] is None,"health panel")
        require(overview["resources"]["data"]["verified_total_cost"] is None,"cost panel")
        page=server.render(overview)
        require("近期任務" in page and "Production HOLD" in page,"rendered console")
        require(hashlib.sha256(task_db.read_bytes()).hexdigest()==before,"readonly task database")
        require("subject_binding_sha256" not in json.dumps(overview["tasks"]),"task projection")
        record("integrated-operator-console",{"registered_sites":4,"tasks":2,"read_only":True,"rendered_html":True})
    return {"schema_version":VERSION,"scope":"synthetic-and-local-source-only",
            "checks":checks,"counts":{"passed":len(checks),"failed":0},
            "actual_external_site_observations":0,"actual_deployments":0,
            "actual_model_connections":0,"production_authorized":False,
            "production_status":"hold","operational_acceptance":"not-run"}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    print(json.dumps(run(),ensure_ascii=True,sort_keys=True,indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
