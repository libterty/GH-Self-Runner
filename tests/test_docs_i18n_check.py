"""scripts/docs_i18n.py check: bilingual page pairs, switch lines, link rules, sync.

Fixtures live in tmp directories. Sync cases need git, so they build a small repo there.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from helpers import ROOT

SCRIPT = ROOT / "scripts" / "docs_i18n.py"
SUMMARY = re.compile(r"scanned (\d+) files, checked (\d+) pairs, (\d+) failures")

EN_SWITCH = "**English** | [繁體中文](./{stem}.zh-TW.md)\n"
ZH_SWITCH = "[English](./{stem}.md) | **繁體中文**\n"


def en(stem: str, body: str = "# T\n\ntext\n") -> str:
    return EN_SWITCH.format(stem=stem) + "\n" + body


def zh(stem: str, body: str = "# 標題\n\n文字\n") -> str:
    return ZH_SWITCH.format(stem=stem) + "\n" + body


def pair(stem: str, en_body: str = "# T\n\ntext\n", zh_body: str = "# 標題\n\n文字\n") -> dict:
    return {
        f"{stem}.md": en(Path(stem).name, en_body),
        f"{stem}.zh-TW.md": zh(Path(stem).name, zh_body),
    }


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def run(root: Path, *args: str) -> tuple[int, list[str], tuple[int, int, int]]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "check", *args, "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = proc.stdout.splitlines()
    match = SUMMARY.search(lines[-1]) if lines else None
    assert match, f"summary line missing: {proc.stdout!r} {proc.stderr!r}"
    return proc.returncode, lines[:-1], tuple(int(g) for g in match.groups())


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def repo(root: Path, files: dict[str, str]) -> None:
    git(root, "init", "-q", "-b", "main")
    write(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")


def failed(root: Path, *args: str, needle: str) -> None:
    code, failures, _ = run(root, *args)
    assert code == 1, failures
    assert any(needle in f for f in failures), failures


# ---- pairing ----


def test_complete_pair_passes_and_counts(tmp_path):
    write(tmp_path, pair("docs/a"))
    code, failures, counts = run(tmp_path)
    assert (code, failures) == (0, [])
    assert counts == (2, 1, 0)


def test_missing_zh_counterpart_fails(tmp_path):
    write(tmp_path, {"docs/a.md": "# T\n"})
    failed(tmp_path, needle="docs/a.md: missing counterpart docs/a.zh-TW.md")


def test_missing_english_counterpart_fails(tmp_path):
    write(tmp_path, {"docs/a.zh-TW.md": "# 標題\n"})
    failed(tmp_path, needle="docs/a.zh-TW.md: missing counterpart docs/a.md")


def test_root_pages_and_examples_need_pairs(tmp_path):
    write(tmp_path, {"README.md": "# T\n", "CONTRIBUTING.md": "# T\n"})
    write(tmp_path, {"examples/consumer-workflows/README.md": "# T\n"})
    code, failures, _ = run(tmp_path)
    assert code == 1
    assert len(failures) == 3


def test_out_of_scope_files_are_ignored(tmp_path):
    write(tmp_path, {"LICENSE.md": "x", "SECURITY.md": "x", "notes/a.md": "x", ".github/x.md": "x"})
    write(tmp_path, {"CODE_OF_CONDUCT.md": "x", "docs/reports/r.md": "x", "docs/plans/p.md": "x"})
    assert run(tmp_path)[0] == 0


def test_template_is_exempt(tmp_path):
    write(tmp_path, {"docs/spec/_template.md": "# T\n"})
    assert run(tmp_path)[0] == 0


def test_prd_body_is_exempt_but_readme_and_playbook_are_not(tmp_path):
    write(tmp_path, {"docs/prd/2026-01-01-x.md": "# T\n", "docs/prd/__ARCHIVED__/y.md": "# T\n"})
    assert run(tmp_path)[0] == 0
    write(tmp_path, {"docs/prd/README.md": "# T\n"})
    failed(tmp_path, needle="docs/prd/README.md: missing counterpart")


# ---- switch line ----


def test_missing_switch_line_fails(tmp_path):
    write(tmp_path, {"docs/a.md": "# T\n", "docs/a.zh-TW.md": zh("a")})
    failed(tmp_path, needle="docs/a.md:1: switch line must be")


def test_wrong_switch_line_fails(tmp_path):
    write(tmp_path, {"docs/a.md": en("a"), "docs/a.zh-TW.md": "[English](./b.md) | **繁體中文**\n"})
    failed(tmp_path, needle="docs/a.zh-TW.md:1: switch line must be")


def test_switch_line_after_frontmatter(tmp_path):
    fm = '---\nstatus: "x"\ndate: 2026-01-01\n---\n'
    files = {"docs/a.md": fm + en("a"), "docs/a.zh-TW.md": fm + zh("a")}
    write(tmp_path, files)
    assert run(tmp_path)[0] == 0
    write(tmp_path, {"docs/a.md": en("a")})  # now frontmatter only on one side: switch is fine
    failed(tmp_path, needle="frontmatter")


def test_switch_line_before_frontmatter_fails(tmp_path):
    fm = "---\nstatus: x\n---\n"
    write(tmp_path, {"docs/a.md": en("a") + fm, "docs/a.zh-TW.md": fm + zh("a")})
    assert run(tmp_path)[0] == 1


# ---- link rules ----


def test_zh_page_linking_english_page_with_zh_version_fails(tmp_path):
    write(tmp_path, pair("docs/b"))
    write(
        tmp_path, pair("docs/a", zh_body="# 標題\n\n[b](./b.md)\n", en_body="# T\n\n[b](./b.md)\n")
    )
    failed(tmp_path, needle="docs/a.zh-TW.md:5: link to ./b.md")


def test_zh_page_linking_english_only_page_is_fine(tmp_path):
    write(tmp_path, {"docs/.i18n-pending": "docs/b.md\n"})
    write(tmp_path, {"docs/b.md": "# 中文\n"})
    write(
        tmp_path, pair("docs/a", zh_body="# 標題\n\n[b](./b.md)\n", en_body="# T\n\n[b](./b.md)\n")
    )
    code, failures, _ = run(tmp_path)
    assert (code, failures) == (0, [])


def test_zh_link_with_anchor_to_paired_english_page_fails(tmp_path):
    write(tmp_path, pair("docs/b", en_body="# T\n\n## S\n", zh_body="# 標題\n\n## 節\n"))
    write(
        tmp_path,
        pair(
            "docs/a", zh_body="# 標題\n\n[b](./b.md#s)\n", en_body="# T\n\n[b](./b.zh-TW.md#節)\n"
        ),
    )
    code, failures, _ = run(tmp_path)
    assert code == 1
    assert len([f for f in failures if "docs/a" in f]) == 2


def test_english_page_linking_zh_page_fails_except_switch_line(tmp_path):
    write(tmp_path, pair("docs/b"))
    write(
        tmp_path,
        pair(
            "docs/a", en_body="# T\n\n[b](./b.zh-TW.md)\n", zh_body="# 標題\n\n[b](./b.zh-TW.md)\n"
        ),
    )
    code, failures, _ = run(tmp_path)
    assert code == 1
    assert failures == [f for f in failures if f.startswith("docs/a.md:5:")]
    assert len(failures) == 1


def test_link_in_code_is_ignored(tmp_path):
    write(tmp_path, pair("docs/b"))
    write(
        tmp_path,
        pair("docs/a", en_body="# T\n\n`[b](./b.zh-TW.md)`\n", zh_body="# 標題\n\n`[b](./b.md)`\n"),
    )
    assert run(tmp_path)[0] == 0


# ---- structure ----


def test_heading_count_per_level_must_match(tmp_path):
    write(
        tmp_path,
        pair("docs/a", en_body="# T\n\n## A\n\n## B\n", zh_body="# 標題\n\n## A\n\n### B\n"),
    )
    failed(tmp_path, needle="docs/a.zh-TW.md: heading counts differ")


def test_headings_inside_fences_and_frontmatter_do_not_count(tmp_path):
    fm = "---\nstatus: x\n---\n"
    en_text = fm + en("a", "# T\n\n```\n# not a heading\n```\n")
    zh_text = fm + zh("a", "# 標題\n\n```\n# 不是標題\n```\n")
    write(tmp_path, {"docs/a.md": en_text, "docs/a.zh-TW.md": zh_text})
    assert run(tmp_path)[0] == 0


def test_fenced_block_count_must_match(tmp_path):
    write(tmp_path, pair("docs/a", en_body="# T\n\n```\nx\n```\n", zh_body="# 標題\n\n文字\n"))
    failed(tmp_path, needle="docs/a.zh-TW.md: fenced code block count differs")


def test_image_targets_must_match_but_alt_may_differ(tmp_path):
    write(tmp_path, {"docs/images/a.svg": "<svg/>", "docs/images/b.svg": "<svg/>"})
    write(
        tmp_path,
        pair(
            "docs/a",
            en_body="# T\n\n![alt](./images/a.svg)\n",
            zh_body="# 標題\n\n![替代文字](./images/a.svg)\n",
        ),
    )
    assert run(tmp_path)[0] == 0
    write(tmp_path, {"docs/a.zh-TW.md": zh("a", "# 標題\n\n![替代文字](./images/b.svg)\n")})
    failed(tmp_path, needle="docs/a.zh-TW.md: image targets differ")


def test_reference_style_images_count_as_image_targets(tmp_path):
    write(tmp_path, {"docs/images/a.svg": "<svg/>", "docs/images/b.svg": "<svg/>"})
    ref = "# T\n\n![alt][figure]\n\n[figure]: ./images/{}.svg\n"
    write(tmp_path, pair("docs/a", en_body=ref.format("a"), zh_body=ref.format("a")))
    assert run(tmp_path)[0] == 0
    write(tmp_path, {"docs/a.zh-TW.md": zh("a", ref.format("b"))})
    failed(tmp_path, needle="docs/a.zh-TW.md: image targets differ")


def test_plain_reference_link_is_not_an_image_target(tmp_path):
    write(tmp_path, {"docs/images/a.svg": "<svg/>"})
    link = "# T\n\n[see][figure]\n\n[figure]: ./images/a.svg\n"
    write(tmp_path, pair("docs/a", en_body=link, zh_body="# 標題\n\n文字\n"))
    assert run(tmp_path)[0] == 0


def test_planned_tag_sets_must_match(tmp_path):
    tag = "`[planned: 2026-01-01-x]`"
    write(tmp_path, pair("docs/a", en_body=f"# T\n\n{tag} text\n", zh_body="# 標題\n\n文字\n"))
    failed(tmp_path, needle="docs/a.zh-TW.md: planned tags differ")


def test_frontmatter_status_and_date_must_match(tmp_path):
    write(tmp_path, {"docs/a.md": "---\nstatus: accepted\ndate: 2026-01-01\n---\n" + en("a")})
    write(tmp_path, {"docs/a.zh-TW.md": "---\nstatus: accepted\ndate: 2026-01-02\n---\n" + zh("a")})
    failed(tmp_path, needle="docs/a.zh-TW.md: frontmatter status/date differ")


def test_other_frontmatter_fields_may_differ(tmp_path):
    write(tmp_path, {"docs/a.md": "---\nstatus: ok\noutcome: English\n---\n" + en("a")})
    write(tmp_path, {"docs/a.zh-TW.md": "---\nstatus: ok\noutcome: 中文\n---\n" + zh("a")})
    assert run(tmp_path)[0] == 0


# ---- pending list ----


def test_pending_entry_exempts_missing_pair_and_content(tmp_path):
    write(tmp_path, {"docs/.i18n-pending": "# comment\ndocs/a.md\ndocs/b.md\n"})
    write(tmp_path, {"docs/a.zh-TW.md": "# 標題\n", "docs/b.md": "# 中文\n"})
    code, failures, counts = run(tmp_path)
    assert (code, failures) == (0, [])
    assert counts[0] == 2


def test_pending_entry_with_a_matching_pair_must_be_removed(tmp_path):
    write(tmp_path, pair("docs/a"))
    write(tmp_path, {"docs/.i18n-pending": "docs/a.md\n"})
    failed(tmp_path, needle="docs/.i18n-pending: docs/a.md: pair is complete, remove it")


def test_pending_entry_with_both_files_but_different_structure_stays_exempt(tmp_path):
    write(tmp_path, pair("docs/a", en_body="# T\n", zh_body="# 標題\n\n## 節\n"))
    write(tmp_path, {"docs/.i18n-pending": "docs/a.md\n"})
    assert run(tmp_path)[0] == 0


def test_pending_entry_naming_no_file_fails(tmp_path):
    write(tmp_path, {"docs/.i18n-pending": "docs/gone.md\n"})
    failed(tmp_path, needle="docs/gone.md: names no existing page")


# ---- strict sync ----


def synced_repo(root: Path) -> None:
    repo(root, {**pair("docs/a"), **pair("docs/b")})


def test_one_sided_change_against_base_fails(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    write(tmp_path, {"docs/a.md": en("a", "# T\n\nchanged\n")})
    git(tmp_path, "commit", "-qam", "edit en only")
    failed(tmp_path, "main", needle="docs/a.md changed without docs/a.zh-TW.md")


def test_zh_only_change_against_base_fails(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    write(tmp_path, {"docs/a.zh-TW.md": zh("a", "# 標題\n\n改了\n")})
    git(tmp_path, "commit", "-qam", "edit zh only")
    failed(tmp_path, "main", needle="docs/a.zh-TW.md changed without docs/a.md")


def test_both_sides_changed_against_base_passes(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    write(
        tmp_path,
        {"docs/a.md": en("a", "# T\n\nchanged\n"), "docs/a.zh-TW.md": zh("a", "# 標題\n\n改了\n")},
    )
    git(tmp_path, "commit", "-qam", "both")
    assert run(tmp_path, "main")[0] == 0


def test_base_range_covers_all_commits_not_just_the_last(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    write(tmp_path, {"docs/a.md": en("a", "# T\n\none\n")})
    git(tmp_path, "commit", "-qam", "en first")
    write(tmp_path, {"docs/a.zh-TW.md": zh("a", "# 標題\n\n一\n")})
    git(tmp_path, "commit", "-qam", "zh second")
    assert run(tmp_path, "main")[0] == 0


def test_working_tree_without_base_sees_unstaged_and_staged_changes(tmp_path):
    synced_repo(tmp_path)
    write(tmp_path, {"docs/a.md": en("a", "# T\n\nchanged\n")})
    failed(tmp_path, needle="docs/a.md changed without")
    write(tmp_path, {"docs/a.zh-TW.md": zh("a", "# 標題\n\n改了\n")})
    assert run(tmp_path)[0] == 0


def test_staged_mode_ignores_unstaged_changes(tmp_path):
    synced_repo(tmp_path)
    write(tmp_path, {"docs/a.md": en("a", "# T\n\nchanged\n")})
    assert run(tmp_path, "--staged")[0] == 0
    git(tmp_path, "add", "docs/a.md")
    failed(tmp_path, "--staged", needle="docs/a.md changed without")


def test_staged_mode_reads_staged_content_not_working_tree(tmp_path):
    synced_repo(tmp_path)
    broken = "# T\n\nno switch line\n"
    write(tmp_path, {"docs/a.md": broken, "docs/a.zh-TW.md": zh("a", "# 標題\n\n改了\n")})
    git(tmp_path, "add", "docs/a.md", "docs/a.zh-TW.md")
    write(tmp_path, {"docs/a.md": en("a", "# T\n\nfixed only in the working tree\n")})
    failed(tmp_path, "--staged", needle="docs/a.md:1: switch line must be")


def test_staged_mode_ignores_a_broken_unstaged_draft(tmp_path):
    synced_repo(tmp_path)
    write(
        tmp_path,
        {"docs/a.md": en("a", "# T\n\nok\n"), "docs/a.zh-TW.md": zh("a", "# 標題\n\n好\n")},
    )
    git(tmp_path, "add", "docs/a.md", "docs/a.zh-TW.md")
    write(tmp_path, {"docs/a.md": "# T\n\nunfinished draft\n"})
    assert run(tmp_path, "--staged")[0] == 0


def test_staged_mode_uses_the_staged_pending_list(tmp_path):
    synced_repo(tmp_path)
    write(tmp_path, {"docs/c.md": en("c")})
    git(tmp_path, "add", "docs/c.md")
    failed(tmp_path, "--staged", needle="docs/c.md: missing counterpart")
    write(tmp_path, {"docs/.i18n-pending": "docs/c.md\n"})  # not staged: does not count
    failed(tmp_path, "--staged", needle="docs/c.md: missing counterpart")
    git(tmp_path, "add", "docs/.i18n-pending")
    write(tmp_path, {"docs/.i18n-pending": ""})  # emptied in the working tree only
    assert run(tmp_path, "--staged")[0] == 0


def test_staged_mode_ignores_untracked_counterpart_in_working_tree(tmp_path):
    synced_repo(tmp_path)
    write(tmp_path, {"docs/c.md": en("c")})
    git(tmp_path, "add", "docs/c.md")
    write(tmp_path, {"docs/c.zh-TW.md": zh("c")})  # exists on disk, never staged
    failed(tmp_path, "--staged", needle="docs/c.md: missing counterpart")


def test_rename_must_happen_on_both_sides(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    git(tmp_path, "mv", "docs/a.md", "docs/c.md")
    git(tmp_path, "commit", "-qm", "rename en only")
    code, failures, _ = run(tmp_path, "main")
    assert code == 1
    assert failures


def test_rename_on_both_sides_passes(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    for old, new in (("docs/a.md", "docs/c.md"), ("docs/a.zh-TW.md", "docs/c.zh-TW.md")):
        git(tmp_path, "mv", old, new)
    write(tmp_path, {"docs/c.md": en("c"), "docs/c.zh-TW.md": zh("c")})
    git(tmp_path, "commit", "-qam", "rename both")
    assert run(tmp_path, "main")[0] == 0


def test_delete_must_happen_on_both_sides(tmp_path):
    synced_repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "topic")
    git(tmp_path, "rm", "-q", "docs/a.md")
    git(tmp_path, "commit", "-qm", "delete en only")
    assert run(tmp_path, "main")[0] == 1
    git(tmp_path, "rm", "-q", "docs/a.zh-TW.md")
    git(tmp_path, "commit", "-qm", "delete zh too")
    assert run(tmp_path, "main")[0] == 0


def test_pending_and_exempt_pages_skip_sync(tmp_path):
    repo(
        tmp_path,
        {
            **pair("docs/b"),
            "docs/.i18n-pending": "docs/p.md\n",
            "docs/p.zh-TW.md": "# 中文\n",
            "docs/prd/x.md": "# T\n",
            "docs/spec/_template.md": "# T\n",
        },
    )
    git(tmp_path, "checkout", "-q", "-b", "topic")
    write(
        tmp_path,
        {"docs/p.zh-TW.md": "# 改\n", "docs/prd/x.md": "# U\n", "docs/spec/_template.md": "# U\n"},
    )
    git(tmp_path, "commit", "-qam", "edit exempt")
    assert run(tmp_path, "main")[0] == 0


def test_unknown_base_is_an_error(tmp_path):
    synced_repo(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "check", "nope", "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2


def test_non_git_root_without_base_skips_sync(tmp_path):
    write(tmp_path, pair("docs/a"))
    assert run(tmp_path)[0] == 0


# ---- the real repo ----


def test_real_repo_check_passes():
    code, failures, counts = run(ROOT)
    assert (code, failures) == (0, [])
    assert counts[0] > 0
    assert counts[1] > 0
