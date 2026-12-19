"""Every docs/ file and section referenced from code, config and docs must exist, with the section
title matching exactly.

A section reference is written "path#anchor": docs/spec/ci-runner.md#resource-limits. The anchor is
computed from the heading
by GitHub's rules, with the same implementation as the link check in scripts/docs_i18n.py.

The old angle-bracket section notation is retired: not one may remain within the scan scope.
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
# the left angle bracket, written as an escape so this file does not get scanned by itself
SECTION_MARK = "\u3008"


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
    """File references: each carries its source as rel/path:line."""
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
    print(f"found {len(paths)} doc references, {len(missing)} missing")
    assert len(paths) >= 30
    assert missing == []


def test_no_section_references_in_the_old_angle_bracket_style() -> None:
    """The angle-bracket section notation has been fully replaced by #anchor."""
    scanned, found = 0, []
    for path in _tracked_text_files():
        where = path.relative_to(ROOT).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        found += [
            f"{where}:{n}" for n, line in enumerate(text.splitlines(), 1) if SECTION_MARK in line
        ]
    print(f"scanned {scanned} files, {len(found)} lines contain an angle bracket")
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
    """docs/spec/ci-runner.md now uses #anchor throughout, so the count only grows.

    The lower bound catches a broken regex that finds nothing.
    """
    refs = _anchor_references()
    missing = [
        f"{where} -> {ref}#{anchor}"
        for where, ref, anchor in refs
        if not _anchor_exists(ROOT / ref, anchor)
    ]
    print(f"found {len(refs)} #anchor references, {len(missing)} not found")
    assert len(refs) >= 30
    assert missing == []


def test_the_anchor_check_accepts_real_slugs_and_rejects_wrong_ones(tmp_path: Path) -> None:
    """Negative control: Chinese headings, the -1 suffix for duplicate headings, and numbering
    follow GitHub's rules; a wrong anchor must be caught."""
    sample = tmp_path / "x.md"
    sample.write_text(
        "# \u6a19\u984c\n## Resource limits\n"
        "## \u8cc7\u6e90\u4e0a\u9650\n## \u8cc7\u6e90\u4e0a\u9650\n",
        encoding="utf-8",
    )
    assert _anchor_exists(sample, "resource-limits")
    assert _anchor_exists(sample, "\u8cc7\u6e90\u4e0a\u9650")
    assert _anchor_exists(sample, "\u8cc7\u6e90\u4e0a\u9650-1")
    assert not _anchor_exists(sample, "resource-limit")
    assert not _anchor_exists(sample, "\u8cc7\u6e90\u4e0a\u9650-2")
    assert not _anchor_exists(tmp_path / "missing.md", "x")
    sample_ref = "docs/spec/ci-runner.zh-TW.md#\u8cc7\u6e90\u4e0a\u9650"
    assert ANCHOR_REF.search(f"see [`x`]({sample_ref})").groups() == (
        "docs/spec/ci-runner.zh-TW.md",
        "\u8cc7\u6e90\u4e0a\u9650",
    )
