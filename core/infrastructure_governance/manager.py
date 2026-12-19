"""WIGL-10 fixed synthetic suite, scoped K12 report input, no provider access.

Only repository-distributed synthetic fixtures and the identical K04 registry
are eligible. No model-supplied path, input bundle, clock, or callable.
"""
from __future__ import annotations

from pathlib import Path

from core.infrastructure_governance import (
    access, baseline, content, contract, cost, crawlers, learning, performance, routes, search,
)
from core.manifest.contract import load_json
from core.registry.model import normalize, identity

VERSION="evesite-forge/wigl-synthetic-manager-report/v1"
ROOT=Path(__file__).resolve().parents[2]
FIXTURES=ROOT/"examples"/"infrastructure-governance"


def _case(name):
    return load_json(FIXTURES/("synthetic-"+name+".json"))


def _suite(registry,site_id):
    """Replay fixed fixtures; stage digests attest to evaluation, not live success."""
    demo=normalize(load_json(ROOT/"examples/registry/synthetic-registry.json"))
    baseline.require(registry==demo and demo["provenance"]["kind"]=="synthetic",
                     "only exact reference synthetic registry supported")
    baseline.require(site_id in {r["manifest"]["site_id"] for r in demo["sites"]},
                     "canonical subject required")
    obs=contract.validate(_case("observation"))
    # WIGL-00 is a standalone generic observation example. WIGL-01 derives a
    # separate synthetic row anchored to a known demo registry site.
    row={**obs,"site_id":"research-a"}
    base=baseline.snapshot(demo,[row],window_start=row["window_start"],
                           window_end=row["window_end"],as_of=demo["as_of"],
                           metrics=[row["metric"]],max_age_seconds=31*86400)
    outputs=[obs,base]
    for name,fn in (("workers-cost",cost.evaluate),("edge-routes",routes.evaluate),
                    ("performance",performance.evaluate),("search",search.evaluate),
                    ("crawlers",crawlers.evaluate),("content",content.evaluate),
                    ("access",access.evaluate),("learning",learning.evaluate)):
        outputs.append(fn(registry=demo,**_case(name)))
    baseline.require(all(x.get("external_execution_authorized") is False for x in outputs[1:]),
                     "unexpected suite authority")
    body={"schema_version":VERSION,"site_id":site_id,"scope":"fixed-public-synthetic-fleet",
          "registry_sha256":baseline.digest(demo),
          "stages":[{"stage":f"WIGL-{i:02}","status":"evaluated",
                     "evidence_sha256":baseline.digest(x)} for i,x in enumerate(outputs)],
          "learning_state":outputs[-1]["state"],"operational_acceptance":"not-run",
          "production_enabled":False,"external_execution_authorized":False}
    return {**body,"report_sha256":baseline.digest(body)}


def report_input(store,site_id,revision,*,target_id):
    """Host-only exact registry+suite report capability, later rederived by K12."""
    from core.governance import broker as b
    identity(site_id,"site_id")
    b.integer(revision,1,2**63-1,"revision")
    r=store.get_snapshot(revision)
    reg=normalize(r["snapshot"])
    b.check(baseline.digest(reg)==r["digest"],"registry integrity mismatch")
    report=_suite(reg,site_id)
    req=b.request("wigl.synthetic.read",site_id,target_id,
                  {"registry_revision":revision,"registry_sha256":r["digest"],
                   "suite_version":VERSION,"report_sha256":report["report_sha256"]})
    return req,report
