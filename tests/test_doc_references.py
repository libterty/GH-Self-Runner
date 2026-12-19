"""程式、設定與文件引用的 docs/ 文件與章節都要存在，章節標題一字不差。

章節引用的寫法是「路徑#anchor」：docs/spec/ci-runner.md#resource-limits。anchor 照 GitHub 的規則
由標題算出來，跟 scripts/docs_i18n.py 的連結檢查用同一份實作。

舊的角括號章節寫法已經廢除：掃描範圍內一個都不准留。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from urllib.parse import unquote

from helpers import ROOT, git

DOC_DIRS = (
    "spec",
    "adr",
    "operations",
    "getting-started",
    "concepts",
    "configuration",
    "contributing",
)
_DIRS = "|".join(DOC_DIRS)
PATH_REF = re.compile(rf"docs/(?:{_DIRS})/[\w.-]+\.md")
ANCHOR_REF = re.compile(rf"(docs/(?:{_DIRS})/[\w.-]+\.md)#([\w%-]+)")
# 角括號的掃描範圍排除這些：它們由 .rulesync 產生，還沒改成英文（C2 合併後移除這個排除）。
# until C2 lands
SECTION_MARK_EXCLUDED = (".rulesync/skills/", ".claude/skills/", ".cursor/skills/")
SECTION_MARK = "\u3008"  # 左角括號，用跳脫寫法免得這個檔案自己被掃到


def _load_docs_i18n():
    spec = importlib.util.spec_from_file_location("docs_i18n", ROOT / "scripts" / "docs_i18n.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("docs_i18n", module)
    spec.loader.exec_module(module)
    return module


docs_i18n = _load_docs_i18n()


def _tracked_text_files() -> list[Path]:
    names = git("ls-files", "--cached", "--others", "--exclude-standard").stdout.split("\n")
    files = []
    for name in filter(None, names):
        path = ROOT / name
        if path.suffix in {".png", ".svg", ".lock", ".sum"} or not path.is_file():
            continue
        files.append(path)
    return files


def _references() -> list[tuple[str, str]]:
    """檔案引用：每筆帶著出處 rel/path:line。"""
    paths = []
    for path in _tracked_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        where = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(text.splitlines(), 1):
            for match in PATH_REF.finditer(line):
                paths.append((f"{where}:{number}", match.group(0)))
    return paths


def test_every_referenced_doc_exists() -> None:
    paths = _references()
    missing = [f"{where} -> {ref}" for where, ref in paths if not (ROOT / ref).is_file()]
    print(f"掃到 {len(paths)} 個文件引用，不存在的 {len(missing)} 個")
    assert len(paths) >= 30
    assert missing == []


def test_no_section_references_in_the_old_angle_bracket_style() -> None:
    """角括號章節寫法已經全數換成 #anchor。"""
    scanned, found = 0, []
    for path in _tracked_text_files():
        where = path.relative_to(ROOT).as_posix()
        if where.startswith(SECTION_MARK_EXCLUDED):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        found += [
            f"{where}:{n}" for n, line in enumerate(text.splitlines(), 1) if SECTION_MARK in line
        ]
    print(f"掃了 {scanned} 個檔案，含角括號的 {len(found)} 行")
    assert scanned >= 100
    assert found == []


def _anchors_of(path: Path) -> tuple[set[str], set[str]]:
    parsed = docs_i18n.parse_markdown(path.read_text(encoding="utf-8"))
    return parsed.slugs, parsed.explicit


def _anchor_exists(path: Path, anchor: str) -> bool:
    if not path.is_file():
        return False
    slugs, explicit = _anchors_of(path)
    return anchor in explicit or unquote(anchor).lower() in slugs


def _anchor_references() -> list[tuple[str, str, str]]:
    found = []
    for path in _tracked_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        where = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(text.splitlines(), 1):
            for match in ANCHOR_REF.finditer(line):
                found.append((f"{where}:{number}", match.group(1), match.group(2)))
    return found


def test_every_referenced_anchor_exists() -> None:
    """docs/spec/ci-runner.md 已經全面改用 #anchor，數量只會變多。

    下限擋住 regex 寫壞而掃不到的情況。
    """
    refs = _anchor_references()
    missing = [
        f"{where} -> {ref}#{anchor}"
        for where, ref, anchor in refs
        if not _anchor_exists(ROOT / ref, anchor)
    ]
    print(f"掃到 {len(refs)} 個 #anchor 引用，找不到的 {len(missing)} 個")
    assert len(refs) >= 30
    assert missing == []


def test_the_anchor_check_accepts_real_slugs_and_rejects_wrong_ones(tmp_path: Path) -> None:
    """負面對照：中文標題、重複標題的 -1 後綴、編號要照 GitHub 的規則；寫錯的 anchor 要抓得到。"""
    sample = tmp_path / "x.md"
    sample.write_text("# 標題\n## Resource limits\n## 資源上限\n## 資源上限\n", encoding="utf-8")
    assert _anchor_exists(sample, "resource-limits")
    assert _anchor_exists(sample, "資源上限")
    assert _anchor_exists(sample, "資源上限-1")
    assert not _anchor_exists(sample, "resource-limit")
    assert not _anchor_exists(sample, "資源上限-2")
    assert not _anchor_exists(tmp_path / "missing.md", "x")
    sample_ref = "docs/spec/ci-runner.zh-TW.md#資源上限"
    assert ANCHOR_REF.search(f"見 [`x`]({sample_ref})").groups() == (
        "docs/spec/ci-runner.zh-TW.md",
        "資源上限",
    )
