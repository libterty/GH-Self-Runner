"""程式、設定與文件引用的 docs/ 文件與章節都要存在，章節標題一字不差。

引用的寫法是「路徑〈章節〉」：docs/spec/ci-runner.md〈資源上限〉，或在 docs/ 裡只寫檔名
runbook-ci-runner.md〈全部移除〉。runbook 的 ## 標題帶編號（「11. 全部移除」），引用時不寫編號。
不緊貼路徑的引用（模板註解裡的〈資源上限〉、測試 docstring 裡的 spec〈驗證到哪裡〉）掃不到，
列在 REQUIRED_SECTIONS 另外鎖住。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from helpers import ROOT, git

DOC_DIRS = ("spec", "runbook", "guide", "adr")
PATH_REF = re.compile(r"docs/(?:spec|runbook|guide|adr)/[\w.-]+\.md")
SECTION_REF = re.compile(r"((?:docs/(?:spec|runbook|guide|adr)/)?[\w.-]+\.md)〈([^〉]+)〉")
HEADING = re.compile(r"^#{1,6}\s+(?:\d+\.\s+)?(.+?)\s*$")
# 測試與治理腳本裡造出來的假路徑，不是真的引用
FAKE_DIRS = ("docs/PRD/", "docs/reports/", "docs/plans/")

# 不緊貼路徑的引用：程式與模板註解、測試 docstring 用到的章節
REQUIRED_SECTIONS = {
    "docs/spec/ci-runner.md": (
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
    "docs/spec/observability.md": (
        "CI 的告警與 dashboard",
        "Grafana 的 dashboard 與告警 sidecar",
        "CI 內容的部署與移除",
    ),
    "docs/runbook/runbook-ci-runner.md": (
        "跑隔離的自我檢查",
        "全部移除",
        "runner Pod 建不起來或卡住",
    ),
}


def _tracked_text_files() -> list[Path]:
    names = git("ls-files", "--cached", "--others", "--exclude-standard").stdout.split("\n")
    files = []
    for name in filter(None, names):
        path = ROOT / name
        if path.suffix in {".png", ".svg", ".lock", ".sum"} or not path.is_file():
            continue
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
    assert checked >= 10  # comment references became English prose, so the count dropped
    assert missing == []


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
