"""repo 慣例骨架：.gitignore。"""

from __future__ import annotations

import subprocess

import pytest
from helpers import ROOT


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
        "inventories/local/ci-runner.vault",
    ],
)
def test_gitignore_keeps_examples_and_the_encrypted_pat_file(path):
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
