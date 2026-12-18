"""文件治理：.githooks/pre-commit 與 scripts/docs-governance-prd.sh 的檔名鎖。

在 tmp_path 建一個 git repo，把 hook 與腳本複製進去再跑，不碰真正的 repo。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from helpers import ROOT

PRD = "docs/PRD/2026-01-01-sample.md"
ARCHIVED = "docs/PRD/__ARCHIVED__/2026-01-01-sample.md"
PRD_README = "docs/PRD/README.md"

# 每行內容都不一樣，封存時整份換掉，git 的改名偵測就認不出來，會拆成 D＋A 兩筆。
ORIGINAL = "".join(f"原始內容第 {i} 行\n" for i in range(40))
REWRITTEN = "".join(f"封存時改寫的第 {i} 行\n" for i in range(40))


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout


def _write(repo: Path, rel: str, content: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for rel in (
        ".githooks/pre-commit",
        "scripts/docs-governance-prd.sh",
        "scripts/docs-governance-spec.sh",
        "scripts/docs-governance-adr.sh",
        PRD_README,
        "docs/spec/README.md",
        "docs/adr/README.md",
    ):
        _write(tmp_path, rel, (ROOT / rel).read_text())
    _write(tmp_path, PRD, ORIGINAL)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def _lock(repo: Path, *base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/docs-governance-prd.sh", "lock", *base],
        cwd=repo,
        capture_output=True,
        text=True,
    )


def _archive(repo: Path, dest: str, content: str) -> None:
    """把 PRD 搬到 dest 並換成 content，全部暫存起來。"""
    _git(repo, "rm", "-q", PRD)
    _write(repo, dest, content)
    _git(repo, "add", dest)


def _assert_lock(repo: Path, *, allowed: bool, expected_status: str) -> None:
    staged = _git(repo, "diff", "--cached", "--name-status", "-M")
    assert expected_status in staged, staged

    cached = _lock(repo)
    _git(repo, "commit", "-q", "--no-verify", "-m", "change")
    based = _lock(repo, "HEAD~1")

    for mode, result in (("cached", cached), ("base", based)):
        assert (result.returncode == 0) is allowed, f"{mode}: {result.stdout}{result.stderr}"


def test_pre_commit_refuses_when_readme_has_unstaged_changes(repo: Path):
    readme = repo / PRD_README
    dirty = readme.read_text() + "\n使用者還沒暫存的改動\n"
    readme.write_text(dirty)
    _write(repo, "docs/PRD/2026-02-02-other.md", ORIGINAL)
    _git(repo, "add", "docs/PRD/2026-02-02-other.md")
    index_before = _git(repo, "diff", "--cached", "--name-status")

    result = subprocess.run(
        ["bash", ".githooks/pre-commit"], cwd=repo, capture_output=True, text=True
    )

    assert result.returncode != 0
    assert f"{PRD_README} 還有沒暫存的改動" in result.stdout
    assert _git(repo, "diff", "--cached", "--name-status") == index_before
    assert readme.read_text() == dirty


def test_lock_allows_archive_that_git_sees_as_delete_and_add(repo: Path):
    _archive(repo, ARCHIVED, REWRITTEN)
    _assert_lock(repo, allowed=True, expected_status=f"D\t{PRD}")


def test_lock_allows_archive_detected_as_rename(repo: Path):
    _archive(repo, ARCHIVED, ORIGINAL)
    _assert_lock(repo, allowed=True, expected_status=f"\t{PRD}\t{ARCHIVED}")


def test_lock_blocks_renaming_while_archiving(repo: Path):
    _archive(repo, "docs/PRD/__ARCHIVED__/2026-01-01-renamed.md", ORIGINAL)
    _assert_lock(repo, allowed=False, expected_status="R100")


def test_lock_blocks_renaming_while_archiving_with_rewrite(repo: Path):
    _archive(repo, "docs/PRD/__ARCHIVED__/2026-01-01-renamed.md", REWRITTEN)
    _assert_lock(repo, allowed=False, expected_status=f"D\t{PRD}")


def test_lock_blocks_archiving_into_a_deeper_directory(repo: Path):
    _archive(repo, "docs/PRD/__ARCHIVED__/2026/2026-01-01-sample.md", REWRITTEN)
    _assert_lock(repo, allowed=False, expected_status=f"D\t{PRD}")


def test_lock_blocks_plain_delete(repo: Path):
    _git(repo, "rm", "-q", PRD)
    _assert_lock(repo, allowed=False, expected_status=f"D\t{PRD}")
