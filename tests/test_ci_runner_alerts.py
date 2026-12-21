"""Grafana alert rules for the CI runner: file format, how they are provisioned into Grafana,
and the events the queries reference.

The spec is docs/spec/observability.md#ci-alerts-and-dashboard.
The rules are in roles/github_runner/templates/ci-runner-alerts.yaml.j2
(a Jinja template; the repo list comes from github_runner_repos). The github_runner role puts them
into a labeled
ConfigMap, and Grafana's alerts sidecar loads them into the provisioning directory (for the
ConfigMap template and the removal flow see
test_ci_grafana.py). Edits made in the UI cannot be saved back.
No contact point is set and the notification policy is not changed.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
import yaml
from ci_events import EVENT_FIELDS, contract_violations, events_in
from helpers import ROLES, group_vars, pool_vars, render_template

ROLE = ROLES / "github_runner"
TEMPLATE = "ci-runner-alerts.yaml.j2"
RULES_FILE = ROLE / "templates" / TEMPLATE
DELETED_UIDS = ["ci-runner-probe-failing", "ci-runner-probe-cycle-missing"]
SAMPLE_PREFIX = "ex-"
SAMPLE_REPOS = [
    {"name": "example-repo", "url": "https://github.com/example-org/example-repo"},
    {"name": "other-repo", "url": "https://github.com/example-org/other-repo"},
]


def _render(
    repos: list[dict[str, str]] | None = None, prefix: str = "", demand_interval: str | None = None
) -> str:
    variables = pool_vars()
    if repos is not None:
        variables["github_runner_repos"] = repos
    settings = {**variables["github_runner_listener_settings"], "scaleSetPrefix": prefix}
    if demand_interval is not None:
        settings["demandInterval"] = demand_interval
    variables["github_runner_listener_settings"] = settings
    return render_template("github_runner", TEMPLATE, **variables)


FOLDER = "CI"
LOKI_UID = "loki"
EXPECTED_UIDS = {
    "ci-runner-listener-not-polling",
    "ci-runner-pod-retries-exhausted",
    "ci-runner-job-start-overdue",
    "ci-runner-demand-read-failing",
    "ci-runner-reconcile-missing",
    "ci-runner-job-stuck",
    "ci-runner-queue-slo",
    "ci-runner-pod-unschedulable",
}
# Events printed by the listener: read only from the listener container, for the same reason as the
# reconcile (the runner's stdout is the job's output)
LISTENER_EVENTS = {
    "slot_repo_capped",
    "repo_slots",
    "pod_unschedulable",
    "poll_ok",
    "job_start_overdue",
    "pod_retries_exhausted",
    "demand_read_failed",
}
RECONCILE_EVENTS = {"reconcile_cycle", "job_queue_time", "job_cancelled_before_start"}
PAUSED_UID = "ci-runner-queue-slo"


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(_render())
    assert isinstance(loaded, dict)
    return loaded


def _rules() -> list[dict[str, Any]]:
    return [rule for group in _load()["groups"] for rule in group["rules"]]


def _by_uid(uid: str) -> dict[str, Any]:
    (found,) = [r for r in _rules() if r["uid"] == uid]
    return found


def _queries(rule: dict[str, Any]) -> list[dict[str, Any]]:
    return [d for d in rule["data"] if d["datasourceUid"] != "__expr__"]


def _exprs(rule: dict[str, Any]) -> list[str]:
    return [q["model"]["expr"] for q in _queries(rule)]


# ---------------------------------------------------------------------------
# File format
# ---------------------------------------------------------------------------


def test_the_file_is_a_grafana_file_provisioning_document_with_only_rule_groups() -> None:
    document = _load()
    assert document["apiVersion"] == 1
    # No contact point, notification policy, mute timing or template; deleteRules removes the
    # uids of the retired probe rules
    assert set(document) == {"apiVersion", "groups", "deleteRules"}
    assert document["groups"]
    for group in document["groups"]:
        assert group["orgId"] == 1
        assert group["folder"] == FOLDER
        assert group["name"]
        assert group["interval"]
        assert group["rules"]


def test_the_rules_are_the_eight_expected_ones_with_unique_uids() -> None:
    uids = [r["uid"] for r in _rules()]
    print(f"{len(uids)} rules: {uids}")
    assert len(uids) == len(set(uids)) == 8
    assert set(uids) == EXPECTED_UIDS


def test_delete_rules_hold_the_two_probe_uids_and_no_live_rule_uses_them() -> None:
    """Grafana does not delete provisioned rules when they leave the file."""
    deleted = _load()["deleteRules"]
    assert deleted == [{"orgId": 1, "uid": uid} for uid in DELETED_UIDS]
    assert not {d["uid"] for d in deleted} & {r["uid"] for r in _rules()}


def test_no_rule_routes_to_a_contact_point() -> None:
    text = _render()
    for word in ("notification_settings", "receiver", "contactPoints", "contact_point", "policies"):
        assert word not in text, word


def test_the_rule_file_is_the_only_one_for_provisioning() -> None:
    files = sorted(ROLE.glob("*/*alerts*"))
    assert [f.name for f in files] == [TEMPLATE]


@pytest.mark.parametrize("uid", sorted(EXPECTED_UIDS))
def test_every_rule_turns_no_data_and_errors_into_alerting(uid: str) -> None:
    """If No Data is set to Normal, then when the probe stops and logs stop reaching Loki,
    every alert shows normal and nothing reports an error.

    A paused rule is not evaluated, so these two values have no effect for now, but they are still
    written as Alerting so that unpausing does not turn them silent.
    """
    rule = _by_uid(uid)
    assert rule["noDataState"] == "Alerting"
    assert rule["execErrState"] == "Alerting"


@pytest.mark.parametrize("uid", sorted(EXPECTED_UIDS))
def test_every_rule_has_the_fields_grafana_requires(uid: str) -> None:
    rule = _by_uid(uid)
    for key in ("title", "condition", "data", "for", "labels", "annotations"):
        assert key in rule, key
    refs = {d["refId"] for d in rule["data"]}
    assert rule["condition"] in refs
    assert rule["annotations"]["summary"]


def test_only_the_queue_slo_and_job_stuck_rules_are_paused() -> None:
    """No code prints job_stuck yet, so it is paused, to keep the alert page from showing a rule
    that is always Normal and looks healthy."""
    paused = {r["uid"] for r in _rules() if r.get("isPaused") is True}
    assert paused == {PAUSED_UID, "ci-runner-job-stuck"}
    for rule in _rules():
        if rule["uid"] not in paused:
            assert rule.get("isPaused", False) is False
    assert "not implemented" in _by_uid("ci-runner-job-stuck")["title"]


@pytest.mark.parametrize("uid", sorted(EXPECTED_UIDS))
def test_every_query_asks_loki_and_every_expression_chain_ends_at_the_condition(uid: str) -> None:
    rule = _by_uid(uid)
    queries = _queries(rule)
    assert queries
    for query in queries:
        assert query["datasourceUid"] == LOKI_UID
        assert query["model"]["queryType"] == "instant"
        assert query["model"]["refId"] == query["refId"]
        assert query["relativeTimeRange"]["to"] == 0
        assert query["relativeTimeRange"]["from"] > 0
    expressions = [d for d in rule["data"] if d["datasourceUid"] == "__expr__"]
    condition = next(d for d in rule["data"] if d["refId"] == rule["condition"])
    assert condition in expressions
    assert condition["model"]["type"] == "threshold"


# ---------------------------------------------------------------------------
# The event names and fields the queries reference are all in the contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("uid", sorted(EXPECTED_UIDS))
def test_every_query_uses_only_contract_events_and_fields(uid: str) -> None:
    for expr in _exprs(_by_uid(uid)):
        assert events_in(expr), expr
        assert contract_violations(expr) == [], expr


def test_the_contract_checker_catches_a_misnamed_event_or_field() -> None:
    good = (
        'sum by (repo) (count_over_time({namespace="ci-runners"} '
        '| json | event="demand_read_failed" [5m]))'
    )
    assert contract_violations(good) == []
    misnamed = good.replace("demand_read_failed", "demand_read_fails")
    assert "unknown event demand_read_fails" in contract_violations(misnamed)
    assert "unknown event probe_sample" in contract_violations(
        good.replace("demand_read_failed", "probe_sample")
    )
    assert contract_violations(good.replace("by (repo)", "by (reop)")) == ["unknown field reop"]
    # queue_seconds is a field of job_queue_time, job_stuck does not have it
    assert contract_violations(
        '{namespace="ci-runners"} | json | event="job_stuck" | unwrap queue_seconds'
    ) == ["unknown field queue_seconds"]


def test_every_query_selects_the_ci_runners_namespace() -> None:
    for rule in _rules():
        for expr in _exprs(rule):
            assert '{namespace="ci-runners"' in expr, expr


def test_reconcile_queries_read_the_reconcile_container() -> None:
    """Reconcile events are read only from the reconcile container: the runner Pod's stdout is the
    job's output, and a job that prints one line of fake JSON could forge them."""
    for uid in ("ci-runner-reconcile-missing", "ci-runner-queue-slo"):
        for expr in _exprs(_by_uid(uid)):
            assert 'container="reconcile"' in expr, expr
    for rule in _rules():
        for expr in _exprs(rule):
            if events_in(expr) & RECONCILE_EVENTS:
                assert 'container="reconcile"' in expr, expr
            assert 'container="probe"' not in expr, expr


def test_listener_queries_read_the_listener_container() -> None:
    for rule in _rules():
        for expr in _exprs(rule):
            if events_in(expr) & LISTENER_EVENTS:
                assert 'container="listener"' in expr, expr


def test_the_unschedulable_rule_fires_on_any_event_in_15_minutes_and_is_zero_otherwise() -> None:
    rule = _by_uid("ci-runner-pod-unschedulable")
    (expr,) = _exprs(rule)
    assert 'event="pod_unschedulable"' in expr and "[15m]" in expr
    assert expr.rstrip().endswith("or vector(0)"), "with no events it must be 0, not No Data"
    assert _threshold(rule) == {"type": "gt", "params": [0]}


# ---------------------------------------------------------------------------
# Individual rules
# ---------------------------------------------------------------------------


def _threshold(rule: dict[str, Any]) -> dict[str, Any]:
    cond = next(d for d in rule["data"] if d["refId"] == rule["condition"])
    (entry,) = cond["model"]["conditions"]
    return {"type": entry["evaluator"]["type"], "params": entry["evaluator"]["params"]}


def _expr_of(uid: str, repos: list[dict[str, str]] | None = None, prefix: str = "") -> str:
    rendered = yaml.safe_load(_render(repos, prefix))
    (rule,) = [r for g in rendered["groups"] for r in g["rules"] if r["uid"] == uid]
    (expr,) = _exprs(rule)
    return expr


def _zero_series(expr: str, label: str) -> list[str]:
    """Values of `or label_replace(vector(0), "<label>", "<value>", "", "")`: one series of value 0
    for each scale set or repo that should report."""
    pattern = (
        r'label_replace\(\s*vector\(0\)\s*,\s*"'
        + label
        + r'"\s*,\s*"([^"]+)"\s*,\s*""\s*,\s*""\s*\)'
    )
    return re.findall(pattern, expr)


def _scale_sets(repos: list[dict[str, str]], prefix: str) -> set[str]:
    return {f"{prefix}{r['name']}-{kind}" for r in repos for kind in ("push", "pr")}


def _owner_name(repos: list[dict[str, str]]) -> set[str]:
    return {re.sub(r"^https://github[.]com/", "", repo["url"]) for repo in repos}


def _check_rule(
    uid: str,
    title: str,
    event: str,
    window: str,
    threshold: dict[str, Any],
    container: str,
) -> dict[str, Any]:
    rule = _by_uid(uid)
    assert rule["title"] == title
    (query,) = _queries(rule)
    expr = query["model"]["expr"]
    assert f'event="{event}"' in expr
    assert f'container="{container}"' in expr
    assert f"[{window}]" in expr
    minutes = int(window.removesuffix("m"))
    assert query["relativeTimeRange"]["from"] == minutes * 60
    assert _threshold(rule) == threshold
    assert rule["for"] == "0s"
    assert rule["noDataState"] == "Alerting"
    return rule


def test_rule_1_listener_is_not_polling_per_scale_set_over_20_minutes() -> None:
    rule = _check_rule(
        "ci-runner-listener-not-polling",
        "Listener is not polling",
        "poll_ok",
        "20m",
        {"type": "lt", "params": [1]},
        "listener",
    )
    assert "by (scale_set)" in _exprs(rule)[0]


def test_rule_2_pod_retries_exhausted_in_15_minutes() -> None:
    rule = _check_rule(
        "ci-runner-pod-retries-exhausted",
        "Runner Pods keep failing",
        "pod_retries_exhausted",
        "15m",
        {"type": "gt", "params": [0]},
        "listener",
    )
    expr = _exprs(rule)[0]
    assert "by (scale_set)" in expr
    assert expr.rstrip().endswith("or vector(0)") or "* 0" in expr


def test_rule_3_job_start_overdue_in_15_minutes_keeps_the_old_title() -> None:
    rule = _check_rule(
        "ci-runner-job-start-overdue",
        "Runner cannot pick up jobs",
        "job_start_overdue",
        "15m",
        {"type": "gt", "params": [0]},
        "listener",
    )
    expr = _exprs(rule)[0]
    assert "by (scale_set)" in expr
    assert expr.rstrip().endswith("or vector(0)") or "* 0" in expr


def test_rule_4_demand_read_failing_needs_60_failures_per_repo_in_20_minutes() -> None:
    rule = _check_rule(
        "ci-runner-demand-read-failing",
        "Listener cannot read the queue",
        "demand_read_failed",
        "20m",
        {"type": "gt", "params": [59]},
        "listener",
    )
    assert "by (repo)" in _exprs(rule)[0]


@pytest.mark.parametrize(
    ("demand_interval", "at_least"),
    [("15s", 60), ("30s", 30), ("1m", 15), ("2m", 7), ("5m", 3)],
)
def test_rule_4_threshold_is_three_quarters_of_the_reads_in_20_minutes(
    demand_interval: str, at_least: int
) -> None:
    """demand_read_failed is printed at most once per repo per demand tick, so a fixed count would
    never be reached with a longer demandInterval and the rule would stay Normal."""
    rendered = yaml.safe_load(_render(demand_interval=demand_interval))
    rules = [r for g in rendered["groups"] for r in g["rules"]]
    rule = next(r for r in rules if r["uid"] == "ci-runner-demand-read-failing")
    assert _threshold(rule) == {"type": "gt", "params": [at_least - 1]}


def test_rule_5_reconcile_is_missing_after_20_minutes_without_a_cycle() -> None:
    rule = _check_rule(
        "ci-runner-reconcile-missing",
        "Reconcile is not running",
        "reconcile_cycle",
        "20m",
        {"type": "lt", "params": [1]},
        "reconcile",
    )
    # An empty result is No Data, which is Alerting
    assert "vector(0)" not in _exprs(rule)[0]


def test_the_demand_rule_threshold_means_60_or_more() -> None:
    """Grafana's gt 59 is the PRD's count >= 60 on an integer count."""
    assert _threshold(_by_uid("ci-runner-demand-read-failing"))["params"] == [59]


@pytest.mark.parametrize("count", [1, 2])
def test_rule_1_has_one_zero_series_per_scale_set(count: int) -> None:
    """With `sum by (scale_set)` alone, a scale set that never polls has no series and nothing
    fires while the others are healthy. Each scale set (push and pr per repo) gets its own 0."""
    repos = SAMPLE_REPOS[:count]
    expr = _expr_of("ci-runner-listener-not-polling", repos, SAMPLE_PREFIX)
    found = _zero_series(expr, "scale_set")
    print(f"scale sets in rule 1: {len(found)}: {sorted(found)}; repos: {count}")
    assert len(found) == 2 * count
    assert set(found) == _scale_sets(repos, SAMPLE_PREFIX)


def test_rule_1_scale_set_names_follow_the_prefix() -> None:
    repos = SAMPLE_REPOS[:1]
    assert set(_zero_series(_expr_of("ci-runner-listener-not-polling", repos), "scale_set")) == {
        "example-repo-push",
        "example-repo-pr",
    }


def test_rule_4_has_one_zero_series_per_repo() -> None:
    expr = _expr_of("ci-runner-demand-read-failing", SAMPLE_REPOS)
    found = _zero_series(expr, "repo")
    print(f"repos in rule 4: {len(found)}: {sorted(found)}")
    assert len(found) == 2
    assert set(found) == _owner_name(SAMPLE_REPOS)


def test_zero_series_follow_the_repo_list_and_are_empty_for_no_repos() -> None:
    other = [{"name": "zzz", "url": "https://github.com/acme/zzz"}]
    assert _zero_series(_expr_of("ci-runner-demand-read-failing", other), "repo") == ["acme/zzz"]
    assert _zero_series(_expr_of("ci-runner-demand-read-failing", []), "repo") == []
    assert _zero_series(_expr_of("ci-runner-listener-not-polling", []), "scale_set") == []
    assert "example-repo" not in _render(other)


def test_the_other_rules_have_no_per_repo_zero_series() -> None:
    for uid in ("ci-runner-pod-retries-exhausted", "ci-runner-reconcile-missing"):
        assert "label_replace" not in _expr_of(uid, SAMPLE_REPOS)


def test_the_job_stuck_rule_fires_on_the_job_stuck_event() -> None:
    rule = _by_uid("ci-runner-job-stuck")
    (query,) = _queries(rule)
    expr = query["model"]["expr"]
    assert 'event="job_stuck"' in expr
    # The query must still return 0 when no job is stuck, otherwise the normal state would be No
    # Data -> Alerting
    assert "vector(0)" in expr
    assert _threshold(rule) == {"type": "gt", "params": [0]}
    assert "No code emits" in rule["annotations"]["description"]
    assert rule["isPaused"] is True


def test_the_queue_slo_rule_is_paused_and_uses_p95_of_queue_seconds() -> None:
    rule = _by_uid(PAUSED_UID)
    assert rule["isPaused"] is True
    (query,) = _queries(rule)
    expr = query["model"]["expr"]
    assert expr.startswith("quantile_over_time(0.95,")
    assert 'event="job_queue_time"' in expr
    assert "unwrap queue_seconds" in expr
    assert "by (repo, event_type, priority)" in expr
    description = rule["annotations"]["description"]
    assert "two weeks" in description
    assert "threshold" in description


# ---------------------------------------------------------------------------
# Provisioned into Grafana: on Grafana's side there is only the alerts sidecar, and no rule is in
# the chart's values
# ---------------------------------------------------------------------------


def _values() -> dict[str, Any]:
    variables = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
    }
    loaded = yaml.safe_load(render_template("observability_fs", "grafana.yaml.j2", **variables))
    assert isinstance(loaded, dict)
    return loaded


def test_the_grafana_values_carry_no_rules_only_the_alerts_sidecar() -> None:
    values = _values()
    assert "alerting" not in values
    sidecar = values["sidecar"]["alerts"]
    assert sidecar["enabled"] is True
    assert sidecar["label"] == group_vars("lgtm.yml")["lgtm_grafana_alert_label"]
    assert sidecar["labelValue"] == "true"
    assert sidecar["resource"] == "configmap"
    # The rule content is not in the values
    assert "ci-runner" not in json.dumps(values["sidecar"]["alerts"]).replace("gh-self-runner", "")


def test_no_contact_point_or_policy_is_provisioned_either() -> None:
    assert "policies" not in json.dumps(_values()) and "contactpoints" not in json.dumps(_values())


def test_the_contract_has_the_events_the_rules_depend_on() -> None:
    assert {
        "poll_ok",
        "job_start_overdue",
        "pod_retries_exhausted",
        "demand_read_failed",
        "reconcile_cycle",
        "job_queue_time",
        "job_stuck",
    } <= EVENT_FIELDS.keys()
    assert not [e for e in EVENT_FIELDS if e.startswith("probe_")]
