"""程式、設定與文件引用的 docs/ 文件與章節都要存在，章節標題一字不差。

引用的寫法是「路徑〈章節〉」：docs/spec/ci-runner.zh-TW.md〈資源上限〉，或在 docs/ 裡只寫檔名
runner-pool.zh-TW.md〈全部移除〉。步驟書的 ## 標題帶編號（「11. 全部移除」），引用時不寫編號。
不緊貼路徑的引用（模板註解裡的〈資源上限〉、測試 docstring 裡的 spec〈驗證到哪裡〉）掃不到，
列在 REQUIRED_SECTIONS 另外鎖住。

文件搬到雙語結構的過渡期同時接受兩種章節引用：「路徑〈章節〉」與「路徑#anchor」
（docs/spec/ci-runner.zh-TW.md#資源上限）。anchor 照 GitHub 的規則由標題算出來，
跟 scripts/docs_i18n.py 的連結檢查用同一份實作。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest
from helpers import ROOT, git

DOC_DIRS = ("spec", "adr", "operations", "getting-started", "concepts", "contributing")
_DIRS = "|".join(DOC_DIRS)
PATH_REF = re.compile(rf"docs/(?:{_DIRS})/[\w.-]+\.md")
SECTION_REF = re.compile(rf"((?:docs/(?:{_DIRS})/)?[\w.-]+\.md)〈([^〉]+)〉")
ANCHOR_REF = re.compile(rf"(docs/(?:{_DIRS})/[\w.-]+\.md)#([\w%-]+)")
HEADING = re.compile(r"^#{1,6}\s+(?:\d+\.\s+)?(.+?)\s*$")
# 過渡清單用英文頁的路徑指名還沒成對的頁面，那些頁面可以不存在
TRANSITION_LIST = "docs/.i18n-pending"
# 測試與治理腳本裡造出來的假路徑，不是真的引用
FAKE_DIRS = ("docs/prd/", "docs/reports/", "docs/plans/")

# 不緊貼路徑的引用：程式與模板註解、測試 docstring 用到的章節
REQUIRED_SECTIONS = {
    "docs/spec/ci-runner.zh-TW.md": (
        "共用一池與 listener",
        "每個 repo 的上限",
        "權限分開",
        "runner Pod 的隔離",
        "資源上限",
        "runner Pod 的網路",
        "部署與註冊",
        "回退到 GitHub-hosted",
        "隔離的自我檢查",
        "workflow 的測試擋住什麼",
        "叢集裡的物件",
        "驗證到哪裡",
    ),
    "docs/spec/observability.zh-TW.md": (
        "CI 的告警與 dashboard",
        "Grafana 的 dashboard 與告警 sidecar",
        "CI 內容的部署與移除",
    ),
    "docs/operations/runner-pool.zh-TW.md": (
        "跑隔離的自我檢查",
        "全部移除",
        "runner Pod 建不起來或卡住",
    ),
}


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
        if name == TRANSITION_LIST:
            continue  # 它列的是「可能還不存在」的頁面，不是引用
        files.append(path)
    return files


def _headings(path: Path) -> set[str]:
    found = set()
    in_code = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not in_code and (match := HEADING.match(line)):
            # 標題尾端的施工標籤不算標題的一部分
            found.add(re.sub(r"\s*`\[待實作: [^\]]+\]`$", "", match.group(1)))
    return found


def _resolve(ref: str) -> Path | None:
    if ref.startswith("docs/"):
        return ROOT / ref
    matches = [p for d in DOC_DIRS for p in (ROOT / "docs" / d).glob(ref)]
    return matches[0] if len(matches) == 1 else None


def _references() -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
    """（檔案引用, 章節引用）：每筆帶著出處 rel/path:line。"""
    paths, sections = [], []
    for path in _tracked_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        where = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(text.splitlines(), 1):
            for match in PATH_REF.finditer(line):
                paths.append((f"{where}:{number}", match.group(0)))
            for match in SECTION_REF.finditer(line):
                sections.append((f"{where}:{number}", match.group(1), match.group(2)))
    return paths, sections


def test_every_referenced_doc_exists() -> None:
    paths, _ = _references()
    missing = [f"{where} -> {ref}" for where, ref in paths if not (ROOT / ref).is_file()]
    print(f"掃到 {len(paths)} 個文件引用，不存在的 {len(missing)} 個")
    assert len(paths) >= 30
    assert missing == []


def test_every_referenced_section_exists() -> None:
    _, sections = _references()
    checked, missing = 0, []
    for where, ref, section in sections:
        if ref.startswith(FAKE_DIRS) or ref in {"CLAUDE.md", "README.md"}:
            continue
        path = _resolve(ref)
        if path is None:
            # 不在 docs/ 底下的 .md（例如 PRD 的〈驗收條件〉這種泛稱）不檢查
            continue
        checked += 1
        if not path.is_file() or section not in _headings(path):
            missing.append(f"{where} -> {ref}〈{section}〉")
    print(f"掃到 {len(sections)} 個章節引用，檢查 {checked} 個，找不到的 {len(missing)} 個")
    assert checked >= 20
    assert missing == []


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
    """過渡期可能還沒有任何 #anchor 引用（B 批次才會把〈〉換掉），所以只印數量，不設下限。"""
    refs = _anchor_references()
    missing = [
        f"{where} -> {ref}#{anchor}"
        for where, ref, anchor in refs
        if not _anchor_exists(ROOT / ref, anchor)
    ]
    print(f"掃到 {len(refs)} 個 #anchor 引用，找不到的 {len(missing)} 個")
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


@pytest.mark.parametrize(("doc", "sections"), sorted(REQUIRED_SECTIONS.items()))
def test_sections_named_without_a_path_exist(doc: str, sections: tuple[str, ...]) -> None:
    headings = _headings(ROOT / doc)
    assert [s for s in sections if s not in headings] == []


def test_the_heading_match_strips_runbook_numbers_and_tags(tmp_path: Path) -> None:
    """負面對照：編號與施工標籤不算標題；程式區塊裡的 # 不是標題。"""
    sample = tmp_path / "x.md"
    sample.write_text(
        "# 標題\n## 11. 全部移除\n### 某節 `[待實作: 2026-01-01-x]`\n```\n# 不是標題\n```\n",
        encoding="utf-8",
    )
    assert _headings(sample) == {"標題", "全部移除", "某節"}
