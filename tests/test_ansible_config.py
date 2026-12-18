"""ansible.cfg、.ansible-lint 與 Makefile 裡 Ansible 工具的版本。"""

from __future__ import annotations

import configparser
import fnmatch
import re

from helpers import ROOT, load_yaml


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
        "roles/observability_fs/files/alerts/ci-runner.yaml",
        "bundle/images.yml",
        ".claude/skills/x/SKILL.md",
        ".rulesync/rules/overview.md",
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
