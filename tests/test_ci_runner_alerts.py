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
from ci_events import EVENT_FIELDS, PROBE_RESULTS, contract_violations, events_in, fields_in
from helpers import ROLES, group_vars, pool_vars, render_template

ROLE = ROLES / "github_runner"
TEMPLATE = "ci-runner-alerts.yaml.j2"
RULES_FILE = ROLE / "templates" / TEMPLATE
SAMPLE_REPOS = [
    {"name": "example-repo", "url": "https://github.com/example-org/example-repo"},
    {"name": "other-repo", "url": "https://github.com/example-org/other-repo"},
]


def _render(repos: list[dict[str, str]] | None = None) -> str:
    repos = pool_vars()["github_runner_repos"] if repos is None else repos
    return render_template("github_runner", TEMPLATE, github_runner_repos=repos)


FOLDER = "CI"
LOKI_UID = "loki"
EXPECTED_UIDS = {
    "ci-runner-probe-failing",
    "ci-runner-probe-cycle-missing",
    "ci-runner-job-stuck",
    "ci-runner-queue-slo",
    "ci-runner-pod-unschedulable",
}
# Events printed by the listener: read only from the listener container, for the same reason as the
# probe (the runner's stdout is the job's output)
LISTENER_EVENTS = {"slot_repo_capped", "repo_slots", "pod_unschedulable"}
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
    # No contact point, notification policy, mute timing or template
    assert set(document) == {"apiVersion", "groups"}
    assert document["groups"]
    for group in document["groups"]:
        assert group["orgId"] == 1
        assert group["folder"] == FOLDER
        assert group["name"]
        assert group["interval"]
        assert group["rules"]


def test_the_rules_are_the_four_expected_ones_with_unique_uids() -> None:
    uids = [r["uid"] for r in _rules()]
    print(f"{len(uids)} rules: {uids}")
    assert len(uids) == len(set(uids))
    assert set(uids) == EXPECTED_UIDS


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
        '| json | event="probe_sample" [5m]))'
    )
    assert contract_violations(good) == []
    misnamed = good.replace("probe_sample", "probe_samples")
    assert "unknown event probe_samples" in contract_violations(misnamed)
    assert contract_violations(good.replace("by (repo)", "by (reop)")) == ["unknown field reop"]
    # queue_seconds is a field of job_queue_time, job_stuck does not have it
    assert contract_violations(
        '{namespace="ci-runners"} | json | event="job_stuck" | unwrap queue_seconds'
    ) == ["unknown field queue_seconds"]


def test_every_query_selects_the_ci_runners_namespace() -> None:
    for rule in _rules():
        for expr in _exprs(rule):
            assert '{namespace="ci-runners"' in expr, expr


def test_the_probe_queries_read_the_probe_container() -> None:
    """Probe events are read only from the probe container: the runner Pod's stdout is the job's
    output,
    and a job that prints one line of fake JSON could trigger an alert or pollute the queue time."""
    for uid in ("ci-runner-probe-failing", "ci-runner-probe-cycle-missing", "ci-runner-queue-slo"):
        for expr in _exprs(_by_uid(uid)):
            assert 'container="probe"' in expr, expr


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


HEALTHY = 'result=~"success|covered"'


def test_the_probe_success_value_is_a_contract_result() -> None:
    """covered: this round was not probed because a real job had already run on the shared pool."""
    assert {"success", "covered"} <= PROBE_RESULTS
    for expr in _exprs(_by_uid("ci-runner-probe-failing")):
        assert HEALTHY in expr or "result" not in fields_in(expr)


# ---------------------------------------------------------------------------
# Individual rules
# ---------------------------------------------------------------------------


def _threshold(rule: dict[str, Any]) -> dict[str, Any]:
    cond = next(d for d in rule["data"] if d["refId"] == rule["condition"])
    (entry,) = cond["model"]["conditions"]
    return {"type": entry["evaluator"]["type"], "params": entry["evaluator"]["params"]}


def test_the_probe_failing_rule_counts_successes_per_repo_over_three_rounds() -> None:
    """The probe runs every 5 minutes, 3 rounds = 15 minutes (provisional). With no success or
    covered during that time, it fires."""
    rule = _by_uid("ci-runner-probe-failing")
    (query,) = _queries(rule)
    expr = query["model"]["expr"]
    assert 'event="probe_sample"' in expr
    assert HEALTHY in expr
    assert "[15m]" in expr
    assert "by (repo)" in expr
    assert query["relativeTimeRange"]["from"] >= 15 * 60
    assert _threshold(rule) == {"type": "lt", "params": [1]}
    assert rule["for"] == "0s"


# label_replace(vector(0), "repo", "<owner/name>", "", ""): one series of value 0 for every repo
# that should have a probe
_ZERO_SERIES = re.compile(
    r'label_replace\(\s*vector\(0\)\s*,\s*"repo"\s*,\s*"([^"]+)"\s*,\s*""\s*,\s*""\s*\)'
)


def _probe_failing_expr(repos: list[dict[str, str]] | None = None) -> str:
    rendered = yaml.safe_load(_render(repos))
    (rule,) = [
        r for g in rendered["groups"] for r in g["rules"] if r["uid"] == "ci-runner-probe-failing"
    ]
    (expr,) = _exprs(rule)
    return expr


def _owner_name(repos: list[dict[str, str]]) -> set[str]:
    """The repo field of a probe sample is owner/name.

    Taken from the url, with the same algorithm as ci-probe.yaml.j2 uses to build PROBE_REPOS.
    """
    return {re.sub(r"^https://github[.]com/", "", repo["url"]) for repo in repos}


def _evaluate_probe_failing(expr: str, successes: dict[str, int]) -> dict[str, bool]:
    """Compute, following LogQL's `or` semantics, whether each repo is Firing: the left side is the
    counts of repos that have a success,
    the right side adds the repos missing on the left, with value 0. A repo with count 0 in
    successes never has a series in Loki at all."""
    series = {repo: float(n) for repo, n in successes.items() if n > 0}
    for repo in _ZERO_SERIES.findall(expr):
        series.setdefault(repo, 0.0)
    return {repo: value < 1 for repo, value in series.items()}


@pytest.mark.parametrize("count", [1, 2])
def test_the_probe_failing_rule_has_a_zero_series_for_every_configured_repo(count: int) -> None:
    """Grafana's No Data fires only when every series is empty. With `sum by (repo)` alone, when one
    repo stops producing
    probe_sample (ci-probe.yml is gone, or PROBE_REPOS lost it) while the other repos are fine, that
    repo's series
    just disappears and nothing alerts. So each repo gets its own 0, and the list is rendered from
    github_runner_repos."""
    repos = SAMPLE_REPOS[:count]
    expr = _probe_failing_expr(repos)
    found = _ZERO_SERIES.findall(expr)
    print(f"repos in the rule: {len(found)}: {sorted(found)}; github_runner_repos: {count}")
    print(f"rendered expr: {expr}")
    assert len(found) == count
    assert set(found) == _owner_name(repos)


def test_the_rendered_alerts_do_not_depend_on_a_hardcoded_repo() -> None:
    """Change the list and the repos in the rule change with it; when the list is empty there is not
    a single zero series."""
    other = [{"name": "zzz", "url": "https://github.com/acme/zzz"}]
    assert _ZERO_SERIES.findall(_probe_failing_expr(other)) == ["acme/zzz"]
    assert _ZERO_SERIES.findall(_probe_failing_expr([])) == []
    assert "example-repo" not in _render(other)


def test_a_repo_without_any_probe_sample_fires_while_the_others_are_healthy() -> None:
    expr = _probe_failing_expr(SAMPLE_REPOS)
    repos = sorted(_owner_name(SAMPLE_REPOS))
    missing, *healthy = repos
    state = _evaluate_probe_failing(expr, {repo: 3 for repo in healthy})
    print(f"evaluated {len(state)} repos, Firing: {sorted(r for r, f in state.items() if f)}")
    assert set(state) == set(repos)
    assert state[missing] is True
    assert not any(state[repo] for repo in healthy)


def test_every_repo_fires_when_there_are_no_probe_samples_at_all() -> None:
    """When the probe is fully stopped the query is not empty (every repo has a 0), so the
    threshold, not No Data, brings it to Firing."""
    state = _evaluate_probe_failing(_probe_failing_expr(SAMPLE_REPOS), {})
    assert set(state) == _owner_name(SAMPLE_REPOS)
    assert all(state.values())


def test_the_zero_series_matcher_recognises_a_missing_repo() -> None:
    """A check of the model itself: a repo without the zero fill does not show up in the result,
    which is what makes the tests above meaningful."""
    expr = 'sum by (repo) (count_over_time({namespace="ci-runners"} | json [15m]))'
    assert _evaluate_probe_failing(expr, {"o/a": 0, "o/b": 2}) == {"o/b": False}
    with_zero = expr + ' or label_replace(vector(0), "repo", "o/a", "", "")'
    assert _evaluate_probe_failing(with_zero, {"o/a": 0, "o/b": 2}) == {"o/a": True, "o/b": False}


def test_the_probe_cycle_rule_fires_when_no_cycle_shows_up_in_20_minutes() -> None:
    rule = _by_uid("ci-runner-probe-cycle-missing")
    (query,) = _queries(rule)
    expr = query["model"]["expr"]
    assert 'event="probe_cycle"' in expr
    assert "[20m]" in expr
    assert query["relativeTimeRange"]["from"] >= 20 * 60
    # When there is no round at all the query returns empty, and No Data -> Alerting handles it;
    # when there is, >= 1 is Normal
    assert _threshold(rule) == {"type": "lt", "params": [1]}
    assert rule["noDataState"] == "Alerting"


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
    assert {"probe_sample", "probe_cycle", "job_queue_time", "job_stuck"} <= EVENT_FIELDS.keys()
