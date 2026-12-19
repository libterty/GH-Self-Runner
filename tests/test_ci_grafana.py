"""共用池的 Grafana 內容（dashboard 與告警規則）由 github_runner role 擁有。

規格見 docs/spec/observability.md#ci-alerts-and-dashboard，決策見 docs/adr/0005。
這裡驗：
- 兩份 ConfigMap 的模板（帶 label、內容就是 repo 裡的檔案）與移除時只含 deleteRules 的那一份；
- present：套用前先唯讀確認 Grafana 有兩個 sidecar，沒有就停；
- absent：先刪規則、確認 Grafana 真的沒有了、才刪 ConfigMap，再等 dashboard 消失、刪空的 CI 資料夾；
- 進 Grafana 容器跑的 API 腳本（files/grafana_api.py），用本機的假 Grafana 實際跑。
刻意不測、只能在部署環境驗的：kubectl exec 進原生 sidecar、sidecar 實際同步與 reload、
Grafana 對 deleteRules 與資料夾刪除的實際行為（docs/spec/observability.md#verification-status）。
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import (
    ROLES,
    argv_text,
    group_vars,
    include_role_args,
    jinja_env,
    kubectl_verb,
    module_of,
    pool_vars,
    render_docs,
    render_string,
    render_template,
    tasks_in,
    when_holds,
)

ROLE = ROLES / "github_runner"
TASKS = ROLE / "tasks"
FILES = ROLE / "files"
DASHBOARD_FILE = FILES / "ci-runner-dashboard.json"
ALERTS_TEMPLATE = "ci-runner-alerts.yaml.j2"
API_SCRIPT = FILES / "grafana_api.py"
Task = dict[str, Any]

UIDS = [
    "ci-runner-probe-failing",
    "ci-runner-probe-cycle-missing",
    "ci-runner-job-stuck",
    "ci-runner-queue-slo",
    "ci-runner-pod-unschedulable",
]
BOTH = "grafana grafana-init-sc-alerts grafana-init-sc-dashboard"
# 移除前查到的規則狀態：rc 1 是還有規則，rc 0 是已經都沒了
PRESENT = {"github_runner_grafana_rules_present": {"rc": 1}}
GONE = {"github_runner_grafana_rules_present": {"rc": 0}}


def _vars(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        **group_vars("main.yml"),
        **group_vars("versions.yml"),
        **group_vars("images.yml"),
        **group_vars("lgtm.yml"),
        **pool_vars(),
        "role_path": str(ROLE),
        "github_runner_alert_uids": UIDS,
    }
    values.update(overrides)
    return values


def _lookup(variables: dict[str, Any]) -> Any:
    """Ansible 的 lookup：file 讀控制端的檔案，template 用同一組變數渲染模板；去掉結尾換行。"""

    def lookup(kind: str, path: str) -> str:
        if kind == "ansible.builtin.template":
            return render_template("github_runner", path, **variables).rstrip("\n")
        assert kind == "ansible.builtin.file", kind
        return Path(path).read_text(encoding="utf-8").rstrip("\n")

    return lookup


def _named(path: Path, name: str) -> Task:
    matches = [t for t in tasks_in(path) if t["name"] == name]
    assert len(matches) == 1, f"{path.name}: {name!r} 找到 {len(matches)} 個"
    return matches[0]


def _names(path: Path) -> list[str]:
    return [t["name"] for t in tasks_in(path)]


# ---------------------------------------------------------------------------
# ConfigMap 的模板
# ---------------------------------------------------------------------------


def _configmaps(**overrides: Any) -> dict[str, dict[str, Any]]:
    variables = _vars(**overrides)
    docs = render_docs(
        "github_runner", "ci-grafana.yaml.j2", **variables, lookup=_lookup(variables)
    )
    return {d["metadata"]["name"]: d for d in docs}


def test_the_role_ships_the_two_files_the_script_and_the_templates() -> None:
    assert {p.name for p in FILES.iterdir() if p.is_file()} == {
        "ci-runner-dashboard.json",
        "grafana_api.py",
    }
    templates = {p.name for p in (ROLE / "templates").iterdir()}
    assert {"ci-grafana.yaml.j2", "ci-grafana-alert-delete.yaml.j2", ALERTS_TEMPLATE} <= templates


def test_the_dashboard_and_the_alerts_become_two_labelled_configmaps_in_monitoring() -> None:
    lgtm = group_vars("lgtm.yml")
    runner = group_vars("github_runner.yml")
    found = _configmaps()
    assert set(found) == {
        runner["github_runner_grafana_dashboard_configmap"],
        runner["github_runner_grafana_alerts_configmap"],
    }
    dashboard = found[runner["github_runner_grafana_dashboard_configmap"]]
    alerts = found[runner["github_runner_grafana_alerts_configmap"]]
    for doc in (dashboard, alerts):
        assert doc["kind"] == "ConfigMap"
        assert doc["metadata"]["namespace"] == lgtm["lgtm_namespace"]
    assert dashboard["metadata"]["labels"] == {
        lgtm["lgtm_grafana_dashboard_label"]: "true",
        "gh-self-runner/managed-by": "gh-self-runner",
    }
    assert alerts["metadata"]["labels"] == {
        lgtm["lgtm_grafana_alert_label"]: "true",
        "gh-self-runner/managed-by": "gh-self-runner",
    }
    # dashboard 放進哪個資料夾由 ConfigMap 自己帶：observability 的 values 裡沒有 CI 的名稱
    assert dashboard["metadata"]["annotations"] == {
        lgtm["lgtm_grafana_folder_annotation"]: runner["github_runner_grafana_folder"],
    }


def test_the_dashboard_label_is_the_one_the_old_configmap_had() -> None:
    """升級時 sidecar 認領同名、同 label 的既有 ConfigMap，不會多出第二份 dashboard。"""
    assert (
        group_vars("lgtm.yml")["lgtm_grafana_dashboard_label"] == "gh-self-runner/grafana-dashboard"
    )
    assert group_vars("github_runner.yml")["github_runner_grafana_dashboard_configmap"] == (
        "grafana-dashboard-ci-runner"
    )


def test_the_configmaps_hold_the_dashboard_file_and_the_rendered_alerts() -> None:
    runner = group_vars("github_runner.yml")
    found = _configmaps()
    dashboard = found[runner["github_runner_grafana_dashboard_configmap"]]["data"]
    alerts = found[runner["github_runner_grafana_alerts_configmap"]]["data"]
    assert list(dashboard) == [runner["github_runner_grafana_dashboard_key"]]
    assert list(alerts) == [runner["github_runner_grafana_alerts_key"]]
    assert json.loads(dashboard[runner["github_runner_grafana_dashboard_key"]]) == json.loads(
        DASHBOARD_FILE.read_text(encoding="utf-8")
    )
    assert yaml.safe_load(alerts[runner["github_runner_grafana_alerts_key"]]) == yaml.safe_load(
        render_template("github_runner", ALERTS_TEMPLATE, **_vars())
    )


def test_the_configmap_keeps_go_templates_quotes_and_backslashes_intact() -> None:
    """告警的 annotation 可以寫 Grafana 的 Go 模板（兩個左大括號）：ConfigMap 原樣帶過去，
    不再經過 chart 的 tpl，所以不需要避開。"""
    tricky = 'apiVersion: 1\n# {{ $labels.repo }} "引號" \\ 反斜線\n'
    key = group_vars("github_runner.yml")["github_runner_grafana_alerts_key"]

    def lookup(kind: str, path: str) -> str:
        return tricky if kind == "ansible.builtin.template" else "{}"

    docs = render_docs("github_runner", "ci-grafana.yaml.j2", **_vars(), lookup=lookup)
    (alerts,) = [d for d in docs if key in d["data"]]
    assert alerts["data"][key].rstrip("\n") == tricky.rstrip("\n")


def test_the_configmap_labels_follow_infra_managed_by() -> None:
    for doc in _configmaps(infra_managed_by="sentinel-owner").values():
        assert doc["metadata"]["labels"]["gh-self-runner/managed-by"] == "sentinel-owner"


def _delete_only(**overrides: Any) -> dict[str, Any]:
    (doc,) = render_docs("github_runner", "ci-grafana-alert-delete.yaml.j2", **_vars(**overrides))
    return doc


def test_the_removal_configmap_has_the_same_name_labels_and_key_but_only_delete_rules() -> None:
    runner = group_vars("github_runner.yml")
    lgtm = group_vars("lgtm.yml")
    doc = _delete_only()
    same = _configmaps()[runner["github_runner_grafana_alerts_configmap"]]
    # 同名、同 label、同 key：sidecar 把檔案換掉，不是多放一個檔案（兩個檔案的規則會互相衝突）
    assert doc["metadata"] == same["metadata"]
    assert list(doc["data"]) == list(same["data"])
    content = yaml.safe_load(doc["data"][runner["github_runner_grafana_alerts_key"]])
    assert content == {"apiVersion": 1, "deleteRules": [{"orgId": 1, "uid": uid} for uid in UIDS]}
    assert lgtm["lgtm_grafana_alert_label"] in doc["metadata"]["labels"]


def test_the_removal_configmap_follows_the_uids_it_is_given() -> None:
    key = group_vars("github_runner.yml")["github_runner_grafana_alerts_key"]
    doc = _delete_only(github_runner_alert_uids=["a", "b"])
    assert yaml.safe_load(doc["data"][key])["deleteRules"] == [
        {"orgId": 1, "uid": "a"},
        {"orgId": 1, "uid": "b"},
    ]


def test_the_uids_to_delete_are_read_from_the_alert_file_not_typed_twice() -> None:
    task = _named(TASKS / "grafana_remove.yml", "Read the alert rule uids from the rule file")
    expression = task["ansible.builtin.set_fact"]["github_runner_alert_uids"]
    assert ALERTS_TEMPLATE in expression
    variables = _vars()
    found = render_string(expression, **variables, lookup=_lookup(variables))
    assert yaml.safe_load(found) == UIDS


def test_the_alert_file_and_the_dashboard_folder_are_the_same_folder() -> None:
    folder = group_vars("github_runner.yml")["github_runner_grafana_folder"]
    document = yaml.safe_load(render_template("github_runner", ALERTS_TEMPLATE, **_vars()))
    assert {g["folder"] for g in document["groups"]} == {folder}


# ---------------------------------------------------------------------------
# present：套用前先唯讀確認 Grafana 有兩個 sidecar
# ---------------------------------------------------------------------------


def _present() -> list[Task]:
    return tasks_in(TASKS / "present.yml")


def test_present_checks_grafana_before_it_changes_anything_and_applies_at_the_end() -> None:
    names = _names(TASKS / "present.yml")
    check = next(
        t["name"]
        for t in _present()
        if t.get("ansible.builtin.include_tasks") == "grafana_check.yml"
    )
    apply = next(
        t["name"]
        for t in _present()
        if t.get("ansible.builtin.include_tasks") == "grafana_apply.yml"
    )
    # 檢查在任何寫入之前（PAT 都問完、映像還沒匯入），套用在共用池都部署完之後
    assert names.index("Stop when there is no listener PAT") < names.index(check)
    assert names.index(check) < names.index("Import the runner image from the bundle")
    assert names.index(apply) > names.index("Deploy the probe")


def test_the_check_is_read_only_and_survives_a_missing_cluster() -> None:
    path = TASKS / "grafana_check.yml"
    read = _named(path, "Read the sidecars of the Grafana Deployment")
    argv = read[module_of(read)]["argv"]
    assert kubectl_verb(argv_text(read)) == "get"
    assert "--ignore-not-found" in argv
    assert argv[argv.index("--namespace") + 1] == "{{ lgtm_namespace }}"
    assert read["changed_when"] is False
    assert read["check_mode"] is False
    assert when_holds(read, kube_cluster_reachable=True)
    assert not when_holds(read, kube_cluster_reachable=False)
    names = _names(path)
    assert names.index("Find out whether the cluster can be read") < names.index(read["name"])
    warn = _named(path, "Warn that Grafana was not looked at in this dry-run")
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False)
    assert not when_holds(warn, kube_cluster_reachable=True)


@pytest.mark.parametrize(
    ("stdout", "check_mode", "stops"),
    [
        (BOTH, False, False),
        ("grafana grafana-init-sc-dashboard grafana-init-sc-alerts", False, False),
        # Deployment 不存在（--ignore-not-found 印空）：observability 還沒裝
        ("", False, True),
        # 舊版的 release：有 Deployment，沒有 sidecar
        ("grafana", False, True),
        ("grafana grafana-init-sc-dashboard", False, True),
        ("grafana grafana-init-sc-alerts", False, True),
        # dry-run 不停：這次部署不會改叢集，observability 可能是同一次 site.yml 才裝的
        ("", True, False),
        ("grafana", True, False),
    ],
)
def test_the_run_stops_unless_grafana_has_both_sidecars(
    stdout: str, check_mode: bool, stops: bool
) -> None:
    stop = _named(TASKS / "grafana_check.yml", "Stop when Grafana cannot pick up the CI content")
    conditions = stop["ansible.builtin.assert"]["that"]
    env = jinja_env()
    variables = {
        **_vars(),
        "github_runner_grafana_read": {"stdout": stdout},
        "ansible_check_mode": check_mode,
    }
    holds = all(bool(env.compile_expression(c)(**variables)) for c in conditions)
    assert holds is (not stops)
    assert "make deploy-observability" in stop["ansible.builtin.assert"]["fail_msg"]
    assert not when_holds(stop, kube_cluster_reachable=False)


def test_the_dry_run_says_when_grafana_is_not_ready_yet() -> None:
    warn = _named(TASKS / "grafana_check.yml", "Warn that Grafana is not ready in this dry-run")
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    base = {**_vars(), "kube_cluster_reachable": True}
    ready = {**base, "ansible_check_mode": True, "github_runner_grafana_read": {"stdout": BOTH}}
    missing = {**base, "ansible_check_mode": True, "github_runner_grafana_read": {"stdout": ""}}
    real = {**base, "ansible_check_mode": False, "github_runner_grafana_read": {"stdout": ""}}
    assert not when_holds(warn, **ready)
    assert when_holds(warn, **missing)
    assert not when_holds(warn, **real)


def test_the_apply_renders_both_configmaps_first_and_uses_kube() -> None:
    path = TASKS / "grafana_apply.yml"
    render = _named(path, "Render the Grafana dashboard and alert ConfigMaps")
    assert "ci-grafana.yaml.j2" in str(render)
    apply = _named(path, "Apply the Grafana dashboard and alert ConfigMaps")
    assert include_role_args(apply) == {"name": "kube", "tasks_from": "apply.yml"}
    assert apply["vars"] == {
        "kube_manifest_name": "ci-grafana",
        "kube_manifest": "{{ github_runner_grafana_manifest }}",
    }
    names = _names(path)
    assert names.index(render["name"]) < names.index(apply["name"])


# ---------------------------------------------------------------------------
# absent：刪規則、確認、才刪 ConfigMap，再等 dashboard、刪空的資料夾
# ---------------------------------------------------------------------------

REMOVE = TASKS / "grafana_remove.yml"


def test_absent_cleans_grafana_last_so_a_grafana_problem_never_blocks_the_pool_removal() -> None:
    names = _names(TASKS / "absent.yml")
    include = next(
        t["name"]
        for t in tasks_in(TASKS / "absent.yml")
        if t.get("ansible.builtin.include_tasks") == "grafana_remove.yml"
    )
    assert names.index("Delete the ci-runners namespace") < names.index(include)
    assert names.index("Delete the old AppArmor profile") < names.index(include)
    assert names.index("Say which scale sets must be deleted on GitHub by hand") < names.index(
        include
    )


def test_without_grafana_only_the_stale_configmaps_are_removed_and_it_says_so() -> None:
    warn = _named(REMOVE, "Warn that there is no Grafana to clean")
    msg = warn["ansible.builtin.debug"]["msg"]
    assert "[WARNING]" in msg
    base = {**_vars(), "kube_cluster_reachable": True}
    assert when_holds(warn, **base, github_runner_grafana_read={"stdout": ""})
    assert not when_holds(warn, **base, github_runner_grafana_read={"stdout": BOTH})
    assert not when_holds(warn, **{**_vars(), "kube_cluster_reachable": False})
    # Deployment 不在，但 namespace 可能還在、ConfigMap 可能還在：之後裝 observability 會把它們
    # 重新放進 Grafana，所以照樣刪（--ignore-not-found，兩個都不在也不會失敗）
    delete = _named(REMOVE, "Delete the leftover Grafana ConfigMaps when Grafana is gone")
    argv = delete["ansible.builtin.command"]["argv"]
    assert kubectl_verb(argv_text(delete)) == "delete"
    assert "--ignore-not-found" in argv
    assert argv[argv.index("--namespace") + 1] == "{{ lgtm_namespace }}"
    assert argv[-2:] == [
        "{{ github_runner_grafana_dashboard_configmap }}",
        "{{ github_runner_grafana_alerts_configmap }}",
    ]
    assert when_holds(delete, **base, github_runner_grafana_read={"stdout": ""})
    assert not when_holds(delete, **base, github_runner_grafana_read={"stdout": BOTH})


def test_an_old_grafana_without_sidecars_stops_after_the_pool_is_gone() -> None:
    stop = _named(REMOVE, "Stop when Grafana has no sidecars to clean through")
    conditions = stop["ansible.builtin.assert"]["that"]
    env = jinja_env()

    def holds(stdout: str) -> bool:
        variables = {**_vars(), "github_runner_grafana_read": {"stdout": stdout}}
        return all(bool(env.compile_expression(c)(**variables)) for c in conditions)

    assert holds(BOTH)
    assert not holds("grafana")
    assert not holds("grafana grafana-init-sc-dashboard")
    assert "make deploy-observability" in stop["ansible.builtin.assert"]["fail_msg"]
    # Grafana 根本不在時不是這個停點（那是上面那條警告）
    base = {**_vars(), "kube_cluster_reachable": True}
    assert not when_holds(stop, **base, github_runner_grafana_read={"stdout": ""})
    assert when_holds(stop, **base, github_runner_grafana_read={"stdout": "grafana"})


def _flow() -> list[Task]:
    """有 Grafana 時才走的那一串（都帶 github_runner_grafana_has_sidecars 之類的條件）。"""
    return tasks_in(REMOVE)


def test_the_removal_runs_in_the_order_delete_confirm_then_remove() -> None:
    names = _names(REMOVE)
    order = [
        "Read the alert rule uids from the rule file",
        "Render the alert ConfigMap that only deletes the rules",
        "Find out whether the cluster can be read",
        "Read the sidecars of the Grafana Deployment",
        # 規則已經沒了就不再建 deleteRules 那一份：重跑移除時 changed=0
        "Check whether Grafana still has the CI alert rules",
        # 先把 ConfigMap 換成只有 deleteRules 的那一份：sidecar 寫檔並 reload，Grafana 才會刪規則
        "Replace the alert ConfigMap with one that only deletes the rules",
        "Wait until Grafana has deleted every alert rule",
        # 確認之後才刪 ConfigMap：檔案消失不會讓 Grafana 刪 provisioning 建的規則
        "Delete the alert ConfigMap",
        "Delete the dashboard ConfigMap",
        "Wait until Grafana has deleted the dashboard",
        "Delete the CI folder when it is empty",
    ]
    positions = [names.index(n) for n in order]
    assert positions == sorted(positions)


def test_the_rule_removal_is_applied_through_kube_from_a_rendered_fact() -> None:
    render = _named(REMOVE, "Render the alert ConfigMap that only deletes the rules")
    assert "ci-grafana-alert-delete.yaml.j2" in str(render)
    apply = _named(REMOVE, "Replace the alert ConfigMap with one that only deletes the rules")
    assert include_role_args(apply) == {"name": "kube", "tasks_from": "apply.yml"}
    assert apply["vars"]["kube_manifest_name"] == "ci-grafana-alert-delete"
    assert apply["vars"]["kube_manifest"] == "{{ github_runner_grafana_delete_manifest }}"
    names = _names(REMOVE)
    assert names.index(render["name"]) < names.index(apply["name"])
    # 只在 Grafana 有 sidecar 時才做
    ready = {**_vars(), "kube_cluster_reachable": True, **PRESENT}
    assert when_holds(apply, **ready, github_runner_grafana_read={"stdout": BOTH})
    assert not when_holds(apply, **ready, github_runner_grafana_read={"stdout": ""})
    assert not when_holds(apply, **{**_vars(), "kube_cluster_reachable": False})


def _exec_argv(task: Task) -> list[str]:
    argv = task["ansible.builtin.command"]["argv"]
    assert argv[:3] == ["k3s", "kubectl", "exec"], task["name"]
    return list(argv)


def test_every_api_call_goes_through_the_alerts_sidecar_with_the_script_on_stdin() -> None:
    calls = [t for t in _flow() if "exec" in argv_text(t).split()[:3]]
    print(f"進 Grafana 容器的 task：{[t['name'] for t in calls]}")
    # 先查規則、等規則消失、等 dashboard 消失、刪資料夾
    assert len(calls) == 4
    for task in calls:
        argv = _exec_argv(task)
        assert "--stdin" in argv
        assert argv[argv.index("--namespace") + 1] == "{{ lgtm_namespace }}"
        assert argv[argv.index("--container") + 1] == "{{ github_runner_grafana_alerts_sidecar }}"
        assert "deployment/{{ github_runner_grafana_deployment }}" in argv
        # 腳本從 stdin 讀（python3 -），帳密只在容器自己的環境變數裡，不經過 Ansible
        dash = argv.index("--", argv.index("--container"))
        assert argv[dash + 1 : dash + 3] == ["python3", "-"]
        assert "grafana_api.py" in task["ansible.builtin.command"]["stdin"]
        text = argv_text(task) + str(task["ansible.builtin.command"]["stdin"])
        for word in ("REQ_PASSWORD", "admin-password", "Authorization"):
            assert word not in text, (task["name"], word)


def test_the_rules_are_confirmed_gone_with_a_bounded_retry_and_failure_is_loud() -> None:
    wait = _named(REMOVE, "Wait until Grafana has deleted every alert rule")
    argv = _exec_argv(wait)
    start = argv.index("-")
    assert argv[start + 1 :] == ["alert-rules-gone", "{{ github_runner_alert_uids | join(',') }}"]
    assert wait["retries"] == "{{ github_runner_grafana_alerts_wait_retries }}"
    assert wait["delay"] == "{{ github_runner_grafana_wait_delay_seconds }}"
    runner = group_vars("github_runner.yml")
    total = (
        runner["github_runner_grafana_alerts_wait_retries"]
        * runner["github_runner_grafana_wait_delay_seconds"]
    )
    assert 30 <= total <= 300, "有逾時，但不能短到來不及 reload"
    # rc 1 是「還在」：繼續等；0 成功、2 是真的出錯：不重試，直接進 failed_when
    until = jinja_env().compile_expression(wait["until"])
    assert [until(**{wait["register"]: {"rc": rc}}) for rc in (0, 1, 2)] == [True, False, True]
    failed = jinja_env().compile_expression(wait["failed_when"])
    assert [failed(**{wait["register"]: {"rc": rc}}) for rc in (0, 1, 2)] == [False, True, True]
    assert wait["changed_when"] is False


def test_the_alert_configmap_is_deleted_only_after_the_confirmation_and_never_by_label() -> None:
    delete = _named(REMOVE, "Delete the alert ConfigMap")
    argv = delete["ansible.builtin.command"]["argv"]
    assert kubectl_verb(argv_text(delete)) == "delete"
    assert argv[-1] == "{{ github_runner_grafana_alerts_configmap }}"
    assert "--ignore-not-found" in argv
    for flag in ("--all", "--selector", "-l"):
        assert flag not in argv, flag
    names = _names(REMOVE)
    assert names.index("Wait until Grafana has deleted every alert rule") < names.index(
        delete["name"]
    )


def test_the_dashboard_configmap_is_deleted_then_the_dashboard_is_awaited() -> None:
    delete = _named(REMOVE, "Delete the dashboard ConfigMap")
    argv = delete["ansible.builtin.command"]["argv"]
    assert argv[-1] == "{{ github_runner_grafana_dashboard_configmap }}"
    assert "--ignore-not-found" in argv
    wait = _named(REMOVE, "Wait until Grafana has deleted the dashboard")
    argv = _exec_argv(wait)
    assert argv[argv.index("-") + 1 :] == ["dashboard-gone", "{{ github_runner_dashboard_uid }}"]
    until = jinja_env().compile_expression(wait["until"])
    assert [until(**{wait["register"]: {"rc": rc}}) for rc in (0, 1, 2)] == [True, False, True]
    assert wait["retries"] == "{{ github_runner_grafana_dashboard_wait_retries }}"
    names = _names(REMOVE)
    assert names.index(delete["name"]) < names.index(wait["name"])


def test_the_dashboard_uid_is_read_from_the_dashboard_file() -> None:
    task = _named(REMOVE, "Read the dashboard uid from the dashboard file")
    expression = task["ansible.builtin.set_fact"]["github_runner_dashboard_uid"]
    assert "ci-runner-dashboard.json" in expression
    found = render_string(expression, role_path=str(ROLE), lookup=_lookup({}))
    assert found.strip() == "ci-runner"


def test_the_ci_folder_is_deleted_by_title_only_when_empty_and_a_leftover_only_warns() -> None:
    delete = _named(REMOVE, "Delete the CI folder when it is empty")
    argv = _exec_argv(delete)
    assert argv[argv.index("-") + 1] == "delete-empty-folder"
    assert argv[argv.index("-") + 2] == "{{ github_runner_grafana_folder }}"
    # 3 是資料夾裡還有東西：不是錯誤，警告並留著
    assert delete["failed_when"] == f"{delete['register']}.rc not in [0, 3]"
    warn = _named(REMOVE, "Warn that the CI folder was kept")
    assert "[WARNING]" in warn["ansible.builtin.debug"]["msg"]
    base = {
        **_vars(),
        "kube_cluster_reachable": True,
        "ansible_check_mode": False,
        "github_runner_grafana_read": {"stdout": BOTH},
    }
    kept = {**base, delete["register"]: {"rc": 3, "stdout": "x"}}
    done = {**base, delete["register"]: {"rc": 0, "stdout": "deleted"}}
    assert when_holds(warn, **kept)
    assert not when_holds(warn, **done)
    # --check 時 command 沒有執行，不看它的結果
    assert not when_holds(warn, **{**kept, "ansible_check_mode": True})


def test_a_second_removal_skips_the_delete_rules_configmap_when_the_rules_are_gone() -> None:
    """重跑 make remove-runner：規則上一次就刪掉了。

    不再建只有 deleteRules 的那一份再刪掉，第二次跑 changed=0。
    """
    check = _named(REMOVE, "Check whether Grafana still has the CI alert rules")
    argv = _exec_argv(check)
    assert argv[argv.index("-") + 1] == "alert-rules-gone"
    assert check["register"] == "github_runner_grafana_rules_present"
    assert check["changed_when"] is False
    # 唯讀，--check 也要查，dry-run 才看得出會不會改
    assert check["check_mode"] is False
    # 0 都沒了、1 還有：兩個都是正常結果；2 是連不上或帳密不對
    assert check["failed_when"] == f"{check['register']}.rc not in [0, 1]"
    base = {
        **_vars(),
        "kube_cluster_reachable": True,
        "ansible_check_mode": False,
        "github_runner_grafana_read": {"stdout": BOTH},
    }
    assert when_holds(check, **base)
    assert not when_holds(check, **{**base, "github_runner_grafana_read": {"stdout": ""}})
    for name in (
        "Replace the alert ConfigMap with one that only deletes the rules",
        "Wait until Grafana has deleted every alert rule",
    ):
        task = _named(REMOVE, name)
        assert when_holds(task, **base, **PRESENT), name
        assert not when_holds(task, **base, **GONE), name
    # 刪 ConfigMap 與資料夾不看這個結果：上一次中斷時它們可能還在，留著會被 sidecar 放回 Grafana。
    # 東西不在時 --ignore-not-found 沒有輸出、資料夾腳本不印「已刪除」，都不算 changed
    for name in ("Delete the alert ConfigMap", "Delete the dashboard ConfigMap"):
        task = _named(REMOVE, name)
        assert when_holds(task, **base, **GONE), name
        assert task["changed_when"] == f"{task['register']}.stdout | length > 0"


def test_the_removal_does_nothing_without_a_readable_cluster_and_respects_check_mode() -> None:
    """--check 時 command 預設跳過，不刪也不 exec；只有讀叢集那一步（check_mode: false）會跑。"""
    unreachable = {**_vars(), "kube_cluster_reachable": False, "ansible_check_mode": True}
    for task in _flow():
        module = module_of(task)
        if module == "ansible.builtin.command":
            if task["name"].startswith(("Read the sidecars", "Check whether Grafana still has")):
                assert task["check_mode"] is False
            else:
                assert "check_mode" not in task, task["name"]
            assert not when_holds(
                task, **unreachable, **PRESENT, github_runner_grafana_read={"stdout": BOTH}
            )
    # 讀叢集的 task 不會被當成有變更
    read = _named(REMOVE, "Read the sidecars of the Grafana Deployment")
    assert read["changed_when"] is False


def test_the_waits_do_not_run_in_check_mode_because_nothing_was_deleted() -> None:
    """等待的 task 是唯讀的：--check 沒有真的刪，等不到規則消失，會空等到逾時才失敗。"""
    for name in (
        "Wait until Grafana has deleted every alert rule",
        "Wait until Grafana has deleted the dashboard",
    ):
        task = _named(REMOVE, name)
        base = {**_vars(), "kube_cluster_reachable": True, **PRESENT}
        both = {"github_runner_grafana_read": {"stdout": BOTH}}
        assert when_holds(task, **base, **both, ansible_check_mode=False)
        assert not when_holds(task, **base, **both, ansible_check_mode=True)


def test_no_removal_task_leaks_the_admin_credentials() -> None:
    for task in _flow():
        text = str(task)
        assert "admin-password" not in text, task["name"]
        assert "REQ_PASSWORD" not in text, task["name"]


# ---------------------------------------------------------------------------
# files/grafana_api.py：用本機的假 Grafana 實際跑
# ---------------------------------------------------------------------------

PASSWORD = "s3cr3t-not-in-output"


class FakeGrafana:
    """只實作腳本會打的幾個 endpoint；狀態由測試設定。"""

    def __init__(self) -> None:
        self.rules: set[str] = set()
        self.folders: list[dict[str, str]] = []
        self.search: list[dict[str, Any]] = []
        self.subfolders: list[dict[str, str]] = []
        self.rule_objects: list[dict[str, str]] = []
        self.library: list[dict[str, str]] = []
        self.dashboards: set[str] = set()
        self.deleted: list[str] = []
        self.requests: list[str] = []
        self.auth_seen: set[str] = set()
        self.fail_auth = False
        # 這些路徑（不含 query）回 404 或回錯的格式，模擬清單查詢失敗
        self.missing: set[str] = set()
        self.wrong_shape: set[str] = set()


@pytest.fixture
def grafana() -> Iterator[tuple[FakeGrafana, str]]:
    state = FakeGrafana()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:  # 不印每筆請求
            return

        def _send(self, status: int, body: Any) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _route(self, method: str) -> None:
            state.requests.append(f"{method} {self.path}")
            state.auth_seen.add(self.headers.get("Authorization", ""))
            if state.fail_auth:
                return self._send(401, {"message": "Unauthorized"})
            path, _, query = self.path.partition("?")
            key = path + ("?parentUid" if "parentUid=" in query else "")
            if key in state.missing:
                return self._send(404, {"message": "not found"})
            if key in state.wrong_shape:
                return self._send(200, {"message": "not what you expected"})
            if path.startswith("/api/v1/provisioning/alert-rules/") and method == "GET":
                uid = path.rsplit("/", 1)[1]
                if uid in state.rules:
                    return self._send(200, {"uid": uid})
                return self._send(404, {"message": "alert rule not found"})
            if path == "/api/v1/provisioning/alert-rules" and method == "GET":
                return self._send(200, state.rule_objects)
            if path.startswith("/api/dashboards/uid/") and method == "GET":
                uid = path.rsplit("/", 1)[1]
                if uid in state.dashboards:
                    return self._send(200, {"dashboard": {"uid": uid}})
                return self._send(404, {"message": "Dashboard not found"})
            if path == "/api/folders" and method == "GET":
                if "parentUid=" in query:
                    return self._send(200, state.subfolders)
                return self._send(200, state.folders)
            if path == "/api/search" and method == "GET":
                return self._send(200, state.search)
            if path == "/api/library-elements" and method == "GET":
                return self._send(200, {"result": {"elements": state.library}})
            if path.startswith("/api/folders/") and method == "DELETE":
                state.deleted.append(path.rsplit("/", 1)[1])
                return self._send(200, {"message": "Folder deleted"})
            return self._send(500, {"message": f"unexpected {method} {self.path}"})

        def do_GET(self) -> None:
            self._route("GET")

        def do_DELETE(self) -> None:
            self._route("DELETE")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _run(url: str, *args: str, user: str = "admin") -> subprocess.CompletedProcess[str]:
    """跟 kubectl exec 一樣：腳本從 stdin 讀，帳密只在環境變數。"""
    env = {
        **{k: v for k, v in os.environ.items() if k in {"PATH", "SYSTEMROOT"}},
        "REQ_USERNAME": user,
        "REQ_PASSWORD": PASSWORD,
        "GRAFANA_URL": url,
    }
    return subprocess.run(
        [sys.executable, "-I", "-", *args],
        input=API_SCRIPT.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_alert_rules_gone_succeeds_only_when_every_rule_is_404(
    grafana: tuple[FakeGrafana, str],
) -> None:
    state, url = grafana
    done = _run(url, "alert-rules-gone", ",".join(UIDS))
    assert done.returncode == 0, done.stdout + done.stderr
    # 每條規則都問過：樣本數與還在的數量都印出來
    assert sum(1 for r in state.requests if "/alert-rules/" in r) == len(UIDS)
    assert f"{len(UIDS)}" in done.stdout

    state.rules = {"ci-runner-job-stuck"}
    waiting = _run(url, "alert-rules-gone", ",".join(UIDS))
    assert waiting.returncode == 1
    assert "ci-runner-job-stuck" in waiting.stdout


def test_alert_rules_gone_with_no_uid_is_an_error_not_a_pass(
    grafana: tuple[FakeGrafana, str],
) -> None:
    """兩邊都是空集合時差集也是空的，看起來像全部確認過了：沒給 uid 一律當錯誤。"""
    _, url = grafana
    result = _run(url, "alert-rules-gone")
    assert result.returncode == 2


def test_an_http_error_that_is_not_404_is_an_error_and_not_gone(
    grafana: tuple[FakeGrafana, str],
) -> None:
    state, url = grafana
    state.fail_auth = True
    result = _run(url, "alert-rules-gone", "x")
    assert result.returncode == 2
    assert "401" in result.stdout + result.stderr


def test_an_unreachable_grafana_is_an_error() -> None:
    result = _run("http://127.0.0.1:1", "alert-rules-gone", "x")
    assert result.returncode == 2


def test_the_credentials_are_sent_as_basic_auth_and_never_printed(
    grafana: tuple[FakeGrafana, str],
) -> None:
    state, url = grafana
    results = [
        _run(url, "alert-rules-gone", "x"),
        _run(url, "dashboard-gone", "ci-runner"),
        _run(url, "delete-empty-folder", "CI"),
    ]
    state.fail_auth = True
    results.append(_run(url, "alert-rules-gone", "x"))
    for result in results:
        assert PASSWORD not in result.stdout + result.stderr
        assert "Basic" not in result.stdout + result.stderr
    assert len(state.auth_seen) == 1
    (header,) = state.auth_seen
    import base64

    assert base64.b64decode(header.removeprefix("Basic ")).decode() == f"admin:{PASSWORD}"


def test_dashboard_gone(grafana: tuple[FakeGrafana, str]) -> None:
    state, url = grafana
    assert _run(url, "dashboard-gone", "ci-runner").returncode == 0
    state.dashboards = {"ci-runner"}
    assert _run(url, "dashboard-gone", "ci-runner").returncode == 1


def test_a_missing_folder_is_already_done(grafana: tuple[FakeGrafana, str]) -> None:
    state, url = grafana
    state.folders = [{"uid": "other", "title": "Other"}]
    result = _run(url, "delete-empty-folder", "CI")
    assert result.returncode == 0
    assert state.deleted == []


def test_an_empty_folder_is_deleted_by_the_uid_found_from_its_exact_title(
    grafana: tuple[FakeGrafana, str],
) -> None:
    state, url = grafana
    state.folders = [{"uid": "ci-ish", "title": "CI-old"}, {"uid": "abc", "title": "CI"}]
    result = _run(url, "delete-empty-folder", "CI")
    assert result.returncode == 0, result.stdout + result.stderr
    assert state.deleted == ["abc"]


@pytest.mark.parametrize(
    "field",
    ["search", "subfolders", "rule_objects", "library"],
)
def test_a_folder_that_still_holds_anything_is_kept(
    grafana: tuple[FakeGrafana, str], field: str
) -> None:
    state, url = grafana
    state.folders = [{"uid": "abc", "title": "CI"}]
    items = {
        "search": [{"uid": "d1", "title": "someone's dashboard", "type": "dash-db"}],
        "subfolders": [{"uid": "sub", "title": "nested"}],
        "rule_objects": [{"uid": "r1", "folderUID": "abc"}],
        "library": [{"uid": "l1", "name": "panel"}],
    }[field]
    setattr(state, field, items)
    result = _run(url, "delete-empty-folder", "CI")
    assert result.returncode == 3, result.stdout + result.stderr
    assert state.deleted == []
    assert result.stdout.strip(), "要印出裡面有什麼，警告才有用"


def test_only_an_actual_folder_deletion_reports_changed(grafana: tuple[FakeGrafana, str]) -> None:
    """changed_when reads the script's real output: "already gone" and "kept" are not changes.

    A kept item's name can end with "deleted", so the kept message must not count either.
    """
    delete = _named(REMOVE, "Delete the CI folder when it is empty")
    changed = jinja_env().compile_expression(delete["changed_when"])
    state, url = grafana

    def reported(result: subprocess.CompletedProcess[str]) -> bool:
        register = {"rc": result.returncode, "stdout": result.stdout}
        return bool(changed(**{delete["register"]: register}))

    state.folders = [{"uid": "other", "title": "Other"}]
    gone = _run(url, "delete-empty-folder", "CI")
    assert gone.returncode == 0 and not reported(gone), gone.stdout

    state.folders = [{"uid": "abc", "title": "CI"}]
    state.search = [{"uid": "d1", "title": "old board deleted", "type": "dash-db"}]
    kept = _run(url, "delete-empty-folder", "CI")
    assert kept.returncode == 3 and kept.stdout.strip().endswith("deleted"), kept.stdout
    assert not reported(kept)

    state.search = []
    done = _run(url, "delete-empty-folder", "CI")
    assert done.returncode == 0 and state.deleted == ["abc"]
    assert reported(done), done.stdout


def test_alert_rules_of_other_folders_do_not_keep_the_folder(
    grafana: tuple[FakeGrafana, str],
) -> None:
    state, url = grafana
    state.folders = [{"uid": "abc", "title": "CI"}]
    state.rule_objects = [{"uid": "r1", "folderUID": "someone-else"}]
    assert _run(url, "delete-empty-folder", "CI").returncode == 0
    assert state.deleted == ["abc"]


LISTS = [
    "/api/folders",
    "/api/folders?parentUid",
    "/api/search",
    "/api/v1/provisioning/alert-rules",
    "/api/library-elements",
]


@pytest.mark.parametrize("broken", ["missing", "wrong_shape"])
@pytest.mark.parametrize("path", LISTS)
def test_a_failed_listing_stops_the_folder_deletion(
    grafana: tuple[FakeGrafana, str], path: str, broken: str
) -> None:
    """清單查不到（404）或格式不對，不能當成「這類東西沒有」：資料夾可能不是空的，不刪。"""
    state, url = grafana
    state.folders = [{"uid": "abc", "title": "CI"}]
    getattr(state, broken).add(path)
    result = _run(url, "delete-empty-folder", "CI")
    assert result.returncode == 2, result.stdout + result.stderr
    assert state.deleted == []


def test_an_unknown_command_is_an_error(grafana: tuple[FakeGrafana, str]) -> None:
    _, url = grafana
    assert _run(url, "frobnicate").returncode == 2
    assert _run(url).returncode == 2
