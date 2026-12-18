"""deploy_observability.yml 的前置條件：單獨跑時順序錯了要停下來，不會裝到一半。

唯讀地確認 k3s Ready、infra 的 helm 在、infra_deploy_dir 底下的 manifests 與 charts 目錄在
（這些都是 deploy_k3s.yml 留下的）。--check 時讀不到只警告：dry-run 沒有真的裝，
目錄本來就可能還不存在。
安裝的意圖：先匯入 lgtm_images，再無條件裝 Loki、Grafana、Alloy（observability_fs）。
"""

from __future__ import annotations

from typing import Any

import pytest
from helpers import (
    ROOT,
    include_role_args,
    jinja_env,
    module_of,
    playbook_plays,
    render_string,
    when_holds,
)

DEPLOY_OBSERVABILITY = ROOT / "deploy_observability.yml"
Task = dict[str, Any]


def _play() -> dict[str, Any]:
    plays = playbook_plays(DEPLOY_OBSERVABILITY)
    assert len(plays) == 1
    return plays[0]


def _pre() -> list[Task]:
    return _play()["pre_tasks"]


def _named(prefix: str) -> Task:
    matches = [t for t in _pre() if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} 找到 {len(matches)} 個"
    return matches[0]


def test_deploy_observability_runs_as_root_on_every_host() -> None:
    play = _play()
    assert play["hosts"] == "all"
    assert play["become"] is True


def test_deploy_observability_pre_tasks_are_read_only_and_run_in_a_dry_run_too() -> None:
    read_modules = {"ansible.builtin.command", "ansible.builtin.stat"}
    reads = [t for t in _pre() if module_of(t) in read_modules]
    assert len(reads) == 3  # k3s Ready、helm、兩個目錄
    for task in reads:
        assert task["check_mode"] is False, task["name"]
        if module_of(task) == "ansible.builtin.command":
            assert task["changed_when"] is False, task["name"]
            argv = task["ansible.builtin.command"]["argv"]
            assert argv[:3] == ["k3s", "kubectl", "wait"], "只能是唯讀的 wait 或 get"
    # pre_tasks 沒有任何會改主機的 module
    assert {module_of(t) for t in _pre()} <= {
        "ansible.builtin.command",
        "ansible.builtin.stat",
        "ansible.builtin.set_fact",
        "ansible.builtin.assert",
        "ansible.builtin.debug",
    }


def test_deploy_observability_checks_k3s_helm_and_the_two_directories() -> None:
    ready = _named("Check that k3s is Ready")
    argv = ready["ansible.builtin.command"]["argv"]
    assert "--for=condition=Ready" in argv and "node" in argv
    helm = _named("Look at the helm of GH-Self-Runner")
    assert helm["ansible.builtin.stat"]["path"] == "{{ infra_helm_path }}"
    dirs = _named("Look at the directories")
    assert dirs["loop"] == ["{{ infra_deploy_dir }}/manifests", "{{ infra_deploy_dir }}/charts"]
    assert dirs["ansible.builtin.stat"]["path"] == "{{ item }}"


def _stat(exists: bool = True, **extra: Any) -> dict[str, Any]:
    kinds = {"isreg": True, "isdir": True} if exists else {}
    return {"stat": {"exists": exists, **kinds, **extra}}


def _ready(
    rc: int = 0, helm: dict[str, Any] | None = None, dirs: list[dict[str, Any]] | None = None
) -> bool:
    task = _named("Work out whether deploy_k3s.yml")
    variables = {
        "deploy_observability_k3s_ready": {"rc": rc},
        "deploy_observability_helm": helm or _stat(),
        "deploy_observability_dirs": {"results": dirs if dirs is not None else [_stat(), _stat()]},
    }
    (value,) = task["ansible.builtin.set_fact"].values()
    return render_string(value, **variables).strip() == "True"


def test_deploy_observability_precondition_checks_manifests_and_charts_directories() -> None:
    assert _ready() is True
    assert _ready(rc=1) is False  # k3s 沒起來（或根本沒裝）
    assert _ready(helm=_stat(exists=False)) is False  # helm 還沒複製
    assert _ready(helm=_stat(isreg=False)) is False
    assert _ready(dirs=[_stat(exists=False), _stat()]) is False  # manifests 沒建
    assert _ready(dirs=[_stat(), _stat(exists=False)]) is False  # charts 沒建
    assert _ready(dirs=[_stat(), _stat(isdir=False)]) is False  # 是檔案不是目錄


@pytest.mark.parametrize("ready", [True, False])
def test_deploy_observability_stops_for_real_runs_and_only_warns_in_check_mode(ready: bool) -> None:
    stop = _named("Stop when deploy_k3s.yml")
    warn = _named("Warn that deploy_k3s.yml")
    assert module_of(stop) == "ansible.builtin.assert"
    assert module_of(warn) == "ansible.builtin.debug"
    env = jinja_env()
    # 真的跑：assert 要執行；它的條件就是 ready
    assert when_holds(stop, ansible_check_mode=False)
    holds = all(
        env.compile_expression(expr)(deploy_observability_ready=ready)
        for expr in stop["ansible.builtin.assert"]["that"]
    )
    assert holds is ready
    # --check：assert 不執行，沒準備好時改成警告，準備好時什麼都不說
    assert not when_holds(stop, ansible_check_mode=True)
    assert when_holds(warn, ansible_check_mode=True, deploy_observability_ready=False)
    assert not when_holds(warn, ansible_check_mode=True, deploy_observability_ready=True)
    assert not when_holds(warn, ansible_check_mode=False, deploy_observability_ready=False)


def test_deploy_observability_tells_the_admin_to_run_deploy_k3s_first() -> None:
    stop = _named("Stop when deploy_k3s.yml")
    assert "deploy_k3s.yml" in stop["ansible.builtin.assert"]["fail_msg"]
    warn = _named("Warn that deploy_k3s.yml")
    assert "deploy_k3s.yml" in warn["ansible.builtin.debug"]["msg"]


def test_deploy_observability_prechecks_come_before_any_role() -> None:
    play = _play()
    roles = [include_role_args(t)["name"] for t in play["tasks"]]
    assert roles == ["airgap_images", "observability_fs"]
    names = [t["name"] for t in _pre()]
    # 先讀、再判斷、最後停或警告
    reads = ("Check that k3s", "Look at the helm", "Look at the directories")
    read = max(names.index(_named(p)["name"]) for p in reads)
    decide = names.index(_named("Work out whether deploy_k3s.yml")["name"])
    stop = names.index(_named("Stop when deploy_k3s.yml")["name"])
    warn = names.index(_named("Warn that deploy_k3s.yml")["name"])
    assert read < decide < min(stop, warn)


def _roles() -> list[Task]:
    return [t for t in _play()["tasks"] if include_role_args(t)]


def test_the_observability_stack_installs_unconditionally() -> None:
    tasks = _roles()
    (lgtm,) = [t for t in tasks if include_role_args(t)["name"] == "observability_fs"]
    # 沒有任何條件：安裝與否不取決於誰擁有，每次跑都收斂到 group_vars 釘的版本
    assert "when" not in lgtm
    assert include_role_args(lgtm) == {"name": "observability_fs"}
    # 這支 playbook 沒有 claim 與狀態的判斷
    text = DEPLOY_OBSERVABILITY.read_text(encoding="utf-8")
    assert "shared_state" not in text


def test_deploy_observability_imports_the_lgtm_images_right_before_installing_them() -> None:
    tasks = _roles()
    names = [include_role_args(t)["name"] for t in tasks]
    index = names.index("observability_fs")
    airgap = tasks[index - 1]
    assert include_role_args(airgap)["name"] == "airgap_images"
    # 只匯入自己的那份清單；chart 的 SHA256SUMS 核對（observability_fs 的 chart.yml）
    # 要用這次匯入讀進來的 airgap_images_sums，所以一定是緊接在前面的那一個
    assert airgap["vars"] == {"airgap_images_list": "{{ lgtm_images }}"}
    assert "when" not in airgap
