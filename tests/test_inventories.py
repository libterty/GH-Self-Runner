"""inventory 範例、.gitignore 規則、group_vars 與 inventory 的分工。

實際的 hosts.yml 與 host_vars 不進版控（有主機位址與使用者名稱），只 commit 範例。
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import INVENTORIES, ROOT, environments, git, group_vars, load_yaml

# Ansible 會自動載入 host_vars/<主機> 加上這些副檔名（或同名目錄）
HOST_VARS_SUFFIXES = ("", ".yml", ".yaml", ".json")
EXPECTED_ENVIRONMENTS = {"local"}
# 文件用的保留位址（RFC 5737）：範例裡寫 IP 的話只能用這一段
DOCUMENTATION_NETWORK = ipaddress.ip_network("192.0.2.0/24")


def example_hosts(env: str) -> list[str]:
    """範例 inventory 裡的主機：一律放在 all.children.<環境>.hosts 底下。"""
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    return sorted(inventory["all"]["children"][env]["hosts"])


def host_vars_example(env: str, host: str) -> Path:
    return INVENTORIES / env / "host_vars" / f"{host}.example.yml"


def test_environments_match_the_allowed_list():
    assert set(environments()) == EXPECTED_ENVIRONMENTS
    # deploy_runner.yml 與 site.yml 的 preflight 只接受這份清單裡的環境
    assert set(group_vars("github_runner.yml")["github_runner_environments"]) == (
        EXPECTED_ENVIRONMENTS
    )


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_every_environment_has_example_inventory_and_host_vars_per_host(env):
    assert (INVENTORIES / env / "hosts.example.yml").is_file()
    hosts = example_hosts(env)
    assert hosts, f"{env} 的 hosts.example.yml 沒有任何主機"
    for host in hosts:
        assert host_vars_example(env, host).is_file(), f"{env}：缺 host_vars/{host}.example.yml"


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_example_addresses_are_not_real(env):
    hosts_text = (INVENTORIES / env / "hosts.example.yml").read_text(encoding="utf-8")
    addresses = re.findall(r"ansible_host:\s*(\S+)", hosts_text)
    assert addresses, f"{env} 的範例沒有 ansible_host"
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue  # 主機名稱（例如 OrbStack 的 orb）不是位址
        assert ip in DOCUMENTATION_NETWORK, f"{address} 不是文件用的保留位址"


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_example_filenames_are_not_loaded_as_real_host_vars(env):
    for host in example_hosts(env):
        example = host_vars_example(env, host)
        loaded_names = {f"{host}{suffix}" for suffix in HOST_VARS_SUFFIXES}
        assert example.name.endswith(".example.yml")
        assert example.name not in loaded_names, f"{example.name} 會被 Ansible 當成真的 host_vars"


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_inventory_all_vars_do_not_shadow_group_vars(env):
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    inventory_vars = set(inventory["all"].get("vars") or {})
    defaults = set()
    for path in (ROOT / "group_vars" / "all").glob("*.yml"):
        defaults |= set(load_yaml(path))
    assert defaults, "group_vars/all 沒有任何變數"
    # group_vars/all 的優先序高於 inventory 的 all.vars，寫在 all.vars 會被預設值蓋掉
    assert not inventory_vars & defaults


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_every_host_is_in_the_group_named_after_its_environment(env):
    """group_vars/<環境>.yml 只對這個 group 生效。

    範例的主機不在 group 裡，複製出去的 hosts.yml 也不會在。
    """
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    assert set(inventory["all"]) <= {"children"}, "主機不要直接放在 all.hosts，也不要用 all.vars"
    assert set(inventory["all"]["children"]) == {env}
    assert example_hosts(env)


def test_inventory_group_vars_are_one_file_per_environment_named_after_it():
    """inventory 的 group_vars 只能是 group_vars/<環境>.yml。

    group_vars/all.yml 的優先序比 playbook 旁的 group_vars/all/ 低，寫在那裡的值會被預設值蓋掉。
    """
    found = sorted(str(p.relative_to(INVENTORIES)) for p in INVENTORIES.glob("*/group_vars/*"))
    expected = sorted(f"{env}/group_vars/{env}.yml" for env in environments())
    print(f"inventory 的 group_vars {len(found)} 個：{found}")
    assert found == expected


@pytest.mark.parametrize("env", sorted(EXPECTED_ENVIRONMENTS))
def test_environment_group_vars_only_override_known_defaults(env):
    """覆寫的鍵都要是 group_vars/all/ 已有的變數：拼錯的鍵不會蓋掉任何東西，也不會報錯。"""
    overrides = load_yaml(INVENTORIES / env / "group_vars" / f"{env}.yml") or {}
    defaults = set()
    for path in (ROOT / "group_vars" / "all").glob("*.yml"):
        defaults |= set(load_yaml(path))
    print(f"{env} 覆寫 {len(overrides)} 個值")
    assert overrides
    assert set(overrides) <= defaults, set(overrides) - defaults
    text = (INVENTORIES / env / "group_vars" / f"{env}.yml").read_text(encoding="utf-8")
    assert "ansible_host" not in text and "ansible_user" not in text


# ---------------------------------------------------------------------------
# 真的 ansible-core：inventory 的 group_vars/<環境>.yml 蓋過 playbook 旁的 group_vars/all/
# ---------------------------------------------------------------------------

CORE_VERSION = re.search(
    r"^ANSIBLE_CORE_VERSION := (\S+)", (ROOT / "Makefile").read_text(encoding="utf-8"), re.M
)


def resolved_vars(env: str, names: list[str], tmp_path: Path) -> dict[str, Any]:
    """用範例 inventory 跑一次 ansible-playbook，回傳主機最後拿到的值。

    playbook 放在暫存目錄，旁邊的 group_vars 連到 repo 的 group_vars，跟 site.yml 的位置等價。
    只跑 debug（不連主機、不收集 facts）。
    """
    uvx = shutil.which("uvx")
    if uvx is None:
        if os.environ.get("CI"):
            pytest.fail("CI 上沒有 uvx，實際跑 ansible 的測試不能當成通過。", pytrace=False)
        pytest.skip("沒有 uvx，略過實際跑 ansible 的測試。")
    assert CORE_VERSION, "Makefile 找不到 ANSIBLE_CORE_VERSION"
    (tmp_path / "group_vars").symlink_to(ROOT / "group_vars")
    marker = "RESOLVED_VARS="
    play = [
        {
            "hosts": "all",
            "gather_facts": False,
            "tasks": [
                {
                    "ansible.builtin.debug": {
                        "msg": marker
                        + "{{ {"
                        + ", ".join(f"'{n}': {n}" for n in names)
                        + "} | to_json }}"
                    }
                }
            ],
        }
    ]
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump(play), encoding="utf-8")
    env_vars = {
        **os.environ,
        "ANSIBLE_CONFIG": str(tmp_path / "none.cfg"),
        "ANSIBLE_NOCOLOR": "1",
        "ANSIBLE_STDOUT_CALLBACK": "default",
    }
    result = subprocess.run(
        [
            uvx,
            "--from",
            f"ansible-core=={CORE_VERSION.group(1)}",
            "ansible-playbook",
            "--inventory",
            str(INVENTORIES / env / "hosts.example.yml"),
            str(playbook),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
        env=env_vars,
        cwd=tmp_path,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    lines = [line for line in output.splitlines() if marker in line]
    assert len(lines) == 1, output[-4000:]
    payload = lines[0].split(marker, 1)[1].rstrip('"').replace('\\"', '"')
    values = json.loads(payload)
    assert isinstance(values, dict)
    return values


def test_the_local_group_vars_win_over_the_playbook_defaults(tmp_path: Path):
    overrides = load_yaml(INVENTORIES / "local" / "group_vars" / "local.yml")
    names = sorted(overrides)
    defaults: dict[str, Any] = {}
    for path in (ROOT / "group_vars" / "all").glob("*.yml"):
        defaults.update(load_yaml(path))
    changed = [n for n in names if defaults[n] != overrides[n]]
    print(f"local 覆寫 {len(names)} 個值，其中 {len(changed)} 個跟預設值不同")
    assert changed, "沒有跟預設值不同的覆寫，這個測試分不出誰贏"
    resolved = resolved_vars("local", names, tmp_path)
    assert resolved == {n: overrides[n] for n in names}
    assert resolved["host_arch"] == "arm64"


def test_group_vars_main_has_the_planned_paths_and_owner():
    main = group_vars("main.yml")
    assert main["infra_deploy_dir"] == "/var/lib/gh-self-runner"
    assert main["infra_helm_path"] == "{{ infra_deploy_dir }}/bin/helm"
    assert main["infra_managed_by"] == "gh-self-runner"


def test_real_inventory_is_ignored_and_examples_are_tracked():
    checked = 0
    for env in environments():
        paths = [f"inventories/{env}/hosts.yml", f"inventories/{env}/ci-runner.vault"]
        paths += [f"inventories/{env}/host_vars/{h}.yml" for h in example_hosts(env)]
        for path in paths:
            assert git("check-ignore", "-q", path).returncode == 0, f"{path} 沒被 .gitignore 擋住"
            checked += 1
        examples = [f"inventories/{env}/hosts.example.yml"]
        examples += [f"inventories/{env}/host_vars/{h}.example.yml" for h in example_hosts(env)]
        for path in examples:
            assert git("check-ignore", "-q", path).returncode == 1, f"{path} 被 .gitignore 擋住"
            checked += 1
    tracked = git(
        "ls-files", "--cached", "--others", "--exclude-standard", "inventories"
    ).stdout.split()
    print(f"檢查了 {checked} 個路徑，git 追蹤 {len(tracked)} 個 inventory 檔案")
    assert checked >= 5
    assert tracked, "git 沒有追蹤任何 inventory 範例，檢查會變成空集合"
    # 加密檔也不進版控（repo 會公開）：追蹤的只能是範例與環境共用的 group_vars/<環境>.yml
    shared = {f"inventories/{env}/group_vars/{env}.yml" for env in environments()}
    assert all(t.endswith(".example.yml") or t in shared for t in tracked), tracked


# ---------------------------------------------------------------------------
# local 的資源：8 核、約 8 GiB 記憶體、磁碟剩約 17 GiB 的 OrbStack 機器
# ---------------------------------------------------------------------------

LOCAL_MEMORY_MIB = 8 * 1024
# 系統與 k3s 的預留（group_vars/local.yml 的分配）
LOCAL_SYSTEM_RESERVE_MIB = 1536
LOCAL_DISK_FREE_GB = 17


def _local_values() -> dict[str, Any]:
    """group_vars/all/ 的預設加上 local 的覆寫（跟 Ansible 一樣整個值取代，不合併 dict）。"""
    values: dict[str, Any] = {}
    for path in sorted((ROOT / "group_vars" / "all").glob("*.yml")):
        values.update(load_yaml(path))
    values.update(load_yaml(INVENTORIES / "local" / "group_vars" / "local.yml"))
    # 服務的 repo 清單只在（不進版控的）host_vars；這裡用範例檔的，等於操作員照範例填完的樣子
    values.update(
        load_yaml(INVENTORIES / "local" / "host_vars" / "gh-self-runner-local.example.yml")
    )
    return values


def _mib(quantity: str) -> int:
    assert quantity.endswith("Mi"), quantity
    return int(quantity.removesuffix("Mi"))


def test_the_local_pool_passes_the_quota_checks_of_validate_yml():
    """用 local 的值實際求值 validate.yml 的每一條 assert（repo、每個 repo 的上限、quota）。"""
    from helpers import jinja_env, tasks_in

    values = _local_values()
    env = jinja_env()
    checks = 0
    for task in tasks_in(ROOT / "roles" / "github_runner" / "tasks" / "validate.yml"):
        # 只有逐 repo 的那一條有 loop，loop 的是 github_runner_repos
        repos = values["github_runner_repos"] if "loop" in task else [None]
        contexts = [{**values, "item": repo} for repo in repos]
        for context in contexts:
            for expression in task["ansible.builtin.assert"]["that"]:
                assert env.compile_expression(expression)(**context), (task["name"], expression)
                checks += 1
    print(f"validate.yml 對 local 求值了 {checks} 條")
    assert checks >= 10
    assert values["github_runner_max_runners"] == 2
    assert values["github_runner_listener_settings"]["perRepoMax"] == 2


def test_the_local_quota_is_exactly_two_runners_plus_listener_and_probe():
    values = _local_values()
    runner = values["github_runner_pod_resources"]
    others = [values["github_runner_listener_resources"], values["github_runner_probe_resources"]]
    n = values["github_runner_max_runners"]

    def total(kind: str, key: str) -> int:
        return n * runner[kind][key] + sum(o[kind][key] for o in others)

    assert values["github_runner_quota_cpu_millicores"] == total("limits", "cpu_millicores")
    assert values["github_runner_quota_memory_mib"] == total("limits", "memory_mib")
    assert values["github_runner_quota_ephemeral_storage_requests_mib"] == total(
        "requests", "ephemeral_storage_mib"
    )
    assert values["github_runner_quota_ephemeral_storage_limits_mib"] == total(
        "limits", "ephemeral_storage_mib"
    )
    assert values["github_runner_quota_pods"] == n + 2


def test_the_local_listener_settings_only_change_the_capacity_minimum_and_the_repo_cap():
    """Ansible 不合併 dict：local 整份照抄，只改 capacityMin 與 perRepoMax，其他鍵跟預設一樣。"""
    default = group_vars("github_runner.yml")["github_runner_listener_settings"]
    local = load_yaml(INVENTORIES / "local" / "group_vars" / "local.yml")[
        "github_runner_listener_settings"
    ]
    assert set(local) == set(default)
    changed = {k for k in default if local[k] != default[k]}
    assert changed == {"capacityMin", "perRepoMax"}
    # 最小值低於硬上限，本機看得到名額隨節點使用率往上加
    assert local["capacityMin"] < _local_values()["github_runner_max_runners"]


def test_the_local_memory_requests_fit_and_limits_overcommit_little():
    """排程看 requests：觀測元件、runner、listener、探測的 requests 加系統預留要放得下。
    limits 可以小幅超賣（runner 平常用不到 limits），但不超過 1 GiB。"""
    values = _local_values()
    defaults = group_vars("github_runner.yml")
    runners = values["github_runner_max_runners"]
    pod = values.get("github_runner_pod_resources", defaults["github_runner_pod_resources"])
    listener = values.get(
        "github_runner_listener_resources", defaults["github_runner_listener_resources"]
    )
    probe = values.get("github_runner_probe_resources", defaults["github_runner_probe_resources"])
    lgtm = 0
    for name, resources in values["lgtm_resources"].items():
        assert resources["requests"] == resources["limits"], "觀測元件要是 Guaranteed"
        # grafana_sidecar 是每個 sidecar container 的值，Grafana 有 dashboard 與告警兩個
        copies = 2 if name == "grafana_sidecar" else 1
        lgtm += copies * _mib(resources["limits"]["memory"])
    requests = (
        lgtm
        + runners * pod["requests"]["memory_mib"]
        + listener["requests"]["memory_mib"]
        + probe["requests"]["memory_mib"]
        + LOCAL_SYSTEM_RESERVE_MIB
    )
    limits = lgtm + values["github_runner_quota_memory_mib"] + LOCAL_SYSTEM_RESERVE_MIB
    print(f"local 的記憶體：requests 加預留 {requests}Mi、limits 加預留 {limits}Mi")
    assert requests <= LOCAL_MEMORY_MIB
    assert limits <= LOCAL_MEMORY_MIB + 1024


def test_the_local_disk_minimum_covers_the_pvcs_and_fits_the_machine():
    values = _local_values()
    pvc_gb = sum(int(v.removesuffix("Gi")) for v in values["lgtm_disk"].values())
    assert values["lgtm_min_free_gb"] >= pvc_gb * 1.75  # 跟預設同一個算法
    assert values["lgtm_min_free_gb"] < LOCAL_DISK_FREE_GB


def test_the_local_lgtm_resources_have_every_key_of_the_defaults():
    """Ansible 不合併 dict：local 整份照抄，少一個鍵（例如 grafana_sidecar）模板就找不到值。"""
    default = group_vars("lgtm.yml")["lgtm_resources"]
    assert set(_local_values()["lgtm_resources"]) == set(default)
