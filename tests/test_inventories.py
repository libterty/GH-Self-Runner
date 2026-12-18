"""inventory 範例、.gitignore 規則、group_vars 與 inventory 的分工。

實際的 hosts.yml 與 host_vars 不進版控（有主機位址與使用者名稱），只 commit 範例。
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest
from helpers import INVENTORIES, ROOT, environments, git, group_vars, load_yaml

# Ansible 會自動載入 host_vars/<主機> 加上這些副檔名（或同名目錄）
HOST_VARS_SUFFIXES = ("", ".yml", ".yaml", ".json")
EXPECTED_ENVIRONMENTS = {"local"}
# 文件用的保留位址（RFC 5737）：範例裡寫 IP 的話只能用這一段
DOCUMENTATION_NETWORK = ipaddress.ip_network("192.0.2.0/24")


def example_hosts(env: str) -> list[str]:
    inventory = load_yaml(INVENTORIES / env / "hosts.example.yml")
    return sorted(inventory["all"]["hosts"])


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


def test_no_group_vars_directory_under_inventories():
    found = sorted(str(p.relative_to(ROOT)) for p in INVENTORIES.glob("*/group_vars"))
    assert found == []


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
    # 加密檔也不進版控（repo 會公開）：追蹤的只能是範例
    assert all(t.endswith(".example.yml") for t in tracked), tracked
