"""k3s role：版本檢查與降版、檔案放哪裡、設定檔備份與 diff、Memory QoS。

模板與條件式只用到簡單的 Jinja，這裡直接用 jinja2 求值，不跑 Ansible。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from helpers import (
    GROUP_VARS,
    ROLES,
    ROOT,
    argv_text,
    dump,
    group_vars,
    jinja_env,
    module_of,
    playbook_tasks,
    render_string,
    tasks_in,
    when_holds,
)

K3S = ROLES / "k3s"
MAIN = K3S / "tasks" / "main.yml"
CHECK_VERSION = K3S / "tasks" / "check_version.yml"
DEPLOY_K3S = ROOT / "deploy_k3s.yml"
Task = dict[str, Any]


def named(tasks: list[Task], prefix: str) -> Task:
    matches = [t for t in tasks if t["name"].startswith(prefix)]
    assert len(matches) == 1, f"{prefix!r} 找到 {len(matches)} 個"
    return matches[0]


def names(tasks: list[Task]) -> list[str]:
    return [t["name"] for t in tasks]


# ---------------------------------------------------------------------------
# 版本檢查：只往上升，不降版
# ---------------------------------------------------------------------------


def _assert_task() -> Task:
    return named(tasks_in(CHECK_VERSION), "Stop when the installed k3s is newer")


def _version_ok(installed: str, target: str) -> bool:
    that = _assert_task()["ansible.builtin.assert"]["that"]
    env = jinja_env()
    return all(
        env.compile_expression(expr)(k3s_installed_version=installed, k3s_target_version=target)
        for expr in that
    )


def test_k3s_refuses_to_downgrade() -> None:
    """用 jinja 實際求值 assert 的條件：已裝的比目標新就不成立，沒裝時成立。"""
    cases = [
        ("1.36.9", "1.37.3", True),  # 升版
        ("1.37.3", "1.37.3", True),  # 同版
        ("", "1.37.3", True),  # 沒裝
        ("1.38.0", "1.37.3", False),  # 降版：minor
        ("1.37.4", "1.37.3", False),  # 降版：patch
        ("2.0.0", "1.37.3", False),  # 降版：major
    ]
    for installed, target, expected in cases:
        assert _version_ok(installed, target) is expected, (installed, target)
    assert len(cases) == 6


def test_the_downgrade_message_names_both_versions() -> None:
    message = _assert_task()["ansible.builtin.assert"]["fail_msg"]
    rendered = render_string(message, k3s_installed_version="1.38.0", k3s_target_version="1.37.3")
    assert "1.38.0" in rendered
    assert "1.37.3" in rendered
    assert "will not downgrade" in rendered


def test_the_target_and_installed_versions_are_plain_numbers() -> None:
    record = named(tasks_in(CHECK_VERSION), "Record the installed and the target")[
        "ansible.builtin.set_fact"
    ]
    out = "k3s version v1.37.3+k3s1 (a1b2c3d4)\ngo version go1.25.1\n"
    installed = render_string(
        record["k3s_installed_version"],
        k3s_binary={"stat": {"exists": True}},
        k3s_version_out={"stdout": out},
    ).strip()
    target = render_string(record["k3s_target_version"], k3s_version="v1.37.3+k3s1").strip()
    assert (installed, target) == ("1.37.3", "1.37.3")
    absent = render_string(
        record["k3s_installed_version"],
        k3s_binary={"stat": {"exists": False}},
        k3s_version_out={"skipped": True},
    ).strip()
    assert absent == ""


def test_an_installed_k3s_whose_version_cannot_be_read_stops_the_run() -> None:
    """讀不到版本就不能當成沒裝：否則降版檢查會悄悄放行。"""
    stop = named(tasks_in(CHECK_VERSION), "Stop when the installed k3s version cannot be read")
    assert module_of(stop) == "ansible.builtin.assert"
    that = stop["ansible.builtin.assert"]["that"]
    env = jinja_env()

    def holds(exists: bool, installed: str) -> bool:
        return all(
            env.compile_expression(expr)(
                k3s_binary={"stat": {"exists": exists}}, k3s_installed_version=installed
            )
            for expr in that
        )

    assert holds(True, "1.37.3")
    assert holds(False, "")
    assert not holds(True, "")


def test_k3s_version_check_runs_before_install_sh_and_in_check_mode() -> None:
    main = tasks_in(MAIN)
    include = named(main, "Check the installed k3s version")
    assert "check_version.yml" in dump(include)
    # 第一個 task：連 binary 都還沒複製，否則讀到的會是剛複製進去的新版本
    assert main[0] is include
    assert "when" not in include
    install = named(main, "Install k3s as a systemd service")
    assert names(main).index(include["name"]) < names(main).index(install["name"])

    sub = tasks_in(CHECK_VERSION)
    reading = {"ansible.builtin.stat", "ansible.builtin.command"}
    commands = [t for t in sub if module_of(t) in reading]
    assert len(commands) == 2
    for task in commands:
        # --check 時也要真的讀：dry-run 不能放行一個會降版的部署
        assert task["check_mode"] is False, task["name"]
        assert task["changed_when"] is False, task["name"]
    # 讀版本的 command 只在 binary 存在時跑
    read = named(sub, "Read the installed k3s version")
    assert when_holds(read, k3s_binary={"stat": {"exists": True}})
    assert not when_holds(read, k3s_binary={"stat": {"exists": False}})


def test_k3s_is_unconditional_in_deploy_k3s() -> None:
    uses = [
        t
        for t in playbook_tasks(DEPLOY_K3S)
        if t.get("ansible.builtin.include_role", {}).get("name") == "k3s"
    ]
    assert len(uses) == 1
    assert "when" not in uses[0]
    assert "tasks_from" not in uses[0]["ansible.builtin.include_role"]


# ---------------------------------------------------------------------------
# 檔案放在 infra_deploy_dir
# ---------------------------------------------------------------------------


def test_k3s_files_live_under_infra_deploy_dir() -> None:
    main = tasks_in(MAIN)
    script = named(main, "Copy the k3s install script")["ansible.builtin.copy"]
    assert script["dest"] == "{{ infra_deploy_dir }}/k3s-install.sh"
    install = named(main, "Install k3s as a systemd service")["ansible.builtin.command"]
    assert install["argv"] == ["{{ infra_deploy_dir }}/k3s-install.sh"]

    backup = tasks_in(K3S / "tasks" / "backup_config.yml")
    rendered = named(backup, "Render the new content aside")["ansible.builtin.template"]
    assert rendered["dest"].startswith("{{ infra_deploy_dir }}/manifests/")
    diff = named(backup, "Diff the current file against the new one")
    assert "{{ infra_deploy_dir }}/manifests/" in argv_text(diff)


# ---------------------------------------------------------------------------
# 設定檔：備份與 diff
# ---------------------------------------------------------------------------


def test_k3s_files_are_backed_up_and_diffed_before_being_overwritten() -> None:
    tasks = tasks_in(MAIN)
    includes = [t for t in tasks if "backup_config.yml" in dump(t) and "memory-qos" not in dump(t)]
    assert len(includes) == 1
    write = named(tasks, "Write the k3s config")
    assert names(tasks).index(includes[0]["name"]) < names(tasks).index(write["name"])
    loop = json.dumps(includes[0]["loop"])
    assert "/etc/rancher/k3s/config.yaml" in loop
    assert "traefik-config.yaml" in loop
    assert "not ansible_check_mode" in str(includes[0]["when"])

    sub = tasks_in(K3S / "tasks" / "backup_config.yml")
    texts = [dump(t) for t in sub]
    diff_at = next(i for i, _ in enumerate(texts) if "diff" in argv_text(sub[i]))
    backup_at = next(i for i, t in enumerate(texts) if ".bak-" in t)
    assert diff_at < backup_at
    backup = sub[backup_at]["ansible.builtin.copy"]
    assert backup["remote_src"] is True
    assert backup["dest"].endswith(".bak-{{ ansible_date_time.iso8601_basic_short }}")
    assert backup["mode"] == "0600"
    # 只有內容真的不同（diff 結束碼 1）才備份
    assert when_holds(sub[backup_at], k3s_config_diff={"rc": 1})
    assert not when_holds(sub[backup_at], k3s_config_diff={"rc": 0})


def test_the_diff_shown_to_the_operator_hides_secret_values() -> None:
    show = next(
        t
        for t in tasks_in(K3S / "tasks" / "backup_config.yml")
        if module_of(t) == "ansible.builtin.debug"
    )
    lines = [
        "--- old",
        "+++ new",
        "-token: abc123",
        "+token: def456",
        "-agent-token: zzz",
        '+cluster-secret = "s3cr3t"',
        "-cluster-cidr: 10.0.0.0/16",
        "+cluster-cidr: 10.42.0.0/16",
    ]
    msg = render_string(
        show["ansible.builtin.debug"]["msg"],
        k3s_config_diff={"stdout_lines": lines},
        k3s_config_file={"dest": "/etc/rancher/k3s/config.yaml"},
        ansible_date_time={"iso8601_basic_short": "20261205T100000"},
    )
    for secret in ("abc123", "def456", "zzz", "s3cr3t"):
        assert secret not in msg
    assert "cluster-cidr: 10.42.0.0/16" in msg  # 其他行照常顯示


# ---------------------------------------------------------------------------
# 版本與變數
# ---------------------------------------------------------------------------


def test_versions_are_exact() -> None:
    import re

    versions = group_vars("versions.yml")
    for key in ("k3s_version", "helm_version"):
        assert re.fullmatch(r"v\d+\.\d+\.\d+(\+k3s\d+)?", versions[key]), key


def test_the_k3s_templates_only_use_variables_that_group_vars_define() -> None:
    """模板用到的變數都要在 group_vars 找得到：少一個，部署時才會在主機上出錯。"""
    variables: dict[str, Any] = {}
    for path in sorted(GROUP_VARS.glob("*.yml")):
        variables.update(group_vars(path.name))
    for template in sorted((K3S / "templates").iterdir()):
        rendered = render_string(template.read_text(encoding="utf-8"), **variables)
        assert rendered.strip(), template.name


@pytest.mark.parametrize("handler", ["Restart k3s"])
def test_the_restart_handler_exists(handler: str) -> None:
    assert names(tasks_in(K3S / "handlers" / "main.yml")) == [handler]


# ---------------------------------------------------------------------------
# 乾淨主機上的 --check：k3s.service 還不存在，不能去重啟或啟動它
# ---------------------------------------------------------------------------


def test_the_service_unit_is_looked_at_before_install_and_in_check_mode() -> None:
    main = tasks_in(MAIN)
    look = named(main, "Look at the k3s service unit")
    assert module_of(look) == "ansible.builtin.stat"
    assert look["ansible.builtin.stat"]["path"] == "/etc/systemd/system/k3s.service"
    assert look["register"] == "k3s_service_unit"
    # 要在 install.sh 之前讀：裝完再讀就分不出「本來就有」還是「這次才裝」
    assert look["check_mode"] is False
    install = named(main, "Install k3s as a systemd service")
    assert names(main).index(look["name"]) < names(main).index(install["name"])


@pytest.mark.parametrize(
    ("check_mode", "unit_exists", "runs"),
    [
        (False, False, True),  # 真的部署：install.sh 剛裝好 service，一定要啟動
        (False, True, True),
        (True, True, True),  # --check 而且 service 已在：照常回報
        (True, False, False),  # 乾淨主機的 --check：service 根本不存在
    ],
)
def test_restart_and_start_skip_a_missing_service_only_in_check_mode(
    check_mode: bool, unit_exists: bool, runs: bool
) -> None:
    facts = {
        "ansible_check_mode": check_mode,
        "k3s_service_unit": {"stat": {"exists": unit_exists}},
    }
    handler = tasks_in(K3S / "handlers" / "main.yml")[0]
    start = named(tasks_in(MAIN), "Start k3s and enable it at boot")
    for task in (handler, start):
        assert when_holds(task, **facts) is runs, (task["name"], facts)


def test_check_mode_on_a_fresh_host_says_the_cluster_steps_are_not_verified() -> None:
    warn = named(tasks_in(MAIN), "Warn that k3s is not installed yet")
    assert module_of(warn) == "ansible.builtin.debug"
    assert "[WARNING]" in warn["ansible.builtin.debug"]["msg"]

    def shown(check_mode: bool, unit_exists: bool) -> bool:
        unit = {"stat": {"exists": unit_exists}}
        return when_holds(warn, ansible_check_mode=check_mode, k3s_service_unit=unit)

    assert shown(True, False)
    assert not shown(True, True)
    assert not shown(False, False)


# ---------------------------------------------------------------------------
# Memory QoS：kubelet drop-in 設定檔（k3s 的 config-dir）
# ---------------------------------------------------------------------------

QOS_DIR = "/var/lib/rancher/k3s/agent/etc/kubelet.conf.d"
QOS_FILE = f"{QOS_DIR}/20-memory-qos.conf"


def _qos_vars(**override: Any) -> dict[str, Any]:
    variables: dict[str, Any] = {}
    for path in sorted(GROUP_VARS.glob("*.yml")):
        variables.update(group_vars(path.name))
    variables.update(override)
    return variables


def _qos_doc(**override: Any) -> dict[str, Any]:
    import yaml

    text = render_string(
        (K3S / "templates" / "kubelet-memory-qos.conf.j2").read_text(encoding="utf-8"),
        **_qos_vars(**override),
    )
    doc = yaml.safe_load(text)
    assert isinstance(doc, dict)
    return doc


def test_memory_qos_variables_default_to_throttling_without_reservation() -> None:
    variables = _qos_vars()
    assert variables["k3s_memory_qos_enabled"] is True
    assert variables["k3s_memory_throttling_factor"] == 0.9
    # 1.37 只有 None 與 TieredReservation；None 不鎖記憶體（不寫 memory.min／memory.low）
    assert variables["k3s_memory_reservation_policy"] == "None"


def test_the_kubelet_drop_in_has_the_right_fields_and_types() -> None:
    doc = _qos_doc()
    assert doc["apiVersion"] == "kubelet.config.k8s.io/v1beta1"
    assert doc["kind"] == "KubeletConfiguration"
    factor = doc["memoryThrottlingFactor"]
    assert isinstance(factor, float)  # *float64，不能是字串
    assert factor == 0.9
    policy = doc["memoryReservationPolicy"]
    assert policy == "None"
    assert isinstance(policy, str)  # YAML 的 None 不是 null：要是字串 "None"
    assert set(doc) == {"apiVersion", "kind", "memoryThrottlingFactor", "memoryReservationPolicy"}


def test_the_kubelet_drop_in_follows_the_variables() -> None:
    doc = _qos_doc(
        k3s_memory_throttling_factor=0.8, k3s_memory_reservation_policy="TieredReservation"
    )
    assert doc["memoryThrottlingFactor"] == 0.8
    assert doc["memoryReservationPolicy"] == "TieredReservation"


def _qos_tasks() -> tuple[Task, Task, Task]:
    main = tasks_in(MAIN)
    return (
        named(main, "Write the kubelet Memory QoS drop-in"),
        named(main, "Back up the kubelet Memory QoS drop-in before removing it"),
        named(main, "Remove the kubelet Memory QoS drop-in"),
    )


def test_the_drop_in_is_written_only_when_memory_qos_is_enabled() -> None:
    write, _, remove = _qos_tasks()
    assert module_of(write) == "ansible.builtin.template"
    args = write["ansible.builtin.template"]
    assert args["src"] == "kubelet-memory-qos.conf.j2"
    assert args["dest"] == QOS_FILE
    assert args["mode"] == "0600"
    assert when_holds(write, k3s_memory_qos_enabled=True)
    assert not when_holds(write, k3s_memory_qos_enabled=False)
    assert remove["ansible.builtin.file"]["path"] == QOS_FILE
    assert remove["ansible.builtin.file"]["state"] == "absent"
    assert when_holds(remove, k3s_memory_qos_enabled=False)
    assert not when_holds(remove, k3s_memory_qos_enabled=True)


def test_writing_and_removing_the_drop_in_restart_k3s() -> None:
    write, _, remove = _qos_tasks()
    for task in (write, remove):
        assert task["notify"] == "Restart k3s" or "Restart k3s" in task["notify"], task["name"]


def test_the_drop_in_is_backed_up_and_diffed_before_it_is_overwritten() -> None:
    main = tasks_in(MAIN)
    write, backup, remove = _qos_tasks()
    includes = [t for t in main if "backup_config.yml" in dump(t) and QOS_FILE in dump(t)]
    assert len(includes) == 1
    include = includes[0]
    assert "kubelet-memory-qos.conf.j2" in dump(include)
    assert "not ansible_check_mode" in str(include["when"])
    assert when_holds(include, k3s_memory_qos_enabled=True, ansible_check_mode=False)
    assert not when_holds(include, k3s_memory_qos_enabled=False, ansible_check_mode=False)
    order = names(main)
    assert order.index(include["name"]) < order.index(write["name"])
    # 關掉時：刪除之前先備份成 .bak-<時間>，備份檔的副檔名不是 .conf，kubelet 不會讀
    assert module_of(backup) == "ansible.builtin.copy"
    copy = backup["ansible.builtin.copy"]
    assert copy["src"] == QOS_FILE
    assert copy["dest"] == f"{QOS_FILE}.bak-{{{{ ansible_date_time.iso8601_basic_short }}}}"
    assert copy["remote_src"] is True
    assert order.index(backup["name"]) < order.index(remove["name"])


def test_the_drop_in_directory_exists_before_the_drop_in_is_written() -> None:
    main = tasks_in(MAIN)
    directories = named(main, "Create the k3s directories on the host")
    assert QOS_DIR in directories["loop"]


def test_the_kubelet_is_not_pointed_at_the_drop_in_through_kubelet_arg() -> None:
    """k3s 自己用 config-dir 讀 kubelet.conf.d；config.yaml 不用再加 kubelet-arg。"""
    config = render_string(
        (K3S / "templates" / "config.yaml.j2").read_text(encoding="utf-8"), **_qos_vars()
    )
    assert "kubelet-arg" not in config


@pytest.mark.parametrize(
    ("factor", "policy", "allowed"),
    [
        (0.9, "None", True),
        (0.5, "TieredReservation", True),
        (0, "None", False),
        (1, "None", False),
        (1.5, "None", False),
        (0.9, "Soft", False),
    ],
)
def test_bad_memory_qos_settings_stop_before_the_drop_in_is_written(
    factor: float, policy: str, allowed: bool
) -> None:
    """填錯 factor 或 policy 會讓 kubelet 起不來、整台 k3s 掛掉，所以寫 drop-in 之前先擋。"""
    tasks = tasks_in(MAIN)
    check = named(tasks, "Check the Memory QoS settings before writing them")
    assert names(tasks).index(check["name"]) < names(tasks).index(
        "Write the kubelet Memory QoS drop-in"
    )
    env = jinja_env()
    variables = {
        "k3s_memory_throttling_factor": factor,
        "k3s_memory_reservation_policy": policy,
    }
    held = all(
        bool(env.compile_expression(c)(**variables))
        for c in check["ansible.builtin.assert"]["that"]
    )
    assert held is allowed


def test_waiting_for_the_node_retries_until_it_registers() -> None:
    """全新安裝時 node 還沒註冊，kubectl wait 會立刻失敗（no matching resources found），要重試。"""
    wait = next(
        t
        for t in tasks_in(ROLES / "k3s" / "tasks" / "main.yml")
        if t.get("name") == "Wait until the node is Ready"
    )
    assert wait["until"] == "k3s_node_ready.rc == 0"
    assert wait["register"] == "k3s_node_ready"
    assert int(wait["retries"]) * int(wait["delay"]) >= 300
