"""文件治理：.githooks/pre-commit 與 scripts/docs-governance-prd.sh 的檔名鎖。

在 tmp_path 建一個 git repo，把 hook 與腳本複製進去再跑，不碰真正的 repo。
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from helpers import ROOT

PRD = "docs/prd/2026-01-01-sample.md"
ARCHIVED = "docs/prd/__ARCHIVED__/2026-01-01-sample.md"
PRD_README = "docs/prd/README.md"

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
        "scripts/docs_i18n.py",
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
    _write(repo, "docs/prd/2026-02-02-other.md", ORIGINAL)
    _git(repo, "add", "docs/prd/2026-02-02-other.md")
    index_before = _git(repo, "diff", "--cached", "--name-status")

    result = subprocess.run(
        ["bash", ".githooks/pre-commit"], cwd=repo, capture_output=True, text=True
    )

    assert result.returncode != 0
    assert f"{PRD_README} has unstaged changes" in result.stdout
    assert _git(repo, "diff", "--cached", "--name-status") == index_before
    assert readme.read_text() == dirty


def test_lock_allows_archive_that_git_sees_as_delete_and_add(repo: Path):
    _archive(repo, ARCHIVED, REWRITTEN)
    _assert_lock(repo, allowed=True, expected_status=f"D\t{PRD}")


def test_lock_allows_archive_detected_as_rename(repo: Path):
    _archive(repo, ARCHIVED, ORIGINAL)
    _assert_lock(repo, allowed=True, expected_status=f"\t{PRD}\t{ARCHIVED}")


def test_lock_blocks_renaming_while_archiving(repo: Path):
    _archive(repo, "docs/prd/__ARCHIVED__/2026-01-01-renamed.md", ORIGINAL)
    _assert_lock(repo, allowed=False, expected_status="R100")


def test_lock_blocks_renaming_while_archiving_with_rewrite(repo: Path):
    _archive(repo, "docs/prd/__ARCHIVED__/2026-01-01-renamed.md", REWRITTEN)
    _assert_lock(repo, allowed=False, expected_status=f"D\t{PRD}")


def test_lock_blocks_archiving_into_a_deeper_directory(repo: Path):
    _archive(repo, "docs/prd/__ARCHIVED__/2026/2026-01-01-sample.md", REWRITTEN)
    _assert_lock(repo, allowed=False, expected_status=f"D\t{PRD}")


def test_lock_blocks_plain_delete(repo: Path):
    _git(repo, "rm", "-q", PRD)
    _assert_lock(repo, allowed=False, expected_status=f"D\t{PRD}")


# ---------------------------------------------------------------------------
# Bilingual pages and the new rules (docs-governance-{spec,adr,prd}.sh)
# ---------------------------------------------------------------------------

# Fixture paths are built from D so that test_doc_references does not take them for real references.
D = "docs"
HAN = re.compile(r"[\u4e00-\u9fff]")
TAG = "`[planned: 2026-01-01-sample]`"


def _readme(marker: str, title: str = "README") -> str:
    return f"# {title}\n\n<!-- BEGIN_{marker}_DASHBOARD -->\n<!-- END_{marker}_DASHBOARD -->\n"


def _switched(rel: str, text: str) -> str:
    """Add the language switch line (first line, after any frontmatter) that docs_i18n checks."""
    zh = rel.endswith(".zh-TW.md")
    stem = rel.rsplit("/", 1)[-1].removesuffix(".zh-TW.md").removesuffix(".md")
    line = (
        f"[English](./{stem}.md) | **繁體中文**"
        if zh
        else f"**English** | [繁體中文](./{stem}.zh-TW.md)"
    )
    if text.startswith("---\n"):
        head, sep, rest = text[4:].partition("\n---\n")
        return f"---\n{head}{sep}{line}\n{rest}"
    return f"{line}\n\n{text}"


def _run(repo: Path, script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", f"scripts/docs-governance-{script}.sh", *args],
        cwd=repo,
        capture_output=True,
        text=True,
    )


def _prd_text(status: str = "confirmed", **overrides: str) -> str:
    sections = {
        "1. Background and goals": "- Pain point: slow\n",
        "2. Non-goals": "- Not doing: x\n",
        "3. Requirements": (
            "| Given | When | Then | Fallback |\n| :-- | :-- | :-- | :-- |\n| a | b | c | d |\n"
        ),
        "4. Scope of change": f"- Spec: `{D}/spec/x.md`\n",
        "5. Acceptance criteria": "- [ ] When x happens, y is true\n",
        "6. Open questions": "- None\n",
    }
    sections.update(overrides)
    body = "".join(f"## {name}\n{text}\n" for name, text in sections.items())
    return f'---\nstatus: "{status}"\n---\n\n# PRD: Sample\n\n{body}'


def _spec_repo(repo: Path, *, status: str = "confirmed") -> Path:
    """Spec dir with README, an English spec and its zh-TW twin, plus one PRD."""
    _write(repo, f"{D}/spec/README.md", _readme("SPEC"))
    _write(repo, f"{D}/spec/ci.md", f"# CI spec\n\n## Overview\n\nText {TAG}\n")
    _write(repo, f"{D}/spec/ci.zh-TW.md", f"# CI 規格\n\n## 概觀\n\n文字 {TAG}\n")
    _write(repo, PRD, _prd_text(status))
    return repo


def _adr_text(status: str = "accepted", *, title: str = "Title", notes: str = "n") -> str:
    front = f'status: "{status}"\ndate: 2026-01-01\noutcome: "o"\nnotes: "{notes}"'
    return f"---\n{front}\n---\n\n# {title}\n"


def _adr_repo(repo: Path) -> Path:
    _write(repo, f"{D}/adr/README.md", _readme("ADR"))
    _write(repo, f"{D}/adr/0001-first.md", _adr_text(title="First"))
    _write(repo, f"{D}/adr/0001-first.zh-TW.md", _adr_text(title="第一份"))
    _write(repo, f"{D}/adr/0002-second.md", _adr_text(title="Second"))
    return repo


# --- ADR ---


def test_adr_zh_tw_file_is_not_a_duplicate_number(repo: Path):
    _adr_repo(repo)

    result = _run(repo, "adr", "validate")

    assert result.returncode == 0, result.stdout + result.stderr


def test_adr_zh_tw_status_must_match_english(repo: Path):
    _adr_repo(repo)
    _write(repo, f"{D}/adr/0001-first.zh-TW.md", _adr_text("proposed", title="第一份"))

    result = _run(repo, "adr", "validate")

    assert result.returncode != 0
    assert "status differs from the English file" in result.stdout


def test_adr_zh_tw_notes_must_not_be_empty(repo: Path):
    _adr_repo(repo)
    _write(repo, f"{D}/adr/0001-first.zh-TW.md", _adr_text(title="第一份", notes=""))

    result = _run(repo, "adr", "validate")

    assert result.returncode != 0
    assert "notes is empty" in result.stdout


def test_adr_zh_tw_without_english_file_fails(repo: Path):
    _adr_repo(repo)
    _write(repo, f"{D}/adr/0003-third.zh-TW.md", _adr_text(title="第三份"))

    result = _run(repo, "adr", "validate")

    assert result.returncode != 0
    assert "no English counterpart" in result.stdout


def test_adr_dashboard_is_written_to_both_readmes(repo: Path):
    _adr_repo(repo)
    _write(repo, f"{D}/adr/README.zh-TW.md", _readme("ADR", "說明"))

    result = _run(repo, "adr", "dashboard")

    assert result.returncode == 0, result.stdout + result.stderr
    en = (repo / f"{D}/adr/README.md").read_text()
    zh = (repo / f"{D}/adr/README.zh-TW.md").read_text()
    assert "| ADR | Title | Status | Outcome | Consequences |" in en
    assert "[0001](./0001-first.md) | First |" in en
    assert "[0002](./0002-second.md) | Second |" in en
    assert "| ADR | 標題 | 狀態 | 結論 | 影響與備註 |" in zh
    assert "[0001](./0001-first.zh-TW.md) | 第一份 |" in zh
    # No zh-TW twin yet: fall back to the English file instead of a dead link.
    assert "[0002](./0002-second.md) | Second |" in zh
    assert _run(repo, "adr", "check").returncode == 0


def test_adr_check_fails_when_zh_tw_dashboard_is_stale(repo: Path):
    _adr_repo(repo)
    _write(repo, f"{D}/adr/README.zh-TW.md", _readme("ADR", "說明"))
    _run(repo, "adr", "dashboard")
    zh = repo / f"{D}/adr/README.zh-TW.md"
    zh.write_text(zh.read_text().replace("第一份", "舊標題"))

    result = _run(repo, "adr", "check")

    assert result.returncode != 0
    assert "README.zh-TW.md" in result.stdout


def test_adr_lock_covers_zh_tw_files(repo: Path):
    _adr_repo(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "adrs")
    _git(repo, "rm", "-q", f"{D}/adr/0001-first.zh-TW.md")

    result = _run(repo, "adr")

    assert result.returncode != 0
    assert "deletes or renames" in result.stdout


def test_adr_messages_are_english(repo: Path):
    _adr_repo(repo)
    _write(repo, f"{D}/adr/0003-third.md", _adr_text("bogus"))
    _write(repo, f"{D}/adr/0005-gap.md", _adr_text())

    result = _run(repo, "adr", "validate")

    assert result.returncode != 0
    assert "[error]" in result.stdout
    assert not HAN.search(result.stdout + result.stderr)


# --- spec ---


def test_spec_removes_tags_from_both_languages_when_prd_is_implemented(repo: Path):
    _spec_repo(repo, status="implemented")

    result = _run(repo, "spec")

    assert result.returncode == 3, result.stdout + result.stderr
    assert "planned" not in (repo / f"{D}/spec/ci.md").read_text()
    assert "planned" not in (repo / f"{D}/spec/ci.zh-TW.md").read_text()
    assert "Text\n" in (repo / f"{D}/spec/ci.md").read_text()


def test_spec_check_fails_on_tag_of_implemented_prd(repo: Path):
    _spec_repo(repo, status="implemented")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "implemented" in result.stdout
    assert TAG in (repo / f"{D}/spec/ci.md").read_text()


def test_spec_fails_when_tag_sets_differ_between_languages(repo: Path):
    _spec_repo(repo)
    zh = repo / f"{D}/spec/ci.zh-TW.md"
    zh.write_text(zh.read_text().replace(f" {TAG}", ""))

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "tag sets differ" in result.stdout


def test_spec_rejects_zh_tw_page_without_english_page(repo: Path):
    _spec_repo(repo)
    (repo / f"{D}/spec/ci.md").unlink()

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert f"{D}/spec/ci.zh-TW.md" in result.stdout
    assert "no English page" in result.stdout


def _pending_spec_repo(repo: Path, *, listed: str | None = f"{D}/spec/ci.md") -> Path:
    """The transition state: a Chinese-only spec page, optionally listed in docs/.i18n-pending."""
    _spec_repo(repo)
    (repo / f"{D}/spec/ci.md").unlink()
    entries = f"# pages still waiting for their counterpart\n{listed}\n" if listed else ""
    _write(repo, f"{D}/.i18n-pending", entries)
    return repo


def test_spec_accepts_zh_tw_page_listed_in_i18n_pending(repo: Path):
    _pending_spec_repo(repo)

    result = _run(repo, "spec")

    assert result.returncode == 0, result.stdout + result.stderr
    en = (repo / f"{D}/spec/README.md").read_text()
    # The English dashboard still lists the page, pointing at the only file there is.
    assert "[`ci.zh-TW.md`](./ci.zh-TW.md) | CI 規格 |" in en
    assert "2026-01-01-sample" in en
    assert _run(repo, "spec", "check").returncode == 0


def test_spec_checks_the_tags_of_a_pending_zh_tw_page(repo: Path):
    _pending_spec_repo(repo)
    (repo / PRD).unlink()

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "PRD that does not exist" in result.stdout


def test_spec_pending_list_does_not_excuse_other_pages(repo: Path):
    _pending_spec_repo(repo, listed=f"{D}/spec/other.md")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "has no English page" in result.stdout


def test_spec_rejects_zh_tw_page_when_pending_list_is_missing(repo: Path):
    _pending_spec_repo(repo, listed=None)
    (repo / f"{D}/.i18n-pending").unlink()

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "has no English page" in result.stdout


def test_spec_rejects_tag_in_heading(repo: Path):
    _spec_repo(repo)
    en = repo / f"{D}/spec/ci.md"
    en.write_text(en.read_text() + f"\n## Later {TAG}\n")
    zh = repo / f"{D}/spec/ci.zh-TW.md"
    zh.write_text(zh.read_text() + f"\n## 之後 {TAG}\n")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "heading" in result.stdout


def test_spec_rejects_leftover_old_style_tag(repo: Path):
    _spec_repo(repo)
    en = repo / f"{D}/spec/ci.md"
    en.write_text(en.read_text() + "\nOld `[待實作: 2026-01-01-sample]`\n")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "malformed" in result.stdout


def test_spec_rejects_malformed_planned_tag(repo: Path):
    _spec_repo(repo)
    en = repo / f"{D}/spec/ci.md"
    en.write_text(en.read_text() + "\nBad `[planned：2026-01-01-sample]`\n")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "malformed" in result.stdout


@pytest.mark.parametrize("status", ["withdrawn"])
def test_spec_fails_when_prd_is_withdrawn(repo: Path, status: str):
    _spec_repo(repo, status=status)

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "withdrawn" in result.stdout


def test_spec_fails_when_prd_is_missing(repo: Path):
    _spec_repo(repo)
    (repo / PRD).unlink()

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "does not exist" in result.stdout


def test_spec_requires_h1(repo: Path):
    _spec_repo(repo)
    (repo / f"{D}/spec/ci.md").write_text("## Overview\n")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "H1" in result.stdout


def test_spec_dashboard_is_written_to_both_readmes(repo: Path):
    _spec_repo(repo)
    _write(repo, f"{D}/spec/README.zh-TW.md", _readme("SPEC", "規格"))

    result = _run(repo, "spec")

    assert result.returncode == 0, result.stdout + result.stderr
    en = (repo / f"{D}/spec/README.md").read_text()
    zh = (repo / f"{D}/spec/README.zh-TW.md").read_text()
    assert "| Domain file | Title | PRDs in progress |" in en
    assert "[`ci.md`](./ci.md) | CI spec |" in en
    assert "ci.zh-TW.md`](./ci.zh-TW.md)" not in en
    assert "| 領域檔案 | 標題 | 施工中的 PRD |" in zh
    assert "[`ci.zh-TW.md`](./ci.zh-TW.md) | CI 規格 |" in zh
    assert "2026-01-01-sample" in en
    assert "2026-01-01-sample" in zh
    assert _run(repo, "spec", "check").returncode == 0


def test_spec_messages_are_english(repo: Path):
    _spec_repo(repo, status="withdrawn")
    en = repo / f"{D}/spec/ci.md"
    en.write_text(en.read_text() + "\nOld `[待實作: x]`\n")

    result = _run(repo, "spec", "check")

    assert result.returncode != 0
    assert "[error]" in result.stdout
    # The leftover old-style tag is echoed back, so only look at our own sentences.
    own = "\n".join(line for line in result.stdout.splitlines() if "待實作" not in line)
    assert not HAN.search(own + result.stderr)


# --- PRD ---


def _prd_validate(repo: Path, text: str) -> subprocess.CompletedProcess[str]:
    _write(repo, PRD, text)
    return _run(repo, "prd", "validate", PRD)


def test_prd_accepts_english_status_and_sections(repo: Path):
    result = _prd_validate(repo, _prd_text())

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "status", ["draft", "confirmed", "partially-implemented", "implemented", "withdrawn"]
)
def test_prd_accepts_every_english_status(repo: Path, status: str):
    assert _prd_validate(repo, _prd_text(status)).returncode == 0


def test_prd_rejects_old_chinese_status(repo: Path):
    result = _prd_validate(repo, _prd_text("已確認"))

    assert result.returncode != 0
    assert "status" in result.stdout


def test_prd_requires_each_english_section(repo: Path):
    text = _prd_text().replace("## 2. Non-goals", "## 2. Other")

    result = _prd_validate(repo, text)

    assert result.returncode != 0
    assert "Non-goals" in result.stdout


def test_prd_rejects_empty_section(repo: Path):
    result = _prd_validate(repo, _prd_text(**{"4. Scope of change": "- Spec:\n"}))

    assert result.returncode != 0
    assert "Scope of change" in result.stdout


def test_prd_rejects_todo_placeholder(repo: Path):
    result = _prd_validate(repo, _prd_text().replace("# PRD: Sample", "# PRD: TODO: title"))

    assert result.returncode != 0
    assert "placeholder" in result.stdout


def test_prd_validate_rejects_zh_tw_file(repo: Path):
    zh = f"{D}/prd/2026-01-01-sample.zh-TW.md"
    _write(repo, zh, _prd_text())

    result = _run(repo, "prd", "validate", zh)

    assert result.returncode != 0
    assert "English-only" in result.stdout


def test_prd_check_rejects_zh_tw_file_but_allows_readme_and_playbook(repo: Path):
    _write(repo, PRD, _prd_text())
    _write(repo, f"{D}/prd/README.zh-TW.md", _readme("PRD", "需求"))
    _write(repo, f"{D}/prd/playbook.zh-TW.md", "# 手冊\n")
    _run(repo, "prd", "dashboard")
    assert _run(repo, "prd", "check").returncode == 0

    _write(repo, f"{D}/prd/2026-01-01-sample.zh-TW.md", _prd_text())
    result = _run(repo, "prd", "check")

    assert result.returncode != 0
    assert "English-only" in result.stdout
    assert "2026-01-01-sample.zh-TW.md" in result.stdout


def test_prd_dashboard_is_written_to_both_readmes(repo: Path):
    _write(repo, f"{D}/prd/README.md", _readme("PRD"))
    _write(repo, f"{D}/prd/README.zh-TW.md", _readme("PRD", "需求"))
    _write(repo, PRD, _prd_text("partially-implemented"))

    result = _run(repo, "prd", "dashboard")

    assert result.returncode == 0, result.stdout + result.stderr
    en = (repo / f"{D}/prd/README.md").read_text()
    zh = (repo / f"{D}/prd/README.zh-TW.md").read_text()
    assert "### partially-implemented" in en
    assert "| Date | Title | File |" in en
    assert "| 2026-01-01 | Sample |" in en
    assert "### partially-implemented" in zh
    assert "| 日期 | 標題 | 檔案 |" in zh
    assert _run(repo, "prd", "check").returncode == 0


def test_prd_empty_dashboard_message_is_english(repo: Path):
    _write(repo, f"{D}/prd/README.md", _readme("PRD"))
    (repo / PRD).unlink()

    _run(repo, "prd", "dashboard")

    assert "No PRDs in progress." in (repo / f"{D}/prd/README.md").read_text()


def test_prd_messages_are_english(repo: Path):
    result = _prd_validate(repo, '---\nstatus: "bogus"\n---\n# PRD: x\n')

    assert result.returncode != 0
    assert "[failed]" in result.stdout
    assert not HAN.search(result.stdout + result.stderr)


# --- templates ---

COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def _template(kind: str) -> str:
    return (ROOT / f"docs/{kind}/_template.md").read_text()


@pytest.mark.parametrize("kind", ["spec", "adr", "prd"])
def test_template_is_english_only(kind: str):
    assert not HAN.search(_template(kind))


def test_prd_template_is_valid_once_its_placeholders_are_filled_in(repo: Path):
    filled = COMMENT.sub("", _template("prd")).replace("TODO: ", "")

    result = _prd_validate(repo, filled)

    assert result.returncode == 0, result.stdout + result.stderr


def test_prd_template_fails_only_on_its_placeholders(repo: Path):
    result = _prd_validate(repo, COMMENT.sub("", _template("prd")))

    assert result.returncode != 0
    assert "Template placeholder text was not cleared" in result.stdout
    for other in ("Section has no content", "Missing the Given-When-Then", "status", "checkbox"):
        assert other not in result.stdout


def test_adr_template_is_valid_once_its_date_is_filled_in(repo: Path):
    _adr_repo(repo)
    for name in ("0001-first.md", "0001-first.zh-TW.md", "0002-second.md"):
        (repo / f"{D}/adr" / name).unlink()
    _write(repo, f"{D}/adr/0001-sample.md", _template("adr").replace("YYYY-MM-DD", "2026-01-01"))

    result = _run(repo, "adr", "validate")

    assert result.returncode == 0, result.stdout + result.stderr


def test_spec_template_is_valid_once_its_comments_are_removed(repo: Path):
    _write(repo, f"{D}/spec/sample.md", COMMENT.sub("", _template("spec")))
    _write(repo, f"{D}/spec/sample.zh-TW.md", "# 範例\n")
    _run(repo, "spec")  # regenerate the dashboard so that only the template is under test

    result = _run(repo, "spec", "check")

    assert result.returncode == 0, result.stdout + result.stderr


def test_spec_template_documents_the_planned_tag_format():
    assert "`[planned: YYYY-MM-DD-slug]`" in _template("spec")


@pytest.mark.parametrize("kind", ["spec", "adr", "prd"])
def test_index_pages_have_dashboard_markers_and_switch_lines(kind: str):
    marker = kind.upper()
    en = (ROOT / f"docs/{kind}/README.md").read_text()
    zh = (ROOT / f"docs/{kind}/README.zh-TW.md").read_text()

    for text in (en, zh):
        assert f"<!-- BEGIN_{marker}_DASHBOARD -->" in text
        assert f"<!-- END_{marker}_DASHBOARD -->" in text
    assert "**English** | [繁體中文](./README.zh-TW.md)" in en
    assert "[English](./README.md) | **繁體中文**" in zh
    # Page titles in the generated dashboard stay Chinese until their pages are translated.
    prose = re.sub(r"<!-- BEGIN_.*?<!-- END_\w+ -->", "", en, flags=re.DOTALL)
    assert not HAN.search(prose.replace("[繁體中文]", ""))


# --- pre-commit hook ---


def test_pre_commit_refuses_when_zh_tw_readme_has_unstaged_changes(repo: Path):
    zh = f"{D}/prd/README.zh-TW.md"
    _write(repo, zh, _readme("PRD", "需求"))
    _git(repo, "add", zh)
    _git(repo, "commit", "-q", "-m", "zh readme")
    (repo / zh).write_text((repo / zh).read_text() + "\nunstaged\n")
    _write(repo, f"{D}/prd/2026-02-02-other.md", _prd_text())
    _git(repo, "add", f"{D}/prd/2026-02-02-other.md")

    result = subprocess.run(
        ["bash", ".githooks/pre-commit"], cwd=repo, capture_output=True, text=True
    )

    assert result.returncode != 0
    assert f"{zh} has unstaged changes" in result.stdout


def test_pre_commit_refuses_untracked_zh_tw_readme(repo: Path):
    zh = f"{D}/prd/README.zh-TW.md"
    _write(repo, zh, _readme("PRD", "需求") + "\ndraft\n")
    _write(repo, f"{D}/prd/2026-02-02-other.md", _prd_text())
    _git(repo, "add", f"{D}/prd/2026-02-02-other.md")

    result = subprocess.run(
        ["bash", ".githooks/pre-commit"], cwd=repo, capture_output=True, text=True
    )

    assert result.returncode != 0
    assert f"{zh} is not tracked" in result.stdout
    assert zh not in _git(repo, "diff", "--cached", "--name-only").split()
    assert "draft" in (repo / zh).read_text()


def test_pre_commit_stages_regenerated_zh_tw_readmes(repo: Path):
    for rel in (f"{D}/prd/README", f"{D}/spec/README", f"{D}/adr/README"):
        marker = rel.split("/")[1].upper()
        _write(repo, f"{rel}.md", _switched(f"{rel}.md", _readme(marker)))
        _write(repo, f"{rel}.zh-TW.md", _switched(f"{rel}.zh-TW.md", _readme(marker, "說明")))
    for rel, title in (("0001-first", "First"), ("0001-first.zh-TW", "第一份")):
        _write(repo, f"{D}/adr/{rel}.md", _switched(f"{rel}.md", _adr_text(title=title)))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "readmes", "--no-verify")
    _write(repo, f"{D}/prd/2026-02-02-other.md", _prd_text())
    for rel, title in (("0002-second", "Second"), ("0002-second.zh-TW", "第二份")):
        _write(repo, f"{D}/adr/{rel}.md", _switched(f"{rel}.md", _adr_text(title=title)))
    _git(repo, "add", f"{D}/prd/2026-02-02-other.md", f"{D}/adr")

    result = subprocess.run(
        ["bash", ".githooks/pre-commit"], cwd=repo, capture_output=True, text=True
    )

    assert result.returncode == 0, result.stdout + result.stderr
    staged = _git(repo, "diff", "--cached", "--name-only").split()
    assert f"{D}/prd/README.zh-TW.md" in staged
    assert f"{D}/adr/README.zh-TW.md" in staged
    assert _git(repo, "diff", "--name-only").strip() == ""
