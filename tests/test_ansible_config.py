"""ansible.cfg, .ansible-lint, the preflight in site.yml, and the Ansible tool versions in the
Makefile."""

from __future__ import annotations

import configparser
import fnmatch
import posixpath
import re
from pathlib import Path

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
    assert not parser.has_option("defaults", "inventory"), (
        "deploys always need ENV=, no default inventory"
    )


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
            f"{path} is not excluded by .ansible-lint"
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
    """Every environment's example inventory must pass syntax-check, not just one of them."""
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = text[text.index("ansible-check:\n") :].split("\n\n", 1)[0]
    assert "$(INVENTORIES_DIR)/*/hosts.example.yml" in recipe
    assert "--syntax-check" in recipe
    assert "ansible-lint --profile production" in recipe


def test_site_preflight_asserts_inventory_before_any_change():
    plays = playbook_plays(ROOT / "site.yml")
    # preflight is always the first play; after it only import_playbook is allowed (order is in
    # test_playbooks.py)
    preflight, *rest = plays
    assert all("ansible.builtin.import_playbook" in play for play in rest)
    assert "tasks" not in preflight and "roles" not in preflight
    # Gather only the most basic facts: preflight checks the host architecture
    # (ansible_facts['architecture'])
    assert preflight["gather_facts"] is True
    assert preflight["gather_subset"] == ["!all"]
    tasks = list(flatten(preflight["pre_tasks"]))
    assert {module_of(t) for t in tasks} == {"ansible.builtin.include_role"}
    assert [t["ansible.builtin.include_role"] for t in tasks] == [
        {"name": "preflight"},
        {"name": "observability_fs", "tasks_from": "disk.yml", "apply": {"become": True}},
    ], "the inventory assert comes first, the data disk check after it"
    assert len(play_tasks(preflight)) == len(tasks)
    # The preflight role changes nothing: main.yml imports the environment checks first,
    # then only asserts
    role_tasks = list(flatten(load_yaml(PREFLIGHT)))
    assert role_tasks[0] == {
        "name": "Check that the inventory is a valid environment",
        "ansible.builtin.import_tasks": "environment.yml",
    }
    assert {module_of(t) for t in role_tasks[1:]} == {"ansible.builtin.assert"}
    # environment.yml: one read-only find on the control node, then only asserts
    environment = list(flatten(load_yaml(PREFLIGHT.parent / "environment.yml")))
    find, *asserts = environment
    assert module_of(find) == "ansible.builtin.find"
    assert find["delegate_to"] == "localhost" and find["become"] is False
    assert find["check_mode"] is False and find["run_once"] is True
    assert {module_of(t) for t in asserts} == {"ansible.builtin.assert"}


def _asserts(path: Path) -> list[dict]:
    return [t for t in flatten(load_yaml(path)) if module_of(t) == "ansible.builtin.assert"]


def test_preflight_asserts_cover_the_environment_and_required_values():
    tasks = _asserts(PREFLIGHT) + _asserts(PREFLIGHT.parent / "environment.yml")
    conditions = " ".join(" ".join(t["ansible.builtin.assert"]["that"]) for t in tasks)
    assert "github_runner_environments" not in conditions
    for key in (
        "playbook_dir | realpath",
        "is match('^[a-z][a-z0-9_]*$')",
        "is file",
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
    tasks = _asserts(PREFLIGHT)
    return all(
        env.from_string("{{ (" + condition + ") | bool }}").render(**variables) == "True"
        for task in tasks
        for condition in task["ansible.builtin.assert"]["that"]
    )


GOOD = {
    "inventory_dir": "/repo/inventories/local",
    "inventory_hostname": "gh-self-runner-local",
    "group_names": ["local"],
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
        # An x86_64 host sets amd64
        ({"host_arch": "amd64", "ansible_facts": {"architecture": "x86_64"}}, True),
        # Some systems report arm64 instead of aarch64
        ({"ansible_facts": {"architecture": "arm64"}}, True),
        # A value passed from the command line with -e is a string
        ({"lgtm_min_free_gb": "0"}, True),
        ({"lgtm_min_free_gb": 12.5}, True),
        # The environment checks (inventory path, name, group_vars, group) are in
        # environment.yml, run by a real ansible-core in test_preflight_environment.py
        # The configured architecture differs from the host's real one (for example a local override
        # was not loaded and host_arch stayed at the default amd64)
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
