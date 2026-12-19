"""Grafana 的 dashboard：repo 裡的 JSON、grafana chart 的 dashboard sidecar 與 provider 的 values。

JSON 在 roles/github_runner/files/，由 github_runner role 放進 ConfigMap（模板與移除流程的測試在
test_ci_grafana.py）；Grafana 這一側的 sidecar 設定在 roles/observability_fs。
規格見 docs/spec/observability.md#grafana-dashboard-and-alert-sidecars。
模板與條件式用 jinja2 實際求值，不跑 Ansible、不連叢集。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from helpers import ROLES, group_vars, render_template

DASHBOARDS = ROLES / "github_runner" / "files"
# dashboard 的 uid：只有共用池的那一份
UIDS = {"ci-runner"}
# Grafana 只有 Loki 一個 datasource（沒有 Mimir、Tempo）
DATASOURCE_UIDS = {"loki"}
# 不查資料的面板：沒有 target，也就沒有 datasource
NO_QUERY_PANELS = {"text", "row", "alertlist"}
# client-side apply 把整個物件存進 last-applied 的 annotation，annotation 總和上限 256 KiB
MAX_DASHBOARD_BYTES = 200_000


def _files() -> list[Path]:
    return sorted(DASHBOARDS.glob("*-dashboard.json"))


def _uids() -> list[str]:
    return [_load(p)["uid"] for p in _files()]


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


# ---------------------------------------------------------------------------
# 每份 JSON 的寫法
# ---------------------------------------------------------------------------


def test_every_dashboard_parses_and_its_uid_is_the_expected_one() -> None:
    files = _files()
    print(f"dashboard 檔案：{len(files)} 份")
    assert [p.name for p in files] == ["ci-runner-dashboard.json"]
    assert set(_uids()) == UIDS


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
# grafana 的 values：dashboard sidecar 與它的 provider（內容由 github_runner 放進 ConfigMap）
# ---------------------------------------------------------------------------


def _values(**overrides: Any) -> dict[str, Any]:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables(**overrides))
    loaded = yaml.safe_load(rendered)
    assert isinstance(loaded, dict)
    return loaded


def test_the_dashboard_sidecar_has_one_provider_and_ui_saves_are_refused() -> None:
    sidecar = _values()["sidecar"]["dashboards"]
    provider = sidecar["provider"]
    # 沿用以前 values 裡 provider 的名稱：升級時 Grafana 認得同一個 provider，不會留下孤兒 dashboard
    assert provider["name"] == "gh-self-runner"
    assert provider["type"] == "file"
    # 不寫死資料夾：寫死的話 provider 每次重掃都會建回來，移除共用池後刪不掉
    # （2026-12-18 在 local 實測）。
    # 資料夾由每份 ConfigMap 的 annotation 決定，目錄結構就是資料夾
    assert "folder" not in provider
    assert sidecar["folderAnnotation"] == group_vars("lgtm.yml")["lgtm_grafana_folder_annotation"]
    assert provider["allowUiUpdates"] is False
    # 檔案消失 Grafana 就刪掉 dashboard：移除共用池靠這個（設成 true 會留下刪不掉的 dashboard）
    assert provider["disableDelete"] is False
    assert provider["foldersFromFilesStructure"] is True
    assert sidecar["enabled"] is True
    assert sidecar["label"] == group_vars("lgtm.yml")["lgtm_grafana_dashboard_label"]
    assert sidecar["labelValue"] == "true"
    assert sidecar["resource"] == "configmap"


def test_the_values_hold_no_dashboard_json_and_no_names_of_configmaps() -> None:
    rendered = render_template("observability_fs", "grafana.yaml.j2", **_variables())
    for path in _files():
        assert _load(path)["title"] not in rendered, path.name
    for word in ('"panels"', "panels:", '"templating"', "schemaVersion", "grafana-dashboard-"):
        assert word not in rendered, word
    print(f"values 長度：{len(rendered)} 字元")
    assert len(rendered) < 6000


# ---------------------------------------------------------------------------
# docs/spec/observability.md#ci-alerts-and-dashboard: ci-runner
# ---------------------------------------------------------------------------

CI_RUNNER = DASHBOARDS / "ci-runner-dashboard.json"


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
        if p.get("title") == "Probe success rate"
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
