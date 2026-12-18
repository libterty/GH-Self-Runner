"""Grafana 的 dashboard：repo 裡的 JSON、Ansible 建的 ConfigMap、grafana chart 的 values。

規格見 docs/spec/observability.md〈Grafana 的 dashboard〉。
模板與條件式用 jinja2 實際求值，不跑 Ansible、不連叢集。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    ROLES,
    argv_text,
    group_vars,
    jinja_env,
    kubectl_verb,
    module_of,
    render_docs,
    render_string,
    render_template,
    tasks_in,
    when_holds,
)

ROLE = ROLES / "observability_fs"
DASHBOARDS = ROLE / "files" / "dashboards"
TASKS = ROLE / "tasks"
# dashboard 的 uid：只有共用池的那一份
UIDS = {"ci-runner"}
# Grafana 只有 Loki 一個 datasource（沒有 Mimir、Tempo）
DATASOURCE_UIDS = {"loki"}
DASHBOARD_LABEL = "gh-self-runner/grafana-dashboard"
# 不查資料的面板：沒有 target，也就沒有 datasource
NO_QUERY_PANELS = {"text", "row", "alertlist"}
# client-side apply 把整個物件存進 last-applied 的 annotation，annotation 總和上限 256 KiB
MAX_DASHBOARD_BYTES = 200_000


def _files() -> list[Path]:
    return sorted(DASHBOARDS.glob("*.json"))


def _uids() -> list[str]:
    return [p.stem for p in _files()]


def _load(path: Path) -> dict[str, Any]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), path.name
    return loaded


def _variables(**overrides: Any) -> dict[str, Any]:
    variables = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
        "observability_fs_dashboards": _uids(),
        "observability_fs_alerting": {},
        "role_path": str(ROLE),
    }
    variables.update(overrides)
    return variables


def _panels(dashboard: dict[str, Any]) -> list[dict[str, Any]]:
    """所有面板，含 row 裡收起來的。"""
    found = []
    for panel in dashboard.get("panels", []):
        found.append(panel)
        found.extend(panel.get("panels", []))
    return found


def _named(tasks: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    matches = [t for t in tasks if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} 找到 {len(matches)} 個：{[t['name'] for t in matches]}"
    return matches[0]


# ---------------------------------------------------------------------------
# 每份 JSON 的寫法
# ---------------------------------------------------------------------------


def test_every_dashboard_parses_and_its_uid_is_its_file_name() -> None:
    files = _files()
    print(f"dashboard 檔案：{len(files)} 份")
    assert len(files) == 1
    assert set(_uids()) == UIDS
    for path in files:
        dashboard = _load(path)
        assert dashboard["uid"] == path.stem, path.name
        assert path.stem in UIDS, path.name


def test_every_dashboard_is_read_only_and_has_no_fixed_id() -> None:
    for path in _files():
        dashboard = _load(path)
        assert dashboard["id"] is None, path.name
        assert dashboard["editable"] is False, path.name
        assert dashboard["schemaVersion"] == 42, path.name
        assert dashboard["title"], path.name


def test_every_panel_is_described_has_a_position_and_a_unique_id() -> None:
    checked = 0
    for path in _files():
        panels = [p for p in _panels(_load(path)) if p["type"] != "row"]
        ids = [p["id"] for p in panels]
        assert len(ids) == len(set(ids)), path.name
        for panel in panels:
            assert panel["title"], (path.name, panel)
            # 說明文字面板自己就是說明，不另寫 description
            if panel["type"] != "text":
                assert panel["description"], (path.name, panel["title"])
            assert set(panel["gridPos"]) == {"h", "w", "x", "y"}, (path.name, panel["title"])
            checked += 1
    print(f"檢查了 {checked} 個面板")
    assert checked >= 6


def test_no_dashboard_carries_import_placeholders() -> None:
    """`${DS_...}` 與 `__inputs` 是匯入精靈用的，provisioning 不會代換。"""
    for path in _files():
        text = path.read_text(encoding="utf-8")
        assert "${DS_" not in text, path.name
        assert "__inputs" not in _load(path), path.name


def test_every_query_names_the_loki_datasource() -> None:
    checked = 0
    for path in _files():
        for panel in _panels(_load(path)):
            if panel["type"] in NO_QUERY_PANELS:
                assert not panel.get("targets"), (path.name, panel.get("title"))
                continue
            assert set(panel["datasource"]) >= {"type", "uid"}, (path.name, panel["title"])
            assert panel["datasource"]["uid"] in DATASOURCE_UIDS, (path.name, panel["title"])
            assert panel["targets"], (path.name, panel["title"])
            for target in panel["targets"]:
                assert target["datasource"]["uid"] in DATASOURCE_UIDS, (path.name, panel["title"])
                assert "type" in target["datasource"], (path.name, panel["title"])
                checked += 1
        for variable in _load(path).get("templating", {}).get("list", []):
            if variable["type"] == "query":
                assert variable["datasource"]["uid"] in DATASOURCE_UIDS, (path.name, variable)
                checked += 1
    print(f"檢查了 {checked} 個查詢")
    assert checked >= 5


def test_the_datasource_uids_are_the_ones_grafana_provisions() -> None:
    values = yaml.safe_load(render_template("observability_fs", "grafana.yaml.j2", **_variables()))
    provisioned = {d["uid"] for d in values["datasources"]["datasources.yaml"]["datasources"]}
    assert provisioned == DATASOURCE_UIDS


def test_every_dashboard_fits_in_a_client_side_apply() -> None:
    for path in _files():
        assert path.stat().st_size < MAX_DASHBOARD_BYTES, path.name


# ---------------------------------------------------------------------------
# grafana 的 values：一個 file provider，dashboardsConfigMaps 跟檔案一一對應
# ---------------------------------------------------------------------------


def _values(**overrides: Any) -> dict[str, Any]:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables(**overrides))
    loaded = yaml.safe_load(rendered)
    assert isinstance(loaded, dict)
    return loaded


def test_there_is_exactly_one_file_provider_and_ui_saves_are_refused() -> None:
    providers = _values()["dashboardProviders"]
    assert list(providers) == ["dashboardproviders.yaml"]
    config = providers["dashboardproviders.yaml"]
    assert config["apiVersion"] == 1
    (provider,) = config["providers"]
    assert provider["name"] == "gh-self-runner"
    assert provider["type"] == "file"
    assert provider["folder"] == "CI"
    assert provider["allowUiUpdates"] is False
    # chart 把 dashboardsConfigMaps 的每個 key 掛在 /var/lib/grafana/dashboards/<key>，
    # provider 讀上一層
    assert provider["options"] == {
        "path": "/var/lib/grafana/dashboards",
        "foldersFromFilesStructure": False,
    }


def test_each_dashboard_file_has_exactly_one_configmap_in_the_values() -> None:
    mapped = _values()["dashboardsConfigMaps"]
    assert mapped == {uid: f"grafana-dashboard-{uid}" for uid in _uids()}
    # 清單換了，values 跟著換（不是寫死的）
    assert _values(observability_fs_dashboards=["other-board"])["dashboardsConfigMaps"] == {
        "other-board": "grafana-dashboard-other-board"
    }


def test_the_values_hold_names_only_not_the_dashboard_json() -> None:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables())
    for path in _files():
        dashboard = _load(path)
        assert dashboard["title"] not in rendered, path.name
    for word in ('"panels"', "panels:", '"templating"', "schemaVersion"):
        assert word not in rendered, word
    print(f"values 長度：{len(rendered)} 字元")
    assert len(rendered) < 5000


# ---------------------------------------------------------------------------
# ConfigMap：一份 JSON 一個，帶兩個 label，內容就是檔案
# ---------------------------------------------------------------------------


def _read_file(kind: str, path: str) -> str:
    """Ansible 的 lookup('ansible.builtin.file')：讀控制端的檔案，去掉結尾換行。"""
    assert kind == "ansible.builtin.file", kind
    return Path(path).read_text(encoding="utf-8").rstrip("\n")


def _configmaps(**overrides: Any) -> list[dict[str, Any]]:
    return render_docs(
        "observability_fs",
        "dashboard-configmaps.yaml.j2",
        **_variables(**overrides),
        lookup=_read_file,
    )


def test_each_dashboard_becomes_one_labelled_configmap_in_monitoring() -> None:
    docs = _configmaps()
    assert len(docs) == len(_files())
    for doc, uid in zip(docs, _uids(), strict=True):
        assert doc["kind"] == "ConfigMap"
        assert doc["metadata"]["name"] == f"grafana-dashboard-{uid}"
        assert doc["metadata"]["namespace"] == "monitoring"
        assert doc["metadata"]["labels"] == {
            DASHBOARD_LABEL: "true",
            "gh-self-runner/managed-by": "gh-self-runner",
        }
        assert list(doc["data"]) == [f"{uid}.json"]


def test_the_configmap_holds_the_file_unchanged() -> None:
    for doc, path in zip(_configmaps(), _files(), strict=True):
        (content,) = doc["data"].values()
        assert json.loads(content) == _load(path), path.name


def test_the_configmap_label_follows_infra_managed_by() -> None:
    for doc in _configmaps(infra_managed_by="sentinel-owner"):
        assert doc["metadata"]["labels"]["gh-self-runner/managed-by"] == "sentinel-owner"


def test_the_configmap_keeps_quotes_backslashes_and_chinese_intact() -> None:
    """`|~ "(?i)$search"` 這類內容有引號與反斜線，YAML 不能把它弄壞。"""
    tricky = {"title": '引號 " 反斜線 \\ 與 $search', "uid": "x"}

    def lookup(kind: str, path: str) -> str:
        assert kind == "ansible.builtin.file"
        return json.dumps(tricky, ensure_ascii=False, indent=2)

    (doc,) = render_docs(
        "observability_fs",
        "dashboard-configmaps.yaml.j2",
        **_variables(observability_fs_dashboards=["x"]),
        lookup=lookup,
    )
    assert json.loads(doc["data"]["x.json"]) == tricky


# ---------------------------------------------------------------------------
# tasks：清單從 fileglob 來、ConfigMap 先套用、多出來的在 release 之後刪
# ---------------------------------------------------------------------------


def test_the_dashboard_list_comes_from_the_json_files() -> None:
    tasks = tasks_in(TASKS / "dashboards.yml")
    listing = _named(tasks, "List the dashboards")
    expression = listing["ansible.builtin.set_fact"]["observability_fs_dashboards"]
    assert "fileglob" in expression
    assert "files/dashboards/*.json" in expression
    # 把 query 換成 Python 的 glob，實際求值（basename 是 Ansible 的 filter）
    env = jinja_env()
    env.filters["basename"] = lambda path: Path(path).name

    def query(kind: str, pattern: str) -> list[str]:
        assert kind == "ansible.builtin.fileglob", kind
        return [str(p) for p in Path("/").glob(pattern.lstrip("/"))]

    found = env.from_string(expression).render(role_path=str(ROLE), query=query)
    assert yaml.safe_load(found) == _uids()


def test_an_empty_dashboard_directory_stops_the_run() -> None:
    check = _named(tasks_in(TASKS / "dashboards.yml"), "Check that there is at least one")
    (condition,) = check["ansible.builtin.assert"]["that"]
    env_ok = render_string("{{ " + condition + " }}", observability_fs_dashboards=["a"])
    env_empty = render_string("{{ " + condition + " }}", observability_fs_dashboards=[])
    assert env_ok == "True" and env_empty == "False"


def test_the_configmaps_are_applied_with_kube_from_a_rendered_fact() -> None:
    tasks = tasks_in(TASKS / "dashboards.yml")
    render = _named(tasks, "Render the dashboard ConfigMaps")
    fact = render["ansible.builtin.set_fact"]["observability_fs_manifest_dashboards"]
    assert "dashboard-configmaps.yaml.j2" in fact
    apply = _named(tasks, "Apply the dashboard ConfigMaps")
    args = apply["ansible.builtin.include_role"]
    assert args == {"name": "kube", "tasks_from": "apply.yml"}
    assert apply["vars"] == {
        "kube_manifest_name": "monitoring-grafana-dashboards",
        "kube_manifest": "{{ observability_fs_manifest_dashboards }}",
    }
    names = [t["name"] for t in tasks]
    assert names.index(render["name"]) < names.index(apply["name"])


def _prune_tasks() -> list[dict[str, Any]]:
    return tasks_in(TASKS / "dashboards_prune.yml")


def test_the_leftover_lookup_is_read_only_and_survives_a_missing_cluster() -> None:
    tasks = _prune_tasks()
    look = _named(tasks, "List the dashboard ConfigMaps")
    text = argv_text(look)
    assert kubectl_verb(text) == "get"
    argv = look[module_of(look)]["argv"]
    assert argv[argv.index("--selector") + 1] == f"{DASHBOARD_LABEL}=true"
    assert argv[argv.index("--namespace") + 1] == "{{ lgtm_namespace }}"
    assert look["changed_when"] is False
    assert look["check_mode"] is False
    assert when_holds(look, kube_cluster_reachable=True)
    assert not when_holds(look, kube_cluster_reachable=False)
    # detect.yml 在用到 kube_cluster_reachable 之前
    names = [t["name"] for t in tasks]
    assert names.index("Find out whether the cluster can be read") < names.index(look["name"])
    warn = _named(tasks, "Warn that leftover dashboards")
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False)
    assert not when_holds(warn, kube_cluster_reachable=True)


def _leftover(in_cluster: list[str], wanted: list[str]) -> list[str]:
    task = _named(_prune_tasks(), "Work out which dashboard ConfigMaps are left over")
    expression = task["ansible.builtin.set_fact"]["observability_fs_dashboards_leftover"]
    out = render_string(
        expression,
        observability_fs_dashboard_configmaps={"stdout": " ".join(in_cluster)},
        observability_fs_dashboards=wanted,
    )
    loaded = yaml.safe_load(out)
    assert isinstance(loaded, list), out
    return loaded


@pytest.mark.parametrize(
    ("in_cluster", "wanted", "leftover"),
    [
        ([], ["ci-runner-queue"], []),
        (["grafana-dashboard-ci-runner-queue"], ["ci-runner-queue"], []),
        (
            ["grafana-dashboard-ci-runner-queue", "grafana-dashboard-ci-old"],
            ["ci-runner-queue"],
            ["grafana-dashboard-ci-old"],
        ),
        # 有 label 但名字不照規則的也算多出來（label 是 infra 打的，清單外的都不該在）
        (["something-else"], ["ci-runner-queue"], ["something-else"]),
        # 清單裡的 uid 是別的 uid 的前綴，不能被誤判成在清單裡
        (
            ["grafana-dashboard-ci-runner"],
            ["ci-runner-queue"],
            ["grafana-dashboard-ci-runner"],
        ),
    ],
)
def test_only_labelled_configmaps_outside_the_list_are_deleted(
    in_cluster: list[str], wanted: list[str], leftover: list[str]
) -> None:
    assert _leftover(in_cluster, wanted) == leftover


def test_the_delete_only_touches_the_leftovers_and_only_with_a_cluster() -> None:
    delete = _named(_prune_tasks(), "Delete the leftover dashboard ConfigMaps")
    argv = delete[module_of(delete)]["argv"]
    assert kubectl_verb(argv_text(delete)) == "delete"
    assert argv[argv.index("delete") + 1] == "configmap"
    assert argv[-1] == "{{ item }}"
    assert "--ignore-not-found" in argv
    assert argv[argv.index("--namespace") + 1] == "{{ lgtm_namespace }}"
    for flag in ("--all", "--selector", "-l"):
        assert flag not in argv, flag
    assert delete["loop"] == "{{ observability_fs_dashboards_leftover }}"
    assert delete["changed_when"] is True
    assert when_holds(delete, kube_cluster_reachable=True)
    assert not when_holds(delete, kube_cluster_reachable=False)


def test_the_label_in_the_lookup_is_the_label_on_the_configmaps() -> None:
    look = _named(_prune_tasks(), "List the dashboard ConfigMaps")
    argv = look[module_of(look)]["argv"]
    key, _, value = argv[argv.index("--selector") + 1].partition("=")
    for doc in _configmaps():
        assert doc["metadata"]["labels"][key] == value


# ---------------------------------------------------------------------------
# 〈CI 的告警與 dashboard〉ci-runner
# ---------------------------------------------------------------------------

CI_RUNNER = DASHBOARDS / "ci-runner.json"


def _ci_runner() -> dict[str, Any]:
    return _load(CI_RUNNER)


def _loki_exprs() -> list[str]:
    return [str(t["expr"]) for p in _panels(_ci_runner()) for t in p.get("targets", [])]


def test_ci_runner_dashboard_has_its_uid_and_only_queries_loki() -> None:
    dashboard = _ci_runner()
    assert dashboard["uid"] == "ci-runner"
    text = CI_RUNNER.read_text(encoding="utf-8")
    for uid in ("mimir", "tempo"):
        assert f'"uid": "{uid}"' not in text, uid
    for panel in _panels(dashboard):
        if panel["type"] in NO_QUERY_PANELS:
            continue
        assert panel["datasource"] == {"type": "loki", "uid": "loki"}, panel["title"]


LISTENER_EVENTS = {"repo_slots", "slot_repo_capped", "pod_unschedulable"}


def test_ci_runner_dashboard_queries_stay_inside_the_event_contract() -> None:
    from ci_events import contract_violations, events_in

    exprs = _loki_exprs()
    assert len(exprs) >= 4
    used: set[str] = set()
    for expr in exprs:
        assert contract_violations(expr) == [], expr
        assert '{namespace="ci-runners"' in expr, expr
        # 事件只讀印它的那個 container（探測或 listener），runner Pod 的 job 輸出偽造不了
        source = "listener" if events_in(expr) <= LISTENER_EVENTS else "probe"
        assert f'container="{source}"' in expr, expr
        used |= events_in(expr)
    assert used == {
        "job_queue_time",
        "probe_sample",
        "job_cancelled_before_start",
        "repo_slots",
        "slot_repo_capped",
    }


def test_ci_runner_dashboard_has_the_four_views_the_spec_lists() -> None:
    panels = [p for p in _panels(_ci_runner()) if p["type"] != "row"]
    exprs = {p["title"]: " ".join(str(t["expr"]) for t in p.get("targets", [])) for p in panels}
    queue = [e for e in exprs.values() if "job_queue_time" in e]
    assert queue
    assert all("event_type" in e and "priority" in e for e in queue)
    # 成功率：covered（真實 job 已證明共用池是通的）算健康；queue_seconds 只有真的探測才有
    assert any("probe_sample" in e and 'result=~"success|covered"' in e for e in exprs.values())
    assert any(
        "probe_sample" in e and 'result="success"' in e and "unwrap queue_seconds" in e
        for e in exprs.values()
    )
    assert any("probe_sample" in e and 'result!~"success|covered"' in e for e in exprs.values())
    assert any("job_cancelled_before_start" in e for e in exprs.values())
    assert [p for p in panels if p["type"] == "alertlist"], "沒有告警清單面板"


def test_the_success_rate_shows_zero_when_every_sample_failed() -> None:
    """分子只查成功樣本的話，全部失敗時分子沒有 series，相除後那個 repo 整條消失，看起來像沒有資料。

    分子要用同一個 repo 的全部樣本乘 0 補齊：全部失敗是 0%，完全沒有探測樣本才是無資料。
    """
    rates = [
        str(t["expr"])
        for p in _panels(_ci_runner())
        if p.get("title") == "探測成功率"
        for t in p.get("targets", [])
    ]
    assert len(rates) == 1, rates
    (expr,) = rates
    samples = (
        'count_over_time({namespace="ci-runners", container="probe"} | json'
        ' | event="probe_sample" [$__auto])'
    )
    succeeded = (
        'count_over_time({namespace="ci-runners", container="probe"} | json'
        ' | event="probe_sample" | result=~"success|covered" [$__auto])'
    )
    assert expr == (
        f"(sum by (repo) ({succeeded}) or (sum by (repo) ({samples}) * 0))"
        f" / sum by (repo) ({samples})"
    )


def test_ci_runner_dashboard_shows_the_slots_of_every_repo() -> None:
    """每個 repo 的佔用與因上限沒分的次數。
    listener 的事件只從 listener container 讀：runner Pod 的 stdout 是 job 的輸出，可以偽造。"""
    exprs = _loki_exprs()
    slots = [e for e in exprs if 'event="repo_slots"' in e]
    capped = [e for e in exprs if 'event="slot_repo_capped"' in e]
    assert any("unwrap held" in e for e in slots) and any("unwrap cap" in e for e in slots)
    assert capped
    for expr in slots + capped:
        assert 'container="listener"' in expr and "by (repo)" in expr, expr
