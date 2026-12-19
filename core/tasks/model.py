"""K16 bounded durable task lifecycle and event contracts."""
from __future__ import annotations

from core.discovery.engine import digest
from core.governance import broker as b
from core.manager import contract as c
from core.registry.model import identity

TASK = "evesite-forge/manager-task/v1"
EVENT = "evesite-forge/manager-event/v1"
POLICY = "evesite-forge/task-policy/v1"
REVIEW = "evesite-forge/task-review/v1"
STATES = ("proposed", "queued", "running", "retry-wait", "succeeded",
          "escalated", "rejected", "cancelled")
TERMINAL = {"succeeded", "escalated", "rejected", "cancelled"}
INTENT_TOOL = {"read-site": "registry.site.read", "read-preview": "preview.version.read",
               "inspect-preview": "preview.inspect", "read-wigl": "wigl.synthetic.read"}
EVENT_INTENT = {"routine-review": None, "version-check": None,
                "stale-evidence": "observe-health", "reported-anomaly": "observe-health",
                "release-review": "review-release", "rollback-review": "review-rollback"}
EVENT_REASON = {"release-review": "operator-followup", "rollback-review": "operator-followup"}
MAX_ATTEMPTS = 3
MAX_TASK_SECONDS = 86400
MAX_TASKS = 10000


class TaskError(ValueError):
    pass


def check(ok, reason):
    if not ok:
        raise TaskError(reason)


def policy(value):
    fields = {"schema_version", "daily_attempt_limit", "lease_seconds", "retry_delay_seconds"}
    check(isinstance(value,dict) and set(value) in (fields,fields|{"max_parallel_sites"}),"task policy: missing or unknown fields")
    check(value["schema_version"] == POLICY, "unsupported task policy")
    b.integer(value["daily_attempt_limit"], 1, 1000, "daily attempt limit")
    b.integer(value["lease_seconds"], 10, 120, "lease seconds")
    b.integer(value["retry_delay_seconds"], 30, 900, "retry delay seconds")
    if "max_parallel_sites" in value:
        b.integer(value["max_parallel_sites"], 1, 8, "parallel site limit")
    return dict(value)


def review(value, now):
    b.shape(value, "schema_version expected_revision decision max_attempts not_before deadline", "task review")
    check(value["schema_version"] == REVIEW, "unsupported task review")
    b.integer(value["expected_revision"], 1, 2**63-1, "revision")
    check(value["decision"] in ("approve", "reject"), "invalid decision")
    if value["decision"] == "reject":
        check(all(value[k] is None for k in ("max_attempts", "not_before", "deadline")),
              "reject must not include execution budget")
    else:
        b.integer(value["max_attempts"], 1, MAX_ATTEMPTS, "attempt limit")
        start, end, current = map(b.instant, (value["not_before"], value["deadline"], now))
        check(current <= start < end and (end-current).total_seconds() <= MAX_TASK_SECONDS,
              "task window outside bounds")
    return dict(value)


def event(value):
    b.shape(value, "schema_version event_id source_id kind occurred_at handle", "event")
    check(value["schema_version"] == EVENT, "unsupported event")
    for field in ("event_id", "source_id", "handle"):
        identity(value[field], field)
    check(isinstance(value["kind"], str) and value["kind"] in EVENT_INTENT, "unknown event kind")
    b.instant(value["occurred_at"])
    return dict(value)


def proposal_from_event(gateway, value):
    value = event(value)
    kind = value["kind"]
    reason = EVENT_REASON.get(kind, kind)
    intent = EVENT_INTENT[kind]
    if intent is None:
        # Query only the explicitly configured handle, not arbitrary resources.
        provisional = gateway.event_proposal(value["handle"], "read-site", reason)
        reverse = {tool: name for name, tool in INTENT_TOOL.items()}
        intent = reverse[provisional["subject_operation"]]
    return gateway.event_proposal(value["handle"], intent, reason)


def task_identity(proposal, subject, event_key):
    return digest({"schema_version": TASK, "proposal_id": proposal["proposal_id"],
                   "principal_id": subject["principal_id"], "session_id": subject["session_id"],
                   "capability_request": subject["capability_request"], "event_key": event_key})


def executable(proposal):
    return INTENT_TOOL.get(proposal["intent"]) == proposal["subject_operation"]
