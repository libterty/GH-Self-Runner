"""repo 慣例骨架：.gitignore、skill 清單、rulesync 產出、overview 必備章節。"""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest
from helpers import ROOT

EXCLUDED_SKILLS = {"logging-standards", "python-fastapi-development", "design-pattern-selection"}
REQUIRED_SKILLS = {
    "adr-madr",
    "align-spec",
    "change-summary",
    "code-quality-standards",
    "conventional-commits",
    "create-prd",
    "development-workflow",
    "file-naming-conventions",
    "generate-pr-message",
    "handoff",
    "mermaid-and-timestamp-standards",
    "performance-engineering",
    "prd-to-spec",
    "report",
    "runbook",
    "security-hints",
    "software-engineering-principles",
    "writing-agent-instructions",
    "zh-tw-natural-writing",
}


def skill_names(root: Path) -> set[str]:
    return {p.name for p in root.iterdir() if p.is_dir()}


def is_ignored(path: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "-q", path], cwd=ROOT, capture_output=True, check=False
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        "bundle/images.tar",
        "bundle/SHA256SUMS",
        "company-ca.key",
        "inventories/local/ca.pem",
        "inventories/local/hosts.yml",
        "inventories/local/host_vars/gh-self-runner-local.yml",
        "inventories/local/ci-runner.vault",
        "inventories/local/.ci-runner.vault.abc123",
        "__pycache__/x.pyc",
        ".venv/bin/python",
        ".env",
        "tmp/handoff.md",
        "node_modules/x/index.js",
        ".claude/worktrees/a/file",
        "docs/plans/x.md",
        "docs/reports/x.md",
    ],
)
def test_gitignore_blocks_secrets_and_generated_files(path):
    assert is_ignored(path), f"{path} 沒被 .gitignore 擋住"


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        "inventories/local/hosts.example.yml",
        "inventories/local/host_vars/gh-self-runner-local.example.yml",
    ],
)
def test_gitignore_keeps_the_examples(path):
    assert not is_ignored(path), f"{path} 被 .gitignore 擋住了，不會進版控"


def test_gitignore_blocks_only_the_bundle_output_not_the_bundle_role():
    """打包的產出（根目錄的 bundle/）不進版控；roles/bundle 是 role，要進版控。"""
    assert is_ignored("bundle/images/x.tar")
    for path in (
        "roles/bundle/tasks/main.yml",
        "roles/bundle/defaults/main.yml",
        "bundle.yml",
    ):
        assert not is_ignored(path), f"{path} 被 .gitignore 擋住了，role 不會進版控"


def test_excluded_skills_are_not_in_rulesync_or_generated_copies():
    found = []
    for base in (".rulesync/skills", ".claude/skills", ".cursor/skills"):
        present = skill_names(ROOT / base)
        assert present, f"{base} 是空的"
        found += [f"{base}/{s}" for s in EXCLUDED_SKILLS & present]
    assert not found


def test_required_skills_are_present():
    present = skill_names(ROOT / ".rulesync" / "skills")
    assert present >= REQUIRED_SKILLS, f"缺 {sorted(REQUIRED_SKILLS - present)}"


def test_generated_claude_skills_match_rulesync_skills():
    source = skill_names(ROOT / ".rulesync" / "skills")
    generated = skill_names(ROOT / ".claude" / "skills")
    print(f"來源 {len(source)} 支，產出 {len(generated)} 支")
    assert source
    assert source == generated


def test_rulesync_outputs_exist_and_claude_md_is_generated_from_overview():
    claude_md = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "由 rulesync 從 .rulesync/rules/overview.md 產生" in claude_md
    # overview 是 root rule，產出成 CLAUDE.md；其餘的 rule 進 .claude/rules/。
    assert (ROOT / ".claude" / "rules" / "working-agreements.md").is_file()
    assert (ROOT / ".cursor" / "rules").is_dir()


def test_agents_md_is_generated_from_overview_like_claude_md():
    agents_md = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    claude_md = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "由 rulesync 從 .rulesync/rules/overview.md 產生" in agents_md

    def body(text):
        return text.split("-->", 1)[1].strip()

    assert body(agents_md) == body(claude_md)
    assert (ROOT / ".agents" / "memories" / "working-agreements.md").is_file()
    assert ".agents/memories/working-agreements.md" in agents_md


def test_claude_settings_disable_co_authored_by():
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert settings == {"includeCoAuthoredBy": False}


def test_overview_has_the_required_sections():
    text = (ROOT / ".rulesync" / "rules" / "overview.md").read_text(encoding="utf-8")
    for needed in (
        "## 文件權威順序",
        "## 開發新需求：PRD → spec → 實作 → 對齊",
        "## 驗證信心的層級",
        "## 上線與環境",
        "`local`",
        "ci-runner.vault",
        "## 分支、commit、PR",
        "只用 `main` 一條分支",
        "## 寫文件",
        "## AI 規則與 skill",
        "## 文件地圖",
    ):
        assert needed in text, f"overview.md 少了 {needed}"


def test_release_workflow_points_at_the_release_runbook():
    """只用 main：release.yml 在 main 的 HEAD 打 tag，步驟寫在 contributing/release.zh-TW.md。"""
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "docs/contributing/release.zh-TW.md" in text
    assert "ref: main" in text


def test_release_runbook_is_the_main_only_version():
    text = (ROOT / "docs" / "contributing" / "release.zh-TW.md").read_text(encoding="utf-8")
    for needed in ("origin/main", "release.yml", "deploy.zh-TW.md"):
        assert needed in text, f"release.zh-TW.md 少了 {needed}"
    # 只用 main：沒有 dev → main 的 release PR
    assert "dev → main" not in text


@pytest.mark.parametrize("name", ["LICENSE", "CODE_OF_CONDUCT.md", "SECURITY.md", "MAINTAINERS.md"])
def test_open_source_files_exist_at_the_root(name):
    assert (ROOT / name).is_file(), f"根目錄少了 {name}"


def test_license_is_mit_and_matches_pyproject():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("MIT License\n")
    assert "Copyright (c) 2026 libterty" in text
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license"] == "MIT"
