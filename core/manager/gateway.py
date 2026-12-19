"""K15 trusted-host mediator for model-independent tool messages.

Host registration is NOT a model tool. The model sees only JSON envelopes and
minimized metadata, never Python objects, paths, raw tickets or grant IDs.
No network listener, external AI SDK, scheduler or provider execution.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import json
from core.forge.generator import local_directory
import sqlite3
import threading

from core.discovery.engine import digest
from core.governance import broker as b, executor as e
from core.manager import contract as c
from core.infrastructure_governance import manager as wigl
from core.registry.model import identity

EXPECTED_ERRORS = (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error)


@dataclass(frozen=True)
class _Work:
    handle: str
    request: dict
    grant_id: str
    args: tuple


def _site_view(value):
    m = value["site"]["manifest"]
    return {"site_id": m["site_id"], "registry_revision": value["revision"],
            "registry_sha256": value["registry_sha256"],
            "site_type": m["site_type"], "technology": m["classification"]["technology"],
            "audience_declared": m["classification"]["audience"],
            "lifecycle_declared": m["lifecycle"], "source_kind": m["source"]["kind"],
            "endpoint_count": len(value["endpoints"]),
            "endpoint_audiences": dict(sorted(Counter(x["audience"] for x in value["endpoints"]).items())),
            "domain_count": len(value["domains"]), "deployment_count": len(value["deployments"]),
            "verified_live": None, "verified_deployed_version": None}


def _receipt_view(receipt):
    # Do not forward arbitrary source text, manifest paths, URLs, file inventory,
    # template contents, error strings or raw documents into model context.
    return {k: receipt[k] for k in ("site_id", "site_type", "generator", "manifest_sha256",
                                    "projection_sha256", "artifact_sha256", "source_pin_verified",
                                    "publication_approved", "deployed", "scope")} | {
        "artifact_file_count": len(receipt["artifact_files"]),
        "projection_file_count": len(receipt["projection_files"]),
        "verified_deployed_version": None}


class ManagerGateway:
    """One gateway per host-authenticated principal/session.

    Host owns a dedicated executor, immutable staging and store references.
    Only process()/invoke() are protocol entrypoints. This in-process object
    is not a sandbox; never hand it to model-generated Python.
    """
    def __init__(self, broker, executor, *, principal_id, session_id, clock=None):
        c.check(executor.broker is broker, "executor must use gateway broker")
        self._broker, self._executor = broker, executor
        self._principal = identity(principal_id, "principal_id")
        self._session = identity(session_id, "session_id")
        self._clock = clock  # trusted test seam; default broker reads live time
        self._work = {}
        self._seen = set()
        self._lock = threading.RLock()
        self._sealed = False

    def _add(self, handle, request, grant_id, args):
        # Explicit host-side disclosure decision. A configured handle is not
        # evidence that its grant is currently active, valid or usable.
        identity(handle, "handle")
        b.hex_id(grant_id, "grant_id")
        with self._lock:
            c.check(not self._sealed, "session configuration sealed")
            c.check(handle not in self._work and len(self._work) < c.MAX_HANDLES,
                    "duplicate handle or handle limit")
            self._work[handle] = _Work(handle, deepcopy(request), grant_id, args)
        return {"handle": handle, "capability_request": deepcopy(request)}

    def bind_site(self, handle, store, site_id, revision, *, grant_id):
        req, _ = e.registry_input(store, site_id, revision,
                                 target_id=self._executor.registry_target_id)
        return self._add(handle, req, grant_id, (store, site_id, revision))

    def bind_wigl(self, handle, store, site_id, revision, *, grant_id):
        req, _ = wigl.report_input(store, site_id, revision, target_id=self._executor.wigl_target_id)
        return self._add(handle, req, grant_id, (store, site_id, revision))

    def bind_preview(self, handle, store, site_id, generation, *, grant_id):
        req, _ = e.preview_input(store, site_id, generation,
                                target_id=self._executor.preview_target_id)
        return self._add(handle, req, grant_id, (store, site_id, generation))

    def bind_inspection(self, handle, manifest, source_base, engine, *, grant_id):
        manifest = deepcopy(manifest)
        source_base = local_directory(source_base)
        req, _, _ = e.inspection_input(manifest, source_base, engine,
                                       target_id=self._executor.staging_target_id)
        return self._add(handle, req, grant_id, (manifest, source_base, engine))

    def _list(self):
        return {**c.catalog(), "handles": [
            {"handle": w.handle, "site_id": w.request["site_id"],
             "tool": w.request["operation"], "grant_state": "not-evaluated"}
            for _, w in sorted(self._work.items())],
            "handle_meaning": "host-configured-subject-not-authority"}

    def _proposal(self, w, args):
        # Proposal is a bounded request for operator review, not a job.
        # No model-supplied paths, identity, target, commands or free text.
        body = {"schema_version": c.PROPOSAL, "session_id": self._session,
                "site_id": w.request["site_id"], "subject_handle": w.handle,
                "subject_operation": w.request["operation"],
                "subject_binding_sha256": w.request["binding_sha256"],
                "intent": args["intent"], "reason_code": args["reason_code"],
                "status": "proposed", "requires_operator_review": True,
                "enqueued": False, "execution_authorized": False}
        return {**body, "proposal_id": digest(body)}

    def task_subject(self, proposal):
        """Trusted host-only check of a K15 proposal against a sealed binding.

        Digest equality is not evidence of model identity. The host must supply
        the authenticated session and mediate all intake; no grant IDs returned.
        """
        with self._lock:
            c.check(isinstance(proposal, dict), "invalid proposal")
            handle = proposal.get("subject_handle")
            c.check(isinstance(handle, str) and handle in self._work, "subject unavailable")
            w = self._work[handle]
            args = {"handle": handle, "intent": proposal.get("intent"),
                    "reason_code": proposal.get("reason_code")}
            c.validate_request({"schema_version": c.REQUEST, "request_id": "host-task-check",
                                "tool": "proposal.create", "arguments": args})
            c.check(proposal == self._proposal(w, args), "proposal binding mismatch")
            self._sealed = True
            return {"principal_id": self._principal, "session_id": self._session,
                    "capability_request": deepcopy(w.request)}

    def event_proposal(self, handle, intent, reason_code):
        """Trusted host-only event translation; no execution or grant issuance."""
        args = {"handle": handle, "intent": intent, "reason_code": reason_code}
        c.validate_request({"schema_version": c.REQUEST, "request_id": "host-event",
                            "tool": "proposal.create", "arguments": args})
        with self._lock:
            c.check(handle in self._work, "subject unavailable")
            self._sealed = True
            return self._proposal(self._work[handle], args)

    def _execute(self, w):
        # Grant ID and exact request come from the host's sealed binding.
        # Live broker checks happen both on issue and on consume.
        issued = self._broker.issue(w.grant_id, w.request, principal_id=self._principal,
                                    ttl_seconds=60, now=self._clock() if self._clock else None)
        if not issued["allowed"]:
            return None, "denied"
        if issued["executor_id"] != self._executor.executor_id:
            return None, "denied"
        token = issued["ticket"]
        opts = {"ticket": token, "principal_id": self._principal,
                "now": self._clock() if self._clock else None}
        op = w.request["operation"]
        if op == "registry.site.read":
            value = self._executor.read_site(*w.args, **opts)
            result = _site_view(value)
        elif op == "wigl.synthetic.read":
            result = self._executor.read_wigl(*w.args, **opts)
        elif op == "preview.version.read":
            value = self._executor.read_preview(*w.args, **opts)
            result = {"generation": value["generation"], "build_id": value["build_id"],
                      **_receipt_view(value["receipt"])}
        elif op == "preview.inspect":
            result = _receipt_view(self._executor.inspect_preview(*w.args, **opts))
        else:
            raise c.ContractError("no executor for operation")
        return result, None

    def invoke(self, value):
        """Protocol boundary. All failures are sanitized; no implicit retries."""
        try:
            req = c.validate_request(value)
        except EXPECTED_ERRORS:
            return c.response(None, "rejected", reason="invalid-request")
        rid, tool, args = req["request_id"], req["tool"], req["arguments"]
        with self._lock:
            self._sealed = True
            if rid in self._seen:
                return c.response(rid, "rejected", reason="duplicate-request-id")
            if len(self._seen) >= c.MAX_SESSION_CALLS:
                return c.response(rid, "rejected", reason="session-call-limit")
            self._seen.add(rid)
            try:
                if tool == "tools.list":
                    return c.response(rid, "ok", result=self._list())
                w = self._work.get(args["handle"])
                if w is None:
                    return c.response(rid, "denied", reason="subject-unavailable")
                if tool == "proposal.create":
                    return c.response(rid, "ok", result=self._proposal(w, args))
                if tool != w.request["operation"]:
                    return c.response(rid, "denied", reason="subject-unavailable")
                result, failure = self._execute(w)
                if failure:
                    return c.response(rid, "denied", reason="capability-unavailable")
                return c.response(rid, "ok", result=result)
            except b.GovernanceError:
                return c.response(rid, "denied", reason="capability-unavailable")
            except EXPECTED_ERRORS:
                return c.response(rid, "failed", reason="operation-unavailable")

    def process(self, raw):
        """Bounded UTF-8 JSON request -> UTF-8 JSON response (no transport I/O)."""
        try:
            req = c.decode(raw)
        except EXPECTED_ERRORS:
            result = c.response(None, "rejected", reason="invalid-request")
        else:
            result = self.invoke(req)
        return (json.dumps(result, ensure_ascii=True, sort_keys=True,
                           separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
