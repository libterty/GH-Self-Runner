"""Guard: every git-tracked text file is English-only.

zh-TW content lives only in the places listed in ALLOWED below. Anything else that contains CJK
characters or CJK / full-width punctuation fails, with file:line in the message. Tests that need
CJK input data write it with \\u escapes instead of literal characters.
"""

from __future__ import annotations

import re
import subprocess
from fnmatch import fnmatchcase

from helpers import ROOT

# CJK ideographs (incl. extension A and compatibility), CJK symbols and punctuation (U+3000-303F),
# kana and hangul, and half/full-width forms (U+FF00-FFEF).
CJK = re.compile(
    "[\u2e80-\u2fdf\u3000-\u30ff\u3100-\u312f\u3400-\u4dbf\u4e00-\u9fff"
    "\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]"
)

# The link text of the language switch line on every English page (the name of the language in
# zh-TW, followed by the link target).
# Removed before scanning, so it is the only CJK an English page may carry.
SWITCH_LINK = "[\u7e41\u9ad4\u4e2d\u6587]("

ALLOWED = {
    # The zh-TW translations themselves.
    "*.zh-TW.md": "zh-TW page pairs",
    # The translation skill and its rulesync-generated copies describe zh-TW writing rules.
    ".rulesync/skills/zh-tw-translation/*": "zh-TW translation skill (source)",
    ".claude/skills/zh-tw-translation/*": "zh-TW translation skill (generated copy)",
    ".cursor/skills/zh-tw-translation/*": "zh-TW translation skill (generated copy)",
    # The English glossary is the English-to-zh-TW term table.
    "docs/concepts/glossary.md": "English <-> zh-TW term table",
    # These scripts emit the zh-TW index tables and match zh-TW headings.
    "scripts/docs_i18n.py": "writes zh-TW switch lines",
    "scripts/docs-governance-*.sh": "generate zh-TW index tables and match zh-TW headings",
}


def _tracked_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def _allowed(path: str) -> bool:
    return any(fnmatchcase(path, pattern) for pattern in ALLOWED)


def _read_text(path: str) -> str | None:
    file = ROOT / path
    if not file.is_file():  # deleted in the working tree, or a submodule entry
        return None
    data = file.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def test_tracked_tree_is_english_only():
    scanned = 0
    offenders: list[str] = []
    for path in _tracked_files():
        if _allowed(path):
            continue
        text = _read_text(path)
        if text is None:
            continue
        scanned += 1
        for number, line in enumerate(text.splitlines(), start=1):
            if CJK.search(line.replace(SWITCH_LINK, "")):
                offenders.append(f"{path}:{number}: {line.strip()[:80]}")
    print(f"english-only guard: scanned {scanned} files, {len(offenders)} offending lines")
    assert scanned > 0
    assert not offenders, "non-English text found:\n" + "\n".join(offenders)
