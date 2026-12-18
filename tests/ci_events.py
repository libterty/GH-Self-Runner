"""CI scheduler 的 stdout 事件合約：探測程式與 listener 印的 JSON 事件。

Grafana 告警與 dashboard 依這些事件名稱與欄位查 Loki。
來源是平行開發時共用的合約。程式實作之後，這裡要跟程式的輸出一起核對。
`job_stuck` 還沒有程式印，欄位是暫定。
"""

from __future__ import annotations

import re

# 所有事件都有的欄位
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
    # listener 印的（container listener）
    # 名額上限有變時：usage_ok 是這次讀不讀得到節點使用率（false 時上限降到最小值）
    "capacity_limit": {"from", "to", "usage_ok"},
    "slot_repo_capped": {"repo", "held", "cap"},
    "repo_slots": {"repo", "held", "cap", "limit"},
    "pod_unschedulable": {"scale_set", "pod", "pending_seconds"},
    "pod_unschedulable_released": {"scale_set", "pod"},
    # 暫定：還沒有程式印這個事件
    "job_stuck": {"repo", "run_id", "run_attempt", "job_id", "runner"},
}
PROBE_RESULTS = {"success", "covered", "timeout", "dispatch_failed", "poll_failed", "id_mismatch"}
# Alloy 加在 log 上的 Loki label（不是事件裡的欄位）
STREAM_LABELS = {"namespace", "container", "pod"}

_EVENT = re.compile(r'\|\s*event\s*=\s*"([a-z_]+)"')
_FIELD_FILTER = re.compile(r'\|\s*([a-z_]+)\s*(?:=~|!=|!~|=)\s*"')
_UNWRAP = re.compile(r"\|\s*unwrap\s+([a-z_]+)")
_BY = re.compile(r"\bby\s*\(([^)]*)\)")


def events_in(expr: str) -> set[str]:
    return set(_EVENT.findall(expr))


def fields_in(expr: str) -> set[str]:
    """LogQL 引用的事件欄位：`| field="..."` 的篩選、`unwrap` 與 `by (...)` 的 label。"""
    found = set(_FIELD_FILTER.findall(expr)) | set(_UNWRAP.findall(expr))
    for group in _BY.findall(expr):
        found |= {label.strip() for label in group.split(",") if label.strip()}
    return found - STREAM_LABELS


def contract_violations(expr: str) -> list[str]:
    """表達式裡不在合約內的事件名稱或欄位。事件不明時回報事件本身。"""
    events = events_in(expr)
    problems = [f"未知事件 {e}" for e in sorted(events - EVENT_FIELDS.keys())]
    allowed: set[str] = set(COMMON_FIELDS)
    for event in events & EVENT_FIELDS.keys():
        allowed |= EVENT_FIELDS[event]
    # 同一條表達式裡不同事件的欄位各自核對太細；用聯集，但每個事件至少要有一個
    problems += [f"未知欄位 {f}" for f in sorted(fields_in(expr) - allowed)]
    return problems
