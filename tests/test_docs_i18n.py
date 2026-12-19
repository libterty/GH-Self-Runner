"""scripts/docs_i18n.py links：Markdown 相對連結與 anchor 檢查。

fixture 放在 tmp 目錄（沒有 git），用 --root 指過去；最後一個測試跑真實的 repo。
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
        ("資源限制", "資源限制"),
        ("Pod 沒開始（Pending）", "pod-沒開始pending"),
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
                "[1](b.md#資源限制) [2](b.md#pod-沒開始pending) "
                "[3](b.md#%E8%B3%87%E6%BA%90%E9%99%90%E5%88%B6)\n"
            ),
            "b.md": "## 資源限制\n\n## Pod 沒開始（Pending）\n",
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
