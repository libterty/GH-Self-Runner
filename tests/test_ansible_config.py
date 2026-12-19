"""ansible.cfg、.ansible-lint、site.yml 的 preflight 與 Makefile 裡 Ansible 工具的版本。"""

from __future__ import annotations

import configparser
import fnmatch
import posixpath
import re

import pytest
from helpers import (
    ROOT,
    flatten,
    jinja_env,
    load_yaml,
    module_of,
    play_tasks,
    playbook_plays,
)

PREFLIGHT = ROOT / "roles" / "preflight" / "tasks" / "main.yml"


def test_ansible_cfg_has_no_default_inventory():
    parser = configparser.ConfigParser()
    parser.read(ROOT / "ansible.cfg", encoding="utf-8")
    assert parser.get("defaults", "roles_path") == "roles"
    assert not parser.has_option("defaults", "inventory"), "部署一律要 ENV=，不設預設 inventory"


def test_ansible_lint_excludes_role_files_and_generated_copies():
    config = load_yaml(ROOT / ".ansible-lint")
    assert config["profile"] == "production"
    assert config["offline"] is True
    excluded = config["exclude_paths"]
    for path in (
        "roles/github_runner/files/ci-runner-dashboard.json",
        "bundle/images.yml",
        ".claude/skills/x/SKILL.md",
        ".rulesync/rules/overview.md",
        ".agents/x",
    ):
        assert any(fnmatch.fnmatch(path, pattern.rstrip("/") + "/*") for pattern in excluded), (
            f"{path} 沒被 .ansible-lint 排除"
        )


def test_ansible_check_runs_last_in_check():
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    check_line = re.search(r"^check:(.*)$", text, re.MULTILINE).group(1).split()
    assert check_line[0] == "format-check"
    assert check_line[-1] == "ansible-check"


def test_ansible_tool_versions_are_pinned():
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "ANSIBLE_CORE_VERSION := 2.22.1" in text
    assert "ANSIBLE_LINT_VERSION := 26.11.1" in text


def test_ansible_check_syntax_checks_every_example_inventory():
    """每個環境的範例 inventory 都要過 syntax-check，不只其中一份。"""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = text[text.index("ansible-check:\n") :].split("\n\n", 1)[0]
    assert "$(INVENTORIES_DIR)/*/hosts.example.yml" in recipe
    assert "--syntax-check" in recipe
    assert "ansible-lint --profile production" in recipe


def test_site_preflight_asserts_inventory_before_any_change():
    plays = playbook_plays(ROOT / "site.yml")
    # preflight 一定是第一個 play；之後只能是 import_playbook（順序見 test_playbooks.py）
    preflight, *rest = plays
    assert all("ansible.builtin.import_playbook" in play for play in rest)
    assert "tasks" not in preflight and "roles" not in preflight
    # 只收集最基本的 facts：preflight 要核對主機的架構（ansible_facts['architecture']）
    assert preflight["gather_facts"] is True
    assert preflight["gather_subset"] == ["!all"]
    tasks = list(flatten(preflight["pre_tasks"]))
    assert {module_of(t) for t in tasks} == {"ansible.builtin.include_role"}
    assert [t["ansible.builtin.include_role"] for t in tasks] == [
        {"name": "preflight"},
        {"name": "observability_fs", "tasks_from": "disk.yml", "apply": {"become": True}},
    ], "inventory 的 assert 先，資料磁碟接在後面"
    assert len(play_tasks(preflight)) == len(tasks)
    # preflight role 裡只有 assert，不准做任何變更
    role_tasks = list(flatten(load_yaml(PREFLIGHT)))
    assert {module_of(t) for t in role_tasks} == {"ansible.builtin.assert"}


def test_preflight_asserts_cover_the_environment_and_required_values():
    tasks = list(flatten(load_yaml(PREFLIGHT)))
    conditions = " ".join(" ".join(t["ansible.builtin.assert"]["that"]) for t in tasks)
    for key in (
        "github_runner_environments",
        "group_names",
        "host_arch",
        "image_arch",
        "ansible_facts['architecture']",
        "lgtm_min_free_gb",
    ):
        assert key in conditions, key


def _preflight_holds(**variables) -> bool:
    env = jinja_env()
    env.filters["basename"] = posixpath.basename
    tasks = list(flatten(load_yaml(PREFLIGHT)))
    return all(
        env.from_string("{{ (" + condition + ") | bool }}").render(**variables) == "True"
        for task in tasks
        for condition in task["ansible.builtin.assert"]["that"]
    )


GOOD = {
    "inventory_dir": "/repo/inventories/local",
    "inventory_hostname": "gh-self-runner-local",
    "group_names": ["local"],
    "github_runner_environments": ["local"],
    "bundle_host_archs": ["amd64", "arm64"],
    "host_arch": "arm64",
    "image_arch": "amd64",
    "ansible_facts": {"architecture": "aarch64"},
    "lgtm_min_free_gb": 25,
}


@pytest.mark.parametrize(
    ("override", "ok"),
    [
        ({}, True),
        # x86_64 的主機設 amd64
        ({"host_arch": "amd64", "ansible_facts": {"architecture": "x86_64"}}, True),
        # 有些系統回報 arm64 而不是 aarch64
        ({"ansible_facts": {"architecture": "arm64"}}, True),
        # -e 從指令列傳進來的是字串
        ({"lgtm_min_free_gb": "0"}, True),
        ({"lgtm_min_free_gb": 12.5}, True),
        ({"inventory_dir": "/repo/inventories/other"}, False),
        # 主機沒放進環境的 group：group_vars/<環境>.yml 不會載入
        ({"group_names": []}, False),
        ({"group_names": ["other"]}, False),
        # 設定的架構跟主機實際的不符（例如 local 的覆寫沒載入，host_arch 停在預設的 amd64）
        ({"host_arch": "amd64"}, False),
        ({"host_arch": "arm64", "ansible_facts": {"architecture": "x86_64"}}, False),
        ({"ansible_facts": {"architecture": "riscv64"}}, False),
        ({"host_arch": "x86_64"}, False),
        ({"host_arch": "arm64", "bundle_host_archs": ["amd64"]}, False),
        ({"image_arch": "x86_64"}, False),
        ({"lgtm_min_free_gb": "-1"}, False),
        ({"lgtm_min_free_gb": "lots"}, False),
    ],
)
def test_preflight_stops_a_wrong_environment_or_value(override, ok):
    assert _preflight_holds(**{**GOOD, **override}) is ok
