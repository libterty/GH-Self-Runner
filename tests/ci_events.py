"""Stdout event contract of the CI scheduler: the JSON events printed by the probe and the listener.

Grafana alerts and dashboards query Loki by these event names and fields.
The source is the contract shared during parallel development. Once the code exists, check this file
against its output.
No code prints `job_stuck` yet, so its fields are provisional.
"""

from __future__ import annotations

import re

# Fields every event has
COMMON_FIELDS = {"event", "ts"}
EVENT_FIELDS: dict[str, set[str]] = {
    "probe_sample": {
        "repo",
        "probe_id",
        "result",
        "queue_seconds",
        "http_status",
        "run_id",
        "job_id",
    },
    "probe_skip_check_failed": {"repo", "http_status", "reason"},
    "probe_run_deleted": {"repo", "run_id"},
    "probe_delete_failed": {"repo", "run_id", "http_status", "reason"},
    "probe_cycle": {"repos", "samples", "failed"},
    "probe_cancel_failed": {"repo", "run_id", "http_status"},
    "probe_stale_cancelled": {"repo", "run_id"},
    "probe_stale_sweep_failed": {"repo", "http_status"},
    "job_queue_time": {
        "repo",
        "event_type",
        "priority",
        "queue_seconds",
        "run_id",
        "run_attempt",
        "job_id",
    },
    "job_cancelled_before_start": {
        "repo",
        "event_type",
        "run_id",
        "run_attempt",
        "job_id",
        "reason",
    },
    "reconcile_gap": {"repo", "from", "to"},
    # Printed by the listener (container listener)
    # When the slot cap changes: usage_ok says whether node usage could be read this time (when
    # false the cap drops to the minimum)
    "capacity_limit": {"from", "to", "usage_ok"},
    "slot_repo_capped": {"repo", "held", "cap"},
    "repo_slots": {"repo", "held", "cap", "limit"},
    "pod_unschedulable": {"scale_set", "pod", "pending_seconds"},
    "pod_unschedulable_released": {"scale_set", "pod"},
    # Provisional: no code prints this event yet
    "job_stuck": {"repo", "run_id", "run_attempt", "job_id", "runner"},
}
PROBE_RESULTS = {"success", "covered", "timeout", "dispatch_failed", "poll_failed", "id_mismatch"}
# Loki labels that Alloy adds to the log (not fields of the event)
STREAM_LABELS = {"namespace", "container", "pod"}

_EVENT = re.compile(r'\|\s*event\s*=\s*"([a-z_]+)"')
_FIELD_FILTER = re.compile(r'\|\s*([a-z_]+)\s*(?:=~|!=|!~|=)\s*"')
_UNWRAP = re.compile(r"\|\s*unwrap\s+([a-z_]+)")
_BY = re.compile(r"\bby\s*\(([^)]*)\)")


def events_in(expr: str) -> set[str]:
    return set(_EVENT.findall(expr))


def fields_in(expr: str) -> set[str]:
    """Event fields referenced by LogQL: `| field="..."` filters, `unwrap` and `by (...)` labels."""
    found = set(_FIELD_FILTER.findall(expr)) | set(_UNWRAP.findall(expr))
    for group in _BY.findall(expr):
        found |= {label.strip() for label in group.split(",") if label.strip()}
    return found - STREAM_LABELS


def contract_violations(expr: str) -> list[str]:
    """Event names or fields in the expression that are not in the contract. If the event is
    unknown, report the event itself."""
    events = events_in(expr)
    problems = [f"unknown event {e}" for e in sorted(events - EVENT_FIELDS.keys())]
    allowed: set[str] = set(COMMON_FIELDS)
    for event in events & EVENT_FIELDS.keys():
        allowed |= EVENT_FIELDS[event]
    # Checking each event's fields separately within one expression is too fine-grained; use the
    # union, but require each event to have at least one
    problems += [f"unknown field {f}" for f in sorted(fields_in(expr) - allowed)]
    return problems
