"""site.yml 的 preflight 量資料磁碟：跟 deploy_observability.yml 用同一份檢查、同一個門檻。

local-path 目錄所在的檔案系統放 Loki、Grafana 的 PVC 與 containerd 的映像，剩餘空間低於
lgtm_min_free_gb 就在動主機之前停下。
判斷本身（disk_check.py 的純函式）在 test_observability_fs.py 測。
"""

from __future__ import annotations

from helpers import ROLES, ROOT, group_vars, include_role_args, module_of, playbook_plays, tasks_in

DISK_TASKS = ROLES / "observability_fs" / "tasks" / "disk.yml"
AS_ROOT = {"name": "observability_fs", "tasks_from": "disk.yml", "apply": {"become": True}}


def test_site_runs_the_disk_check_as_root_in_the_preflight_play() -> None:
    # /var/lib/rancher/k3s 是 root 的 0700，一般使用者連 storage 存不存在都查不到。
    # deploy_observability.yml 整個 play 已經 become，只有 site.yml 的 preflight 要補
    preflight = playbook_plays(ROOT / "site.yml")[0]
    includes = [include_role_args(t) for t in preflight["pre_tasks"]]
    assert AS_ROOT in includes
    assert playbook_plays(ROOT / "deploy_observability.yml")[0]["become"] is True


def test_the_check_uses_the_observability_threshold_on_the_local_path_disk() -> None:
    tasks = tasks_in(DISK_TASKS)
    script = next(t for t in tasks if module_of(t) == "ansible.builtin.script")
    cmd = script["ansible.builtin.script"]["cmd"]
    assert "--min-free-gb {{ lgtm_min_free_gb | quote }}" in cmd
    assert "{{ lgtm_local_path_dir | quote }}" in cmd
    lgtm = group_vars("lgtm.yml")
    assert lgtm["lgtm_local_path_dir"] == "/var/lib/rancher/k3s/storage"
    assert lgtm["lgtm_min_free_gb"] > 0


def test_the_check_is_read_only_and_runs_in_a_dry_run_too() -> None:
    tasks = tasks_in(DISK_TASKS)
    script = next(t for t in tasks if module_of(t) == "ansible.builtin.script")
    assert script["changed_when"] is False
    assert script["check_mode"] is False
    assert {module_of(t) for t in tasks} == {
        "ansible.builtin.script",
        "ansible.builtin.set_fact",
        "ansible.builtin.fail",
    }


def test_there_is_only_one_disk_check_script() -> None:
    """不再有百分比的第二道檢查：門檻只有 lgtm_min_free_gb 一個。"""
    scripts = sorted(p.name for p in ROLES.glob("*/files/*disk*.py"))
    assert scripts == ["disk_check.py"]
    assert not (ROLES / "preflight" / "files").exists()
