"""K12 trusted local executor adapters, with exact operation input binding.

The host must authenticate principal/executor, own stores and staging paths,
and prevent AI direct imports/filesystem access. No network or public writes.
"""
from __future__ import annotations

from core.discovery.engine import digest
from core.forge import generator as g, pipeline as p
from core.registry.model import identity, normalize
from core.governance import broker as b
from core.infrastructure_governance import manager as wigl


def registry_input(store, site_id, revision, *, target_id):
    identity(site_id,"site_id")
    b.integer(revision,1,2**63-1,"revision")
    rec = store.get_snapshot(revision)
    snapshot = normalize(rec["snapshot"])
    b.check(digest(snapshot)==rec["digest"],"registry integrity mismatch")
    record = next((row for row in snapshot["sites"] if row["manifest"]["site_id"]==site_id),None)
    b.check(record is not None,"unknown canonical site")
    req = b.request("registry.site.read",site_id,target_id,{"revision":revision,"registry_sha256":rec["digest"]})
    # Do not disclose other site IDs in shared resource records. Only approved
    # exact site's manifest and own endpoint/resource associations are returned.
    value = {"revision":revision,"registry_sha256":rec["digest"],"site":record,
             "endpoints":[row for row in snapshot["endpoints"] if row["site_id"]==site_id],
             "domains":[{"domain_name":row["domain_name"]} for row in snapshot["domains"] if site_id in row["site_ids"]],
             "deployments":[{k:v for k,v in row.items() if k!="site_ids"} for row in snapshot["deployments"] if site_id in row["site_ids"]]}
    return req,value


def preview_input(store, site_id, generation, *, target_id):
    value=store.get_generation(site_id,generation)
    receipt=value["receipt"]
    req=b.request("preview.version.read",site_id,target_id,{"generation":generation,"build_id":value["build_id"],
                                                         "receipt_sha256":g.fingerprint(receipt)})
    # No absolute/relative object directory or filesystem handle exposed.
    return req,{"site_id":site_id,"generation":generation,"build_id":value["build_id"],"receipt":receipt}


def inspection_input(manifest, source_base, engine, *, target_id):
    b.check(isinstance(engine,str) and engine in p.ENGINES,"unknown trusted engine")
    renderer=p.ENGINES[engine]
    inputs=renderer.load_inputs(manifest,source_base)
    projection=inputs[2]
    binding={"engine":engine,"renderer_sha256":p.code_identity(),
             "manifest_sha256":g.fingerprint(manifest),"projection_sha256":g.fingerprint(g.inventory(projection.raw))}
    req=b.request("preview.inspect",manifest["site_id"],target_id,binding)
    return req,renderer,inputs


class LocalExecutor:
    """An instance is configured by the host; target IDs map to trusted stores.

    No admin key, no ticket issuance, no generic dispatch or external capability.
    """
    def __init__(self, broker, *, executor_id, registry_target_id="registry-local", preview_target_id="preview-local",
                 staging_target_id="staging-local", wigl_target_id="wigl-local"):
        self.broker=broker
        self.executor_id=identity(executor_id,"executor_id")
        self.registry_target_id=identity(registry_target_id,"registry_target_id")
        self.preview_target_id=identity(preview_target_id,"preview_target_id")
        self.staging_target_id=identity(staging_target_id,"staging_target_id")
        self.wigl_target_id=identity(wigl_target_id,"wigl_target_id")

    def _consume(self,ticket,req,principal_id,now):
        verdict=self.broker.consume(ticket,req,principal_id=principal_id,executor_id=self.executor_id,now=now)
        b.check(verdict["allowed"],"local capability denied: "+verdict["reason"])
        return verdict

    def read_site(self,store,site_id,revision,*,ticket,principal_id,now=None):
        req,value=registry_input(store,site_id,revision,target_id=self.registry_target_id)
        self._consume(ticket,req,principal_id,now)
        return value

    def read_wigl(self,store,site_id,revision,*,ticket,principal_id,now=None):
        req,value=wigl.report_input(store,site_id,revision,target_id=self.wigl_target_id)
        self._consume(ticket,req,principal_id,now)
        return value

    def read_preview(self,store,site_id,generation,*,ticket,principal_id,now=None):
        req,value=preview_input(store,site_id,generation,target_id=self.preview_target_id)
        self._consume(ticket,req,principal_id,now)
        return value

    def inspect_preview(self,manifest,source_base,engine,*,ticket,principal_id,now=None):
        # Load only allowlisted, bounded bytes in trusted staging. No data
        # returned or rendered before successful consume. Render the same
        # validated in-memory inputs, not a second read of mutable files.
        req,renderer,inputs=inspection_input(manifest,source_base,engine,target_id=self.staging_target_id)
        self._consume(ticket,req,principal_id,now)
        _,receipt,_=renderer.render_inputs(manifest,inputs)
        b.check(receipt["manifest_sha256"]==g.fingerprint(manifest)
                and receipt["projection_sha256"]==g.fingerprint(g.inventory(inputs[2].raw)),
                "renderer receipt mismatch")
        return receipt
