"""K15 model-neutral, closed tool and proposal contracts."""
from __future__ import annotations

from core.registry.model import identity
from core.manifest.contract import load_json_bytes

REQUEST = "evesite-forge/manager-tool-request/v1"
RESPONSE = "evesite-forge/manager-tool-response/v1"
PROPOSAL = "evesite-forge/manager-proposal/v1"
MAX_REQUEST_BYTES = 8192
MAX_SESSION_CALLS = 512
MAX_HANDLES = 100

# Names are protocol identifiers, not import paths or arbitrary callable names.
EXECUTION = {
    "registry.site.read": "L0",
    "preview.version.read": "L0",
    "preview.inspect": "L2",
    "wigl.synthetic.read": "L0",
}
INTENTS = ("read-site", "read-preview", "inspect-preview", "read-wigl", "observe-health",
           "review-resources", "review-release", "review-rollback")
REASONS = ("routine-review", "stale-evidence", "reported-anomaly",
           "requested-update", "version-check", "operator-followup")


class ContractError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise ContractError(reason)


def fields(value, expected, where):
    check(isinstance(value, dict) and set(value) == set(expected),
          f"{where}: missing or unknown fields")


def enum(value, choices, where):
    check(isinstance(value, str) and value in choices, f"{where}: invalid choice")
    return value


def validate_request(value):
    fields(value, ("schema_version", "request_id", "tool", "arguments"), "request")
    check(value["schema_version"] == REQUEST, "unsupported request version")
    identity(value["request_id"], "request_id")
    tool = enum(value["tool"], ("tools.list", "proposal.create", *EXECUTION), "tool")
    args = value["arguments"]
    if tool == "tools.list":
        fields(args, (), "arguments")
    elif tool == "proposal.create":
        fields(args, ("handle", "intent", "reason_code"), "arguments")
        identity(args["handle"], "handle")
        enum(args["intent"], INTENTS, "intent")
        enum(args["reason_code"], REASONS, "reason_code")
    else:
        fields(args, ("handle",), "arguments")
        identity(args["handle"], "handle")
    return {**value, "arguments": dict(args)}


def decode(raw):
    check(isinstance(raw, bytes) and 0 < len(raw) <= MAX_REQUEST_BYTES, "request byte cap")
    return validate_request(load_json_bytes(raw))


def catalog():
    entries = [
        {"name": "tools.list", "level": "L0", "effect": "list-host-configured-handles",
         "arguments": {}, "requires_live_grant": False},
        {"name": "proposal.create", "level": "L1", "effect": "proposal-only",
         "arguments": {"handle": "logical-id", "intent": list(INTENTS), "reason_code": list(REASONS)},
         "requires_live_grant": False},
    ]
    entries.extend({"name": name, "level": level,
                    "effect": "in-memory-inspection" if level == "L2" else "read-metadata",
                    "arguments": {"handle": "logical-id"}, "requires_live_grant": True}
                   for name, level in sorted(EXECUTION.items()))
    return {"request_schema": REQUEST, "response_schema": RESPONSE, "tools": entries,
            "external_execution_authorized": False, "model_provider": None}


def response(rid, status, *, result=None, reason=None):
    return {"schema_version": RESPONSE, "request_id": rid, "status": status,
            "result": result, "reason": reason,
            "external_execution_authorized": False, "deployed": False}
