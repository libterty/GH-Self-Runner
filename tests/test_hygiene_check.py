"""scripts/hygiene-check.sh 的行為。

在 tmp_path 建一個乾淨的 git repo，把腳本複製進去再跑，
不碰真正的 repo。假 token 在執行時拼出來，否則 repo 自己的 hygiene-check 會擋到這個測試檔。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from helpers import ROOT

SCRIPTS = ROOT / "scripts"
VAULT_HEADER = "$ANSIBLE_VAULT;1.1;AES256"

# 拼字串產生，原始碼裡不出現完整格式
FINE_GRAINED_PAT = "github_pat_" + "A" * 30
CLASSIC_PAT = "ghp_" + "B" * 36


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "hygiene-check.sh").write_bytes(
        (SCRIPTS / "hygiene-check.sh").read_bytes()
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "add", "-A")
    return tmp_path


def _track(repo: Path, rel: str, content: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    _git(repo, "add", rel)


def _run(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/hygiene-check.sh"], cwd=repo, capture_output=True, text=True
    )


def test_clean_repo_passes(repo: Path):
    result = _run(repo)
    assert result.returncode == 0, result.stdout + result.stderr


VAULT = "inventories/local/ci-runner.vault"


def test_plaintext_vault_file_fails_without_leaking(repo: Path):
    _track(repo, VAULT, "marker_value_xyz: plain\n")
    result = _run(repo)
    assert result.returncode != 0
    assert VAULT in result.stdout
    assert "marker_value_xyz" not in result.stdout + result.stderr


def test_valid_vault_header_passes(repo: Path):
    _track(repo, VAULT, VAULT_HEADER + "\n6162636465\n")
    result = _run(repo)
    assert result.returncode == 0, result.stdout + result.stderr


def test_vault_check_reads_index_not_working_tree(repo: Path):
    _track(repo, VAULT, "plain: 1\n")
    (repo / VAULT).write_text(VAULT_HEADER + "\nabc\n")
    assert _run(repo).returncode != 0


def test_vault_header_must_be_exact(repo: Path):
    _track(repo, VAULT, VAULT_HEADER + "x\nabc\n")
    assert _run(repo).returncode != 0


def test_fine_grained_pat_fails_with_location_only(repo: Path):
    _track(repo, "notes/a.txt", f"first\ntoken = {FINE_GRAINED_PAT}\n")
    result = _run(repo)
    assert result.returncode != 0
    assert "notes/a.txt:2" in result.stdout
    assert FINE_GRAINED_PAT not in result.stdout + result.stderr
    assert "token =" not in result.stdout + result.stderr


def test_classic_pat_fails_with_location_only(repo: Path):
    _track(repo, "notes/b.txt", f"{CLASSIC_PAT}\n")
    result = _run(repo)
    assert result.returncode != 0
    assert "notes/b.txt:1" in result.stdout
    assert CLASSIC_PAT not in result.stdout + result.stderr


def test_example_line_is_still_allowed(repo: Path):
    _track(repo, "notes/c.txt", f"EXAMPLE {CLASSIC_PAT}\n")
    result = _run(repo)
    assert result.returncode == 0, result.stdout + result.stderr
