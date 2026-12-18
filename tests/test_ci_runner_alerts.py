"""CI runner 的 Grafana 告警規則：檔案格式、provision 進 Grafana 的方式、查詢引用的事件。

規格見 docs/spec/observability.md〈CI 的告警與 dashboard〉。
規則從 repo 的 roles/observability_fs/files/alerts/*.yaml 讀進來，
放在 Grafana chart 的 `alerting` values，UI 上改了存不回去。
不設 contact point、不改 notification policy。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from ci_events import EVENT_FIELDS, PROBE_RESULTS, contract_violations, events_in, fields_in
from helpers import ROLES, group_vars, render_template, tasks_in

ROLE = ROLES / "observability_fs"
ALERTS = ROLE / "files" / "alerts"
RULES_FILE = ALERTS / "ci-runner.yaml"
FOLDER = "CI"
LOKI_UID = "loki"
EXPECTED_UIDS = {
    "ci-runner-probe-failing",
    "ci-runner-probe-cycle-missing",
    "ci-runner-job-stuck",
    "ci-runner-queue-slo",
    "ci-runner-pod-unschedulable",
}
# listener 印的事件：只從 listener container 讀，理由同探測（runner 的 stdout 是 job 的輸出）
LISTENER_EVENTS = {"slot_repo_capped", "repo_slots", "pod_unschedulable"}
PAUSED_UID = "ci-runner-queue-slo"


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(RULES_FILE.read_text(encoding="utf-8"))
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
# 檔案格式
# ---------------------------------------------------------------------------


def test_the_file_is_a_grafana_file_provisioning_document_with_only_rule_groups() -> None:
    document = _load()
    assert document["apiVersion"] == 1
    # 沒有 contact point、notification policy、mute timing、template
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
    print(f"規則 {len(uids)} 條：{uids}")
    assert len(uids) == len(set(uids))
    assert set(uids) == EXPECTED_UIDS


def test_no_rule_routes_to_a_contact_point() -> None:
    text = RULES_FILE.read_text(encoding="utf-8")
    for word in ("notification_settings", "receiver", "contactPoints", "contact_point", "policies"):
        assert word not in text, word


def test_the_file_has_no_double_braces_that_the_chart_would_template() -> None:
    """chart 對 alerting 的值跑 tpl，`{{` 會被當成 Helm 的模板。"""
    assert "{{" not in RULES_FILE.read_text(encoding="utf-8")


def test_the_rule_file_is_a_nonempty_set_for_provisioning() -> None:
    files = sorted(ALERTS.glob("*.yaml"))
    assert [f.name for f in files] == ["ci-runner.yaml"]


@pytest.mark.parametrize("uid", sorted(EXPECTED_UIDS))
def test_every_rule_turns_no_data_and_errors_into_alerting(uid: str) -> None:
    """No Data 設成 Normal 的話，探測停了、log 沒進 Loki，告警都顯示正常，沒有任何東西報錯。

    暫停的那條不會評估，這兩個值暫時沒有作用，但仍寫成 Alerting，取消暫停時不會變成靜默。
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
    """job_stuck 還沒有程式印，先暫停，免得告警頁出現一條永遠 Normal、看起來健康的規則。"""
    paused = {r["uid"] for r in _rules() if r.get("isPaused") is True}
    assert paused == {PAUSED_UID, "ci-runner-job-stuck"}
    for rule in _rules():
        if rule["uid"] not in paused:
            assert rule.get("isPaused", False) is False
    assert "未實作" in _by_uid("ci-runner-job-stuck")["title"]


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
# 查詢引用的事件名稱與欄位，都在合約裡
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
    assert "未知事件 probe_samples" in contract_violations(misnamed)
    assert contract_violations(good.replace("by (repo)", "by (reop)")) == ["未知欄位 reop"]
    # queue_seconds 是 job_queue_time 的欄位，job_stuck 沒有
    assert contract_violations(
        '{namespace="ci-runners"} | json | event="job_stuck" | unwrap queue_seconds'
    ) == ["未知欄位 queue_seconds"]


def test_every_query_selects_the_ci_runners_namespace() -> None:
    for rule in _rules():
        for expr in _exprs(rule):
            assert '{namespace="ci-runners"' in expr, expr


def test_the_probe_queries_read_the_probe_container() -> None:
    """探測程式印的事件只從 probe container 讀：runner Pod 的 stdout 是 job 的輸出，
    job 印一行假 JSON 就能觸發告警或汙染排隊時間。"""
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
    assert expr.rstrip().endswith("or vector(0)"), "沒有事件時要是 0，不是 No Data"
    assert _threshold(rule) == {"type": "gt", "params": [0]}


HEALTHY = 'result=~"success|covered"'


def test_the_probe_success_value_is_a_contract_result() -> None:
    """covered：這一輪沒探測，因為真實 job 已經在共用池上跑過。"""
    assert {"success", "covered"} <= PROBE_RESULTS
    for expr in _exprs(_by_uid("ci-runner-probe-failing")):
        assert HEALTHY in expr or "result" not in fields_in(expr)


# ---------------------------------------------------------------------------
# 各條規則
# ---------------------------------------------------------------------------


def _threshold(rule: dict[str, Any]) -> dict[str, Any]:
    cond = next(d for d in rule["data"] if d["refId"] == rule["condition"])
    (entry,) = cond["model"]["conditions"]
    return {"type": entry["evaluator"]["type"], "params": entry["evaluator"]["params"]}


def test_the_probe_failing_rule_counts_successes_per_repo_over_three_rounds() -> None:
    """探測每 5 分鐘一輪，3 輪 = 15 分鐘（暫定）。這段時間沒有任何 success 或 covered 就 Firing。"""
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


# label_replace(vector(0), "repo", "<owner/name>", "", "")：每個該有探測的 repo 一條值為 0 的 series
_ZERO_SERIES = re.compile(
    r'label_replace\(\s*vector\(0\)\s*,\s*"repo"\s*,\s*"([^"]+)"\s*,\s*""\s*,\s*""\s*\)'
)


def _probe_failing_expr() -> str:
    (expr,) = _exprs(_by_uid("ci-runner-probe-failing"))
    return expr


def _expected_probe_repos() -> set[str]:
    """探測樣本的 repo 欄位是 owner/name。

    跟 ci-probe.yaml.j2 組 PROBE_REPOS 的算法一樣，從 url 取。
    """
    repos = group_vars("github_runner.yml")["github_runner_repos"]
    return {re.sub(r"^https://github[.]com/", "", repo["url"]) for repo in repos}


def _evaluate_probe_failing(expr: str, successes: dict[str, int]) -> dict[str, bool]:
    """照 LogQL 的 `or` 語意算每個 repo 是否 Firing：左邊是有 success 的 repo 的計數，
    右邊補上左邊沒有的 repo，值為 0。successes 裡次數為 0 的 repo 在 Loki 裡根本不會有 series。"""
    series = {repo: float(n) for repo, n in successes.items() if n > 0}
    for repo in _ZERO_SERIES.findall(expr):
        series.setdefault(repo, 0.0)
    return {repo: value < 1 for repo, value in series.items()}


def test_the_probe_failing_rule_has_a_zero_series_for_every_configured_repo() -> None:
    """Grafana 的 No Data 要所有 series 都空才觸發。只靠 `sum by (repo)` 的話，一個 repo 不再產生
    probe_sample（ci-probe.yml 不見、PROBE_REPOS 少了它）而其他 repo 正常時，那個 repo 的 series
    直接消失，什麼都不會響。所以每個 repo 各補一條 0，清單要跟 github_runner_repos 一致。"""
    found = _ZERO_SERIES.findall(_probe_failing_expr())
    expected = _expected_probe_repos()
    print(f"規則裡的 repo {len(found)} 個：{sorted(found)}；github_runner_repos {len(expected)} 個")
    assert expected
    assert len(found) == len(set(found))
    assert set(found) == expected


def test_a_repo_without_any_probe_sample_fires_while_the_others_are_healthy() -> None:
    expr = _probe_failing_expr()
    repos = sorted(_expected_probe_repos())
    missing, *healthy = repos
    state = _evaluate_probe_failing(expr, {repo: 3 for repo in healthy})
    print(f"評估 {len(state)} 個 repo，Firing：{sorted(r for r, f in state.items() if f)}")
    assert set(state) == set(repos)
    assert state[missing] is True
    assert not any(state[repo] for repo in healthy)


def test_every_repo_fires_when_there_are_no_probe_samples_at_all() -> None:
    """探測全停時查詢不是空的（每個 repo 都有 0），由門檻而不是 No Data 進入 Firing。"""
    state = _evaluate_probe_failing(_probe_failing_expr(), {})
    assert set(state) == _expected_probe_repos()
    assert all(state.values())


def test_the_zero_series_matcher_recognises_a_missing_repo() -> None:
    """模型本身的檢查：沒有補 0 的 repo 不會出現在結果裡，上面的測試才有意義。"""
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
    # 一輪都沒有時查詢回空，由 No Data → Alerting 達成；有的話 >= 1 就是 Normal
    assert _threshold(rule) == {"type": "lt", "params": [1]}
    assert rule["noDataState"] == "Alerting"


def test_the_job_stuck_rule_fires_on_the_job_stuck_event() -> None:
    rule = _by_uid("ci-runner-job-stuck")
    (query,) = _queries(rule)
    expr = query["model"]["expr"]
    assert 'event="job_stuck"' in expr
    # 沒有卡住的 job 時查詢仍要回 0，不然正常狀態會是 No Data → Alerting
    assert "vector(0)" in expr
    assert _threshold(rule) == {"type": "gt", "params": [0]}
    assert "尚未" in rule["annotations"]["description"]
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
    assert "兩週" in description
    assert "門檻" in description


# ---------------------------------------------------------------------------
# provision 進 Grafana
# ---------------------------------------------------------------------------


def _variables(**overrides: Any) -> dict[str, Any]:
    variables = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
        "observability_fs_dashboards": ["ci-runner"],
        "observability_fs_alerting": {"ci-runner.yaml": _load()},
        "role_path": str(ROLE),
    }
    variables.update(overrides)
    return variables


def _values(**overrides: Any) -> dict[str, Any]:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables(**overrides))
    loaded = yaml.safe_load(rendered)
    assert isinstance(loaded, dict)
    return loaded


def test_the_grafana_values_carry_the_rules_under_alerting() -> None:
    alerting = _values()["alerting"]
    assert list(alerting) == ["ci-runner.yaml"]
    assert alerting["ci-runner.yaml"] == _load()
    # json 與 yaml 讀回來一樣，查詢裡的引號與反斜線沒有被弄壞
    assert json.loads(json.dumps(alerting)) == alerting


def test_the_values_hold_no_contact_point_or_policy() -> None:
    alerting = _values()["alerting"]
    assert not {"policies.yaml", "contactpoints.yaml"} & set(alerting)


def test_the_alerting_values_follow_the_list_of_files() -> None:
    assert _values(observability_fs_alerting={"other.yaml": {"apiVersion": 1, "groups": []}})[
        "alerting"
    ] == {"other.yaml": {"apiVersion": 1, "groups": []}}


# ---------------------------------------------------------------------------
# tasks：清單從 fileglob 來，在安裝 release 之前列出
# ---------------------------------------------------------------------------


def test_the_alert_files_are_listed_before_the_releases_are_installed() -> None:
    main = tasks_in(ROLE / "tasks" / "main.yml")
    names = [t["name"] for t in main]
    listing = next(t for t in main if t.get("ansible.builtin.include_tasks") == "alerts.yml")
    assert names.index(listing["name"]) < names.index("Install each release")


def test_the_alerts_tasks_read_every_yaml_under_files_alerts() -> None:
    tasks = tasks_in(ROLE / "tasks" / "alerts.yml")
    text = yaml.safe_dump(tasks)
    assert "files/alerts/*.yaml" in text
    assert "observability_fs_alerting" in text
    assert "from_yaml" in text
    assert Path(ALERTS).is_dir()


def test_the_contract_has_the_events_the_rules_depend_on() -> None:
    assert {"probe_sample", "probe_cycle", "job_queue_time", "job_stuck"} <= EVENT_FIELDS.keys()
