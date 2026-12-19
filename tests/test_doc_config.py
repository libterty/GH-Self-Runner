"""The configuration reference in docs/configuration/ matches group_vars and the local inventory.

Each page lists variables in tables whose first column is "Variable" (translated on the zh-TW page).
The second column says what the values are compared with:
- "Default" (translated on the zh-TW page): group_vars/all/*.yml
- "Value in `local`" (translated on the zh-TW page): inventories/local/group_vars/local.yml

A Variable cell is one code span; a dotted name (`a.b.c`) walks into a dict. A value cell that
is exactly one code span is compared: it must equal str(value), or parse as YAML to the same
value. Any other value cell is prose and is not compared, but the variable must still exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import GROUP_VARS, INVENTORIES, ROOT, load_yaml

CONFIG_DOCS = ROOT / "docs" / "configuration"
VARIABLE_HEADERS = {"Variable", "\u8b8a\u6578"}  # zh-TW header
DEFAULT_HEADERS = {"Default", "\u9810\u8a2d\u503c"}
LOCAL_HEADERS = {"Value in `local`", "`local` \u7684\u503c"}
SINGLE_CODE_SPAN = re.compile(r"^`([^`]+)`$")
MISSING = object()


@dataclass(frozen=True)
class Row:
    where: str
    kind: str  # "default" or "local"
    variable: str
    value: str


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def parse_rows(path: Path) -> list[Row]:
    """Rows of every Variable table in one page."""
    rows: list[Row] = []
    kind: str | None = None
    lines = path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, 1):
        if not line.startswith("|"):
            kind = None
            continue
        cells = _cells(line)
        if kind is None:
            if cells[0] in VARIABLE_HEADERS and len(cells) >= 2:
                if cells[1] in DEFAULT_HEADERS:
                    kind = "default"
                elif cells[1] in LOCAL_HEADERS:
                    kind = "local"
            continue
        if set(line.replace("|", "").strip()) <= set("-: "):
            continue  # the separator row
        variable = SINGLE_CODE_SPAN.match(cells[0])
        assert variable, f"{path.name}:{number}: the Variable cell must be one code span"
        rows.append(Row(f"{path.name}:{number}", kind, variable.group(1), cells[1]))
    return rows


def lookup(variables: dict[str, Any], dotted: str) -> Any:
    value: Any = variables
    for key in dotted.split("."):
        if not isinstance(value, dict) or key not in value:
            return MISSING
        value = value[key]
    return value


def matches(cell: str, value: Any) -> bool:
    code = SINGLE_CODE_SPAN.match(cell)
    if not code:
        return True  # prose: only the variable's existence is checked
    literal = code.group(1)
    if literal == str(value):
        return True
    try:
        return yaml.safe_load(literal) == value
    except yaml.YAMLError:
        return False


def group_vars_all() -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for path in sorted(GROUP_VARS.glob("*.yml")):
        merged.update(load_yaml(path) or {})
    return merged


def local_overrides() -> dict[str, Any]:
    return load_yaml(INVENTORIES / "local" / "group_vars" / "local.yml")


def english_pages() -> list[Path]:
    return sorted(p for p in CONFIG_DOCS.glob("*.md") if not p.name.endswith(".zh-TW.md"))


def all_pages() -> list[Path]:
    return sorted(CONFIG_DOCS.glob("*.md"))


def _documented(kind: str) -> set[str]:
    rows = [row for page in english_pages() for row in parse_rows(page)]
    return {row.variable for row in rows if row.kind == kind}


def test_pages_exist() -> None:
    names = {p.name for p in english_pages()}
    assert names == {"inventory.md", "runner-pool.md", "observability.md", "secrets.md"}


@pytest.mark.parametrize("page", all_pages(), ids=lambda p: p.name)
def test_documented_values_match_the_yaml(page: Path) -> None:
    sources = {"default": group_vars_all(), "local": local_overrides()}
    rows = parse_rows(page)
    wrong = []
    for row in rows:
        value = lookup(sources[row.kind], row.variable)
        if value is MISSING:
            wrong.append(f"{row.where}: {row.variable} does not exist ({row.kind})")
        elif not matches(row.value, value):
            wrong.append(f"{row.where}: {row.variable} is {value!r}, the page says {row.value}")
    print(f"{page.name}: {len(rows)} rows checked, {len(wrong)} wrong")
    assert wrong == []


@pytest.mark.parametrize("page", english_pages(), ids=lambda p: p.name)
def test_both_languages_list_the_same_values(page: Path) -> None:
    def table(path: Path) -> list[tuple[str, str, str]]:
        return [
            (r.kind, r.variable, r.value if SINGLE_CODE_SPAN.match(r.value) else "(prose)")
            for r in parse_rows(path)
        ]

    zh = page.with_name(page.name.removesuffix(".md") + ".zh-TW.md")
    assert table(page) == table(zh)


def test_every_default_is_documented() -> None:
    documented = _documented("default")
    covered = {name.split(".")[0] for name in documented}
    missing = sorted(set(group_vars_all()) - covered)
    print(f"{len(group_vars_all())} variables in group_vars/all, {len(missing)} undocumented")
    assert missing == []


def test_every_local_override_is_documented() -> None:
    covered = {name.split(".")[0] for name in _documented("local")}
    missing = sorted(set(local_overrides()) - covered)
    assert missing == []


def test_the_parser_compares_and_rejects(tmp_path: Path) -> None:
    """Negative control: a wrong default, a missing key and a prose cell."""
    page = tmp_path / "x.md"
    page.write_text(
        "| Variable | Default | Description |\n|---|---|---|\n"
        "| `a.b` | `15s` | x |\n| `c` | `[1, 2]` | x |\n| `d` | see below | x |\n\n"
        "| Variable | Value in `local` | Why |\n|---|---|---|\n| `e` | `None` | x |\n",
        encoding="utf-8",
    )
    rows = parse_rows(page)
    assert [(r.kind, r.variable) for r in rows] == [
        ("default", "a.b"),
        ("default", "c"),
        ("default", "d"),
        ("local", "e"),
    ]
    data = {"a": {"b": "15s"}, "c": [1, 2], "e": "None"}
    assert all(lookup(data, r.variable) is not MISSING for r in rows if r.variable != "d")
    assert lookup(data, "a.x") is MISSING
    assert matches("`15s`", "15s")
    assert matches("`[1, 2]`", [1, 2])
    assert matches("`{{ playbook_dir }}/x`", "{{ playbook_dir }}/x")
    assert not matches("`[1, 3]`", [1, 2])
    assert not matches("`16s`", "15s")
    assert matches("see below", "anything")
