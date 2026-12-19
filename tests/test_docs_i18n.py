"""scripts/docs_i18n.py links: Markdown relative link and anchor checks.

Fixtures live in a tmp directory (no git) and are pointed to with --root; the last test runs against
the real repo.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import ROOT

SCRIPT = ROOT / "scripts" / "docs_i18n.py"
SUMMARY = re.compile(r"scanned (\d+) files, checked (\d+) links, (\d+) failures")


def _load():
    spec = importlib.util.spec_from_file_location("docs_i18n", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["docs_i18n"] = module
    spec.loader.exec_module(module)
    return module


docs_i18n = _load()


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _run(root: Path) -> tuple[int, list[str], tuple[int, int, int]]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "links", "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = proc.stdout.splitlines()
    match = SUMMARY.search(lines[-1])
    assert match, f"summary line missing: {proc.stdout!r} {proc.stderr!r}"
    counts = tuple(int(g) for g in match.groups())
    return proc.returncode, lines[:-1], counts


def test_valid_links_pass(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "# A\n\n[b](b.md) [dir](sub/) [up](sub/c.md)\n",
            "b.md": "# B\n",
            "sub/c.md": "# C\n\n[back](../a.md#a) [self](./c.md) \n",
        },
    )
    code, failures, counts = _run(tmp_path)
    assert (code, failures) == (0, [])
    assert counts == (3, 5, 0)


def test_dead_file_link_reports_path_and_line(tmp_path):
    _write(tmp_path, {"a.md": "# A\n\ntext\n[x](missing.md)\n"})
    code, failures, counts = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert failures[0].startswith("a.md:4:")
    assert "missing.md" in failures[0]
    assert counts == (1, 1, 1)


def test_wrong_anchor_fails_and_right_anchor_passes(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[ok](b.md#hello-world) [bad](b.md#nope)\n",
            "b.md": "# Hello, World!\n",
        },
    )
    code, failures, _ = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert "#nope" in failures[0]


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("\u8cc7\u6e90\u9650\u5236", "\u8cc7\u6e90\u9650\u5236"),
        ("Pod \u6c92\u958b\u59cb\uff08Pending\uff09", "pod-\u6c92\u958b\u59cbpending"),
        ("Hello, World!", "hello-world"),
        ("snake_case and-dash", "snake_case-and-dash"),
        ("1. Numbered `code` **bold** [link](x.md)", "1-numbered-code-bold-link"),
    ],
)
def test_slug_rules(heading, slug):
    assert docs_i18n.slugify(heading) == slug


def test_chinese_heading_anchors(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": (
                "[1](b.md#\u8cc7\u6e90\u9650\u5236) [2](b.md#pod-\u6c92\u958b\u59cbpending) "
                "[3](b.md#%E8%B3%87%E6%BA%90%E9%99%90%E5%88%B6)\n"
            ),
            "b.md": "## \u8cc7\u6e90\u9650\u5236\n\n## Pod \u6c92\u958b\u59cb\uff08Pending\uff09\n",
        },
    )
    code, failures, counts = _run(tmp_path)
    assert (code, failures) == (0, [])
    assert counts[1] == 3


def test_duplicate_headings_get_numeric_suffix(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[1](b.md#usage) [2](b.md#usage-1) [3](b.md#usage-2) [4](b.md#usage-3)\n",
            "b.md": "# Usage\n## Usage\n### Usage\n",
        },
    )
    _, failures, _ = _run(tmp_path)
    assert len(failures) == 1
    assert "#usage-3" in failures[0]


def test_headings_in_code_fences_are_ignored(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[x](b.md#fake)\n",
            "b.md": "# Real\n\n```bash\n# fake\n```\n\n~~~\n# fake\n~~~\n",
        },
    )
    code, failures, _ = _run(tmp_path)
    assert code == 1
    assert "#fake" in failures[0]


def test_fence_closing_needs_matching_marker(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[x](b.md#after)\n",
            "b.md": "````\n```\n# inner\n````\n\n# After\n",
        },
    )
    assert _run(tmp_path)[0] == 0


def test_links_in_code_are_ignored(tmp_path):
    _write(
        tmp_path,
        {"a.md": "# A\n\n`[x](dead.md)` and ``[y](dead2.md)``\n\n```\n[z](dead3.md)\n```\n"},
    )
    code, failures, counts = _run(tmp_path)
    assert (code, failures) == (0, [])
    assert counts == (1, 0, 0)


def test_external_links_are_ignored(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[1](https://example.com/x.md) [2](mailto:a@b.c) "
            "[3](http://x.y#z) [4](//cdn.example.com/a)\n"
        },
    )
    code, _, counts = _run(tmp_path)
    assert code == 0
    assert counts[1] == 0


def test_same_file_anchors(tmp_path):
    _write(tmp_path, {"a.md": "# Top\n\n[ok](#top) [bad](#bottom)\n"})
    code, failures, _ = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert "#bottom" in failures[0]


def test_explicit_html_anchors_are_accepted(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[1](b.md#custom) [2](b.md#other)\n",
            "b.md": "# B\n\n<a id=\"custom\"></a>\n<a name='other'></a>\n",
        },
    )
    assert _run(tmp_path)[0] == 0


def test_image_targets_are_checked(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "![ok](img/a.svg) ![bad](img/missing.png)\n",
            "img/a.svg": "<svg/>",
        },
    )
    code, failures, _ = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert "missing.png" in failures[0]


def test_reference_style_definitions_and_titles(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": '[t](b.md "title") [r][ref]\n\n[ref]: missing.md\n',
            "b.md": "# B\n",
        },
    )
    code, failures, counts = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert failures[0].startswith("a.md:3:")
    assert counts[1] == 2


def test_url_encoded_paths_and_query(tmp_path):
    _write(tmp_path, {"a.md": "[x](my%20doc.md?plain=1#t)\n", "my doc.md": "# T\n"})
    assert _run(tmp_path)[0] == 0


def test_non_markdown_anchor_is_not_checked(tmp_path):
    _write(tmp_path, {"a.md": "[x](code.py#L10)\n", "code.py": "x = 1\n"})
    assert _run(tmp_path)[0] == 0


def test_empty_scan_still_prints_summary(tmp_path):
    code, failures, counts = _run(tmp_path)
    assert (code, failures, counts) == (0, [], (0, 0, 0))


def test_real_repo_has_no_dead_links():
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "links"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout
    scanned, checked, failures = (int(g) for g in SUMMARY.search(proc.stdout).groups())
    assert scanned > 0
    assert checked > 0
    assert failures == 0


def test_rulesync_sources_are_skipped(tmp_path):
    _write(tmp_path, {".rulesync/rules/a.md": "[x](./missing.md)\n", "b.md": "# B\n"})
    code, _, counts = _run(tmp_path)
    assert (code, counts) == (0, (1, 0, 0))


def test_parentheses_and_escapes_in_targets(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[x](guide(v2).md) [y](a\\_b.md) [z](guide(v3).md)\n",
            "guide(v2).md": "# G\n",
            "a_b.md": "# AB\n",
        },
    )
    code, failures, counts = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert "guide(v3).md" in failures[0]
    assert counts[1] == 3


def test_duplicate_suffix_skips_slugs_already_taken(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[1](b.md#foo-1-1) [2](b.md#foo-2)\n",
            "b.md": "# Foo\n# Foo\n# Foo-1\n",
        },
    )
    _, failures, _ = _run(tmp_path)
    assert len(failures) == 1
    assert "#foo-2" in failures[0]


def test_setext_headings_define_anchors(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "Top\n===\n\n[1](#top) [2](b.md#install) [3](b.md#usage-notes)\n",
            "b.md": "Install\n=======\n\nUsage notes\n---\n",
        },
    )
    code, failures, _ = _run(tmp_path)
    assert (code, failures) == (0, [])


def test_html_entities_in_headings(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[ok](b.md#a--b) [bad](b.md#a-amp-b)\n",
            "b.md": "# A &amp; B\n",
        },
    )
    _, failures, _ = _run(tmp_path)
    assert len(failures) == 1
    assert "#a-amp-b" in failures[0]


def test_fences_inside_blockquotes_and_lists_are_ignored(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": (
                "> ```\n> [x](missing.md)\n> ```\n\n"
                "1. step\n\n    ```bash\n    [y](missing2.md)\n    ```\n"
            ),
        },
    )
    code, failures, counts = _run(tmp_path)
    assert (code, failures) == (0, [])
    assert counts == (1, 0, 0)


def test_code_spans_across_lines_are_ignored(tmp_path):
    _write(tmp_path, {"a.md": "`example\n[x](missing.md)` and [y](gone.md)\n"})
    _, failures, counts = _run(tmp_path)
    assert len(failures) == 1
    assert "gone.md" in failures[0]
    assert counts[1] == 1


def test_reference_definition_target_on_next_line(tmp_path):
    _write(tmp_path, {"a.md": "[x][ref]\n\n[ref]:\n  missing.md\n"})
    code, failures, counts = _run(tmp_path)
    assert code == 1
    assert len(failures) == 1
    assert failures[0].startswith("a.md:3:")
    assert counts[1] == 1


def test_encoded_separators_stay_in_the_path(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[x](guide%23old.md) [y](q%3Fa.md#t)\n",
            "guide#old.md": "# Old\n",
            "q?a.md": "# T\n",
        },
    )
    code, failures, _ = _run(tmp_path)
    assert (code, failures) == (0, [])


def test_explicit_html_anchors_are_case_sensitive(tmp_path):
    _write(
        tmp_path,
        {
            "a.md": "[ok](b.md#Custom) [bad](b.md#custom)\n",
            "b.md": '# B\n\n<a id="Custom"></a>\n',
        },
    )
    _, failures, _ = _run(tmp_path)
    assert len(failures) == 1
    assert "#custom" in failures[0]
