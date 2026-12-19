"""Behavior of scripts/hygiene-check.sh.

Build a clean git repo in tmp_path, copy the script into it and run it there,
without touching the real repo. Fake tokens are assembled at run time, otherwise the repo's own
hygiene-check would block this test file.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from helpers import ROOT

SCRIPTS = ROOT / "scripts"
VAULT_HEADER = "$ANSIBLE_VAULT;1.1;AES256"

# Built by string concatenation, so the full format does not appear in the source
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


@pytest.mark.parametrize(
    "content",
    ["marker_value_xyz: plain\n", VAULT_HEADER + "\n6162636465\n"],
    ids=["plaintext", "encrypted"],
)
def test_a_tracked_vault_file_fails_without_leaking(repo: Path, content: str):
    """Encrypted files stay out of version control: both plaintext and encrypted are blocked (when
    git add -f bypasses .gitignore)."""
    _track(repo, VAULT, content)
    result = _run(repo)
    assert result.returncode != 0
    assert VAULT in result.stdout
    assert "marker_value_xyz" not in result.stdout + result.stderr
    assert "6162636465" not in result.stdout + result.stderr


def test_any_file_that_starts_with_the_vault_header_fails(repo: Path):
    _track(repo, "group_vars/all/secret.yml", VAULT_HEADER + "\n6162636465\n")
    result = _run(repo)
    assert result.returncode != 0
    assert "group_vars/all/secret.yml" in result.stdout


def test_the_header_in_the_middle_of_a_file_is_not_an_encrypted_file(repo: Path):
    """Explanatory text that mentions the header (for example this test or the runbook) does not
    count as an encrypted file: only the first line is looked at."""
    _track(repo, "docs/notes.md", "the first line of an encrypted file is " + VAULT_HEADER + "\n")
    result = _run(repo)
    assert result.returncode == 0, result.stdout + result.stderr


def test_vault_check_reads_index_not_working_tree(repo: Path):
    _track(repo, "notes/x.txt", "plain: 1\n")
    (repo / "notes" / "x.txt").write_text(VAULT_HEADER + "\nabc\n")
    assert _run(repo).returncode == 0
    _track(repo, "notes/y.txt", VAULT_HEADER + "\nabc\n")
    (repo / "notes" / "y.txt").write_text("plain: 1\n")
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
