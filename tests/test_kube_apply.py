"""roles/kube/tasks/apply.yml：每個呼叫端都用同一套變數與目錄，沒有 manifest 的內容混在一起。

呼叫端先 set_fact render 模板，再用 include_role 傳給這裡；寫到 infra_deploy_dir/manifests。
"""

from __future__ import annotations

from typing import Any

from helpers import (
    ROLES,
    argv_text,
    include_role_args,
    jinja_env,
    module_of,
    tasks_in,
    when_holds,
)

APPLY = ROLES / "kube" / "tasks" / "apply.yml"
Task = dict[str, Any]


def _tasks() -> list[Task]:
    return tasks_in(APPLY)


def _named(prefix: str) -> Task:
    matches = [t for t in _tasks() if t["name"].startswith(prefix)]
    assert len(matches) == 1, prefix
    return matches[0]


def test_apply_writes_the_manifest_under_infra_deploy_dir_then_applies_that_file() -> None:
    write = _named("Write the manifest file")
    apply_task = _named("Apply the manifest")
    assert module_of(write) == "ansible.builtin.copy"
    copy = write["ansible.builtin.copy"]
    assert copy["content"] == "{{ kube_manifest }}"
    assert copy["dest"] == "{{ infra_deploy_dir }}/manifests/{{ kube_manifest_name }}.yaml"
    # manifest 可能帶設定內容，只有 root 讀得到
    assert (copy["owner"], copy["group"], copy["mode"]) == ("root", "root", "0600")
    assert argv_text(apply_task) == (
        "k3s kubectl apply --filename "
        "{{ infra_deploy_dir }}/manifests/{{ kube_manifest_name }}.yaml"
    )


def test_apply_runs_and_reports_changed_only_when_kubectl_diff_finds_a_difference() -> None:
    """冪等靠 kubectl diff 判斷，不看 apply 的輸出。

    client-side apply 對 PV 的 claimRef、ValidatingAdmissionPolicy 這類會被 server 補預設值的物件，
    每次都印 configured，但套上去的結果完全一樣（第二次部署實際遇到過）。
    """
    names = [t["name"] for t in _tasks()]
    diff = _named("Compare with the cluster the manifest")
    apply_task = _named("Apply the manifest")
    assert names.index(diff["name"]) < names.index(apply_task["name"])
    # 從 stdin 比對這次 render 出來的內容：--check 時檔案沒寫，比對的也不會是舊檔
    assert argv_text(diff) == "k3s kubectl diff --filename -"
    assert diff["ansible.builtin.command"]["stdin"] == "{{ kube_manifest }}"
    assert diff["check_mode"] is False
    assert diff["changed_when"] is False
    # kubectl diff：0 沒有差異、1 有差異、大於 1 是錯誤
    failed = jinja_env().compile_expression(diff["failed_when"])
    outcomes = [
        failed(kube_diff={"rc": rc, "stderr": ""}, ansible_check_mode=False) for rc in (0, 1, 2)
    ]
    assert outcomes == [False, False, True]
    assert when_holds(apply_task, kube_cluster_reachable=True, kube_diff={"rc": 1})
    assert not when_holds(apply_task, kube_cluster_reachable=True, kube_diff={"rc": 0})
    assert apply_task["changed_when"] is True


def test_every_caller_passes_both_variables_and_renders_before_including() -> None:
    callers = []
    for path in sorted(ROLES.glob("*/tasks/*.yml")):
        for task in tasks_in(path):
            args = include_role_args(task)
            # detect.yml 不收參數，只回 kube_cluster_reachable
            if args and args["name"] == "kube" and args["tasks_from"] != "detect.yml":
                callers.append((path, task, args))
    print(f"呼叫 kube 套用 manifest 的 task：{len(callers)} 個")
    assert len(callers) >= 3, "至少觀測元件的 namespace、NetworkPolicy、dashboard 三個"
    for path, task, args in callers:
        assert args["tasks_from"] == "apply.yml", path
        assert set(task["vars"]) == {"kube_manifest_name", "kube_manifest"}, path
        # manifest 一定是 render 好的變數，不是 lookup（lookup 延遲求值，見 test_include_role.py）
        assert task["vars"]["kube_manifest"].startswith("{{ ")
        assert "lookup(" not in task["vars"]["kube_manifest"], path


def test_apply_is_skipped_by_ansible_in_check_mode_not_by_us() -> None:
    """command 在 --check 時預設跳過：dry-run 不會真的改叢集，這裡不需要也不該設 check_mode。"""
    apply_task = _named("Apply the manifest")
    assert "check_mode" not in apply_task


def test_a_dry_run_without_a_cluster_skips_the_diff_and_says_which_manifest() -> None:
    """乾淨主機的 --check：kubectl diff 一定失敗，跳過並警告；apply 的條件不能去讀跳過的結果。"""
    names = [t["name"] for t in _tasks()]
    detect = next(t for t in _tasks() if t.get("ansible.builtin.include_tasks") == "detect.yml")
    diff = _named("Compare with the cluster the manifest")
    warn = _named("Warn that the manifest was not compared")
    apply_task = _named("Apply the manifest")
    assert names.index(detect["name"]) < names.index(diff["name"])
    assert when_holds(diff, kube_cluster_reachable=True) is True
    assert when_holds(diff, kube_cluster_reachable=False) is False
    assert module_of(warn) == "ansible.builtin.debug"
    assert "[WARNING] --check" in warn["ansible.builtin.debug"]["msg"]
    assert "{{ kube_manifest_name }}" in warn["ansible.builtin.debug"]["msg"]
    assert when_holds(warn, kube_cluster_reachable=False) is True
    assert when_holds(warn, kube_cluster_reachable=True) is False
    skipped = {"skipped": True}
    assert when_holds(apply_task, kube_cluster_reachable=False, kube_diff=skipped) is False


NS_MISSING = 'Error from server (NotFound): namespaces "monitoring" not found'
CRD_MISSING = (
    'error: resource mapping not found for name: "x" namespace: "monitoring" from "STDIN": '
    'no matches for kind "Widget" in version "example.com/v1"\n'
    "ensure CRDs are installed first"
)


def test_a_dry_run_tolerates_only_a_namespace_or_crd_this_run_would_create() -> None:
    """已有叢集的 --check：新 namespace 或新 CRD 的 manifest 比對不到，要正式跑才建出來。

    kubectl diff 對還不存在的 namespace、還沒裝的 CRD 都回 rc 2。
    只放過 --check 的這兩種錯誤；正式跑、或其他錯誤照樣失敗。
    """
    diff = _named("Compare with the cluster the manifest")
    failed = jinja_env().compile_expression(diff["failed_when"])
    other = "error: error parsing STDIN: error converting YAML to JSON"
    for stderr in (NS_MISSING, CRD_MISSING):
        assert failed(kube_diff={"rc": 2, "stderr": stderr}, ansible_check_mode=True) is False
        assert failed(kube_diff={"rc": 2, "stderr": stderr}, ansible_check_mode=False) is True
    assert failed(kube_diff={"rc": 2, "stderr": other}, ansible_check_mode=True) is True


def test_a_dry_run_says_which_manifest_waits_for_its_namespace_or_crd() -> None:
    names = [t["name"] for t in _tasks()]
    diff = _named("Compare with the cluster the manifest")
    warn = _named("Warn that the manifest waits for")
    apply_task = _named("Apply the manifest")
    assert names.index(diff["name"]) < names.index(warn["name"]) < names.index(apply_task["name"])
    assert module_of(warn) == "ansible.builtin.debug"
    msg = warn["ansible.builtin.debug"]["msg"]
    assert "[WARNING] --check" in msg and "{{ kube_manifest_name }}" in msg
    reachable = {"kube_cluster_reachable": True}
    assert when_holds(warn, **reachable, kube_diff={"rc": 2, "stderr": NS_MISSING}) is True
    assert when_holds(warn, **reachable, kube_diff={"rc": 1, "stderr": ""}) is False
    assert when_holds(warn, kube_cluster_reachable=False, kube_diff={"skipped": True}) is False
