#!/usr/bin/env python3
"""Documentation tooling for the Markdown docs (standard library only).

Subcommands:
  links   Check every relative Markdown link and image target, including #anchors.
  check   Check the bilingual page pairs: counterpart exists, switch line, link rules, same
          structure, and (with a base ref, --staged, or the working tree) both sides changed.

Usage: python3 scripts/docs_i18n.py links [--root DIR]
       python3 scripts/docs_i18n.py check [<base>] [--staged] [--root DIR]
"""

from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[1]
# docs/reports and docs/plans are untracked working directories. .rulesync/ holds sources that
# are copied elsewhere (for example into CLAUDE.md), so their links are written relative to the
# generated copy; the copies are checked at their real location.
SKIP_PREFIXES = ("docs/reports/", "docs/plans/", ".rulesync/")

# Blockquote markers in front of a line; stripped before looking for fences and headings.
QUOTE_PREFIX = re.compile(r"^(?: {0,3}>[ ]?)+")
# A fence may sit inside a list item, so any indentation and an optional list marker are allowed.
FENCE = re.compile(r"^\s*(?:(?:[-*+]|\d{1,9}[.)])\s+)?(`{3,}|~{3,})(.*)$")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
# A code span: a backtick run closed by a run of the same length (may span lines in a paragraph).
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
REF_DEFINITION = re.compile(r"^ {0,3}\[([^\]]+)\]:[ \t]*(?:\n[ \t]*)?(<[^>\n]*>|\S+)", re.MULTILINE)
# `![alt][label]`, `![label][]` and `![label]`: the label that names the image's definition.
IMAGE_REFERENCE = re.compile(r"!\[([^\]]*)\](?:\[([^\]]*)\])?(?!\()")
HTML_ANCHOR = re.compile(r"""<a\s[^>]*?\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
SCHEME = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
MD_LINK_IN_HEADING = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
HTML_TAG = re.compile(r"<[^>]+>")
MD_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
PATH_END = re.compile(r"[?#]")


@dataclass(frozen=True)
class Link:
    line: int
    target: str
    image: bool = False


@dataclass(frozen=True)
class Parsed:
    """What one Markdown file contributes: its links and the anchors it defines.

    Heading slugs are lowercase; explicit HTML anchors keep their case and match exactly.
    """

    links: list[Link]
    slugs: set[str]
    explicit: set[str]


def slugify(heading: str) -> str:
    """GitHub's heading slug, without the duplicate suffix."""
    text = MD_LINK_IN_HEADING.sub(r"\1", heading)
    text = html.unescape(HTML_TAG.sub("", text)).lower()
    kept = [c for c in text if _keeps_in_slug(c)]
    return "".join(kept).replace(" ", "-")


def _keeps_in_slug(char: str) -> bool:
    if char in "-_ ":
        return True
    return unicodedata.category(char)[0] in "LNM"


def _unique_slugs(headings: list[str]) -> set[str]:
    """Number duplicates like github-slugger: skip any suffix an earlier heading already took."""
    occurrences: dict[str, int] = {}
    for heading in headings:
        base = slugify(heading)
        slug = base
        while slug in occurrences:
            occurrences[base] += 1
            slug = f"{base}-{occurrences[base]}"
        occurrences[slug] = 0
    return set(occurrences)


def _fence_toggle(line: str, open_fence: str | None) -> str | None:
    """Return the fence marker still open after this line (None when outside a fence)."""
    match = FENCE.match(line)
    if not match:
        return open_fence
    marker, rest = match.groups()
    if open_fence is None:
        # A backtick fence's info string cannot contain backticks (that is inline code).
        return None if marker[0] == "`" and "`" in rest else marker
    closes = marker[0] == open_fence[0] and len(marker) >= len(open_fence)
    return None if closes and not rest.strip() else open_fence


def _prose_lines(text: str) -> list[str]:
    """Lines outside code fences with blockquote markers removed; fenced lines become blank."""
    prose: list[str] = []
    open_fence: str | None = None
    for line in text.splitlines():
        body = QUOTE_PREFIX.sub("", line)
        was_open = open_fence is not None
        open_fence = _fence_toggle(body, open_fence)
        prose.append("" if was_open or open_fence is not None else body)
    return prose


def _headings(prose: list[str]) -> list[tuple[int, str]]:
    """(level, text) of ATX (#) and setext (underlined with = or -) headings, in order."""
    headings: list[tuple[int, str]] = []
    paragraph: list[str] = []
    for line in prose:
        atx = HEADING.match(line)
        if not line.strip() or atx:
            paragraph = []
            if atx:
                headings.append((len(atx.group(1)), atx.group(2)))
        elif paragraph and SETEXT_UNDERLINE.match(line):
            level = 1 if line.lstrip().startswith("=") else 2
            headings.append((level, " ".join(p.strip() for p in paragraph)))
            paragraph = []
        else:
            paragraph.append(line)
    return headings


def _paragraphs(prose: list[str]) -> list[tuple[int, str]]:
    """(first line number, text) for each run of non-blank lines."""
    blocks: list[tuple[int, str]] = []
    start, current = 0, []
    for number, line in enumerate([*prose, ""], start=1):
        if line.strip():
            if not current:
                start = number
            current.append(line)
        elif current:
            blocks.append((start, "\n".join(current)))
            current = []
    return blocks


def _blank_code_spans(text: str) -> str:
    """Remove code spans but keep their newlines so line numbers stay put."""
    return CODE_SPAN.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def _is_image(line: str, close: int) -> bool:
    """True when the `]` at `close` ends the text of an image (`![alt](...)`)."""
    depth = 1
    for k in range(close - 1, -1, -1):
        if line[k] == "]":
            depth += 1
        elif line[k] == "[":
            depth -= 1
            if depth == 0:
                return k > 0 and line[k - 1] == "!"
    return False


def _inline_targets(line: str) -> list[tuple[str, bool]]:
    """(target, is image) of inline links and images: `](target ...)`, balanced parentheses."""
    targets: list[tuple[str, bool]] = []
    i = line.find("](")
    while i >= 0:
        image = _is_image(line, i)
        j = i + 2
        while j < len(line) and line[j] in " \t":
            j += 1
        if line.startswith("<", j) and ">" in line[j:]:
            end = line.index(">", j)
            targets.append((line[j : end + 1], image))
        else:
            end, depth = j, 0
            while end < len(line) and line[end] not in " \t":
                char = line[end]
                if char == "\\":
                    end += 1
                elif char == "(":
                    depth += 1
                elif char == ")":
                    if depth == 0:
                        break
                    depth -= 1
                end += 1
            targets.append((line[j:end], image))
        i = line.find("](", end)
    return targets


def parse_markdown(text: str) -> Parsed:
    prose = _prose_lines(text)
    links: list[Link] = []
    explicit: set[str] = set()
    paragraphs = [(start, _blank_code_spans(p)) for start, p in _paragraphs(prose)]
    image_labels = {
        _label(m.group(2) or m.group(1))
        for _, stripped in paragraphs
        for m in IMAGE_REFERENCE.finditer(stripped)
    }
    for start, stripped in paragraphs:
        for offset, line in enumerate(stripped.split("\n")):
            explicit.update(HTML_ANCHOR.findall(line))
            links.extend(
                Link(start + offset, _clean(t), image) for t, image in _inline_targets(line)
            )
        for definition in REF_DEFINITION.finditer(stripped):
            line = start + stripped.count("\n", 0, definition.start())
            image = _label(definition.group(1)) in image_labels
            links.append(Link(line, _clean(definition.group(2)), image))
    return Parsed(links, _unique_slugs([t for _, t in _headings(prose)]), explicit)


def _label(text: str) -> str:
    """Reference labels match case-insensitively with whitespace collapsed."""
    return " ".join(text.split()).casefold()


def _is_local(target: str) -> bool:
    return bool(target) and not SCHEME.match(target)


def _clean(target: str) -> str:
    """Drop <angle brackets> and undo Markdown backslash escapes."""
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    return MD_ESCAPE.sub(r"\1", target)


def list_markdown(root: Path, staged: bool = False) -> list[str]:
    """Tracked Markdown files as repo-relative POSIX paths (git when available).

    staged: the index decides what exists, so a file deleted or added only in the working tree
    does not count.
    """
    if (root / ".git").exists():
        out = subprocess.run(
            ["git", "ls-files", "-z", "*.md"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        names = [n for n in out.split("\0") if n]
    else:
        names = [p.relative_to(root).as_posix() for p in root.rglob("*.md")]
    kept = [
        n for n in names if not n.startswith(SKIP_PREFIXES) and (staged or (root / n).is_file())
    ]
    return sorted(kept)


def _resolve(root: Path, source: str, path_part: str) -> Path:
    if path_part.startswith("/"):
        return root / path_part.lstrip("/")
    return (root / source).parent / path_part


def _check_link(root: Path, source: str, link: Link, parsed: dict[str, Parsed]) -> str | None:
    """Return a failure message, or None when the link is fine (or not ours to check)."""
    # Split on the literal ? and # first, then decode, so %23 and %3F stay part of the file name.
    path_part = unquote(PATH_END.split(link.target, maxsplit=1)[0])
    anchor = unquote(link.target.partition("#")[2])
    target = _resolve(root, source, path_part) if path_part else root / source
    if not target.exists():
        return f"dead link: {link.target} (no such file or directory)"
    if not anchor or target.suffix != ".md" or not target.is_file():
        return None
    defined = _parsed_of(root, target, parsed)
    if anchor not in defined.explicit and anchor.lower() not in defined.slugs:
        return (
            f"dead anchor: {link.target} (no heading or anchor '{anchor}' in {_rel(root, target)})"
        )
    return None


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _parsed_of(root: Path, target: Path, parsed: dict[str, Parsed]) -> Parsed:
    key = _rel(root, target)
    if key not in parsed:
        parsed[key] = parse_markdown(target.read_text(encoding="utf-8"))
    return parsed[key]


def check_links(root: Path) -> tuple[int, int, list[str]]:
    """Return (files scanned, links checked, failure lines)."""
    files = list_markdown(root)
    parsed: dict[str, Parsed] = {}
    failures: list[str] = []
    checked = 0
    for name in files:
        parsed[name] = parse_markdown((root / name).read_text(encoding="utf-8"))
        for link in parsed[name].links:
            if not _is_local(link.target):
                continue
            checked += 1
            message = _check_link(root, name, link, parsed)
            if message:
                failures.append(f"{name}:{link.line}: {message}")
    return len(files), checked, failures


def run_links(root: Path) -> int:
    scanned, checked, failures = check_links(root)
    for line in failures:
        print(line)
    print(f"docs links: scanned {scanned} files, checked {checked} links, {len(failures)} failures")
    return 1 if failures else 0


# ---- check: bilingual page pairs ----

ZH_SUFFIX = ".zh-TW.md"
PENDING_FILE = "docs/.i18n-pending"
ROOT_PAGES = ("README", "CONTRIBUTING", "examples/consumer-workflows/README")
# README and playbook under docs/prd/ are documentation pages; everything else there is a PRD.
PRD_PAGES = ("README", "playbook")
PLANNED_TAG = re.compile(r"`\[planned: [0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+\]`")
FRONTMATTER_FIELD = re.compile(r"^(status|date):[ \t]*(.*?)[ \t]*$")


def page_key(name: str) -> str:
    """The English path that names a page pair (a.zh-TW.md and a.md share the key a.md)."""
    return name[: -len(ZH_SUFFIX)] + ".md" if name.endswith(ZH_SUFFIX) else name


def _zh_of(key: str) -> str:
    return key[:-3] + ZH_SUFFIX


def _stem(key: str) -> str:
    return key.rsplit("/", 1)[-1][:-3]


def needs_pair(name: str) -> bool:
    """True for pages that exist in both languages (the scope and exemptions of the plan)."""
    key = page_key(name)
    base = key.rsplit("/", 1)[-1]
    if base.startswith("_template"):
        return False
    if key.startswith("docs/"):
        return not (key.startswith("docs/prd/") and base[:-3] not in PRD_PAGES)
    return key[:-3] in ROOT_PAGES


def _read_index(root: Path, name: str) -> str | None:
    """Content of `name` as staged, or None when the index has no such file."""
    proc = subprocess.run(["git", "show", f":{name}"], cwd=root, capture_output=True, check=False)
    return proc.stdout.decode("utf-8") if proc.returncode == 0 else None


def read_pending(root: Path, staged: bool = False) -> set[str]:
    if staged:
        text = _read_index(root, PENDING_FILE)
    else:
        path = root / PENDING_FILE
        text = path.read_text(encoding="utf-8") if path.is_file() else None
    if text is None:
        return set()
    lines = (ln.strip() for ln in text.splitlines())
    return {ln for ln in lines if ln and not ln.startswith("#")}


def split_frontmatter(text: str) -> tuple[dict[str, str], list[str], int]:
    """(status/date fields, all lines, index of the first line after the frontmatter)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, lines, 0
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            fields = {}
            for line in lines[1:end]:
                match = FRONTMATTER_FIELD.match(line)
                if match:
                    fields[match.group(1)] = match.group(2).strip("\"'")
            return fields, lines, end + 1
    return {}, lines, 0  # an unclosed frontmatter is not one


def expected_switch_line(key: str, zh: bool) -> str:
    stem = _stem(key)
    return (
        f"[English](./{stem}.md) | **繁體中文**"
        if zh
        else f"**English** | [繁體中文](./{stem}{ZH_SUFFIX})"
    )


@dataclass(frozen=True)
class Shape:
    """What the two languages of a page must share."""

    headings: tuple[int, ...]
    fences: int
    images: tuple[str, ...]
    tags: frozenset[str]
    meta: tuple[tuple[str, str], ...]


def _count_fences(body: list[str]) -> int:
    count, open_fence = 0, None
    for line in body:
        after = _fence_toggle(QUOTE_PREFIX.sub("", line), open_fence)
        count += open_fence is None and after is not None
        open_fence = after
    return count


def shape_of(text: str) -> Shape:
    fields, lines, start = split_frontmatter(text)
    body = lines[start:]
    levels = [level for level, _ in _headings(_prose_lines("\n".join(body)))]
    images = sorted(link.target for link in parse_markdown("\n".join(body)).links if link.image)
    return Shape(
        tuple(levels.count(n) for n in range(1, 7)),
        _count_fences(body),
        tuple(images),
        frozenset(PLANNED_TAG.findall(text)),
        tuple(sorted(fields.items())),
    )


def _shape_differences(name: str, en_shape: Shape, zh_shape: Shape) -> list[str]:
    out = []
    if en_shape.headings != zh_shape.headings:
        out.append(
            f"{name}: heading counts differ (en {en_shape.headings}, zh {zh_shape.headings})"
        )
    if en_shape.fences != zh_shape.fences:
        out.append(
            f"{name}: fenced code block count differs (en {en_shape.fences}, zh {zh_shape.fences})"
        )
    if en_shape.images != zh_shape.images:
        out.append(f"{name}: image targets differ (en {en_shape.images}, zh {zh_shape.images})")
    if en_shape.tags != zh_shape.tags:
        out.append(
            f"{name}: planned tags differ (en {sorted(en_shape.tags)}, zh {sorted(zh_shape.tags)})"
        )
    if en_shape.meta != zh_shape.meta:
        out.append(
            f"{name}: frontmatter status/date differ (en {en_shape.meta}, zh {zh_shape.meta})"
        )
    return out


def _switch_failure(name: str, key: str, text: str) -> str | None:
    zh = name.endswith(ZH_SUFFIX)
    _, lines, start = split_frontmatter(text)
    want = expected_switch_line(key, zh)
    got = lines[start].rstrip() if start < len(lines) else ""
    if got == want:
        return None
    return f"{name}:{start + 1}: switch line must be `{want}` (first line, after any frontmatter)"


def _link_failures(root: Path, name: str, text: str, exists: Callable[[Path], bool]) -> list[str]:
    """English pages link English pages; zh-TW pages link .zh-TW.md wherever it exists.

    A page that has no English version yet (the transition list) can only be reached through its
    .zh-TW.md file, so an English page may link that one.
    """
    zh = name.endswith(ZH_SUFFIX)
    _, _, start = split_frontmatter(text)
    out = []
    for link in parse_markdown(text).links:
        if link.line == start + 1 or not _is_local(link.target):
            continue
        path_part = unquote(PATH_END.split(link.target, maxsplit=1)[0])
        if not path_part.endswith(".md"):
            continue
        target = _resolve(root, name, path_part)
        if (
            not zh
            and path_part.endswith(ZH_SUFFIX)
            and exists(target.with_name(target.name[: -len(ZH_SUFFIX)] + ".md"))
        ):
            out.append(
                f"{name}:{link.line}: link to {link.target} (English pages link English pages)"
            )
        elif (
            zh
            and not path_part.endswith(ZH_SUFFIX)
            and exists(target.with_name(target.name[:-3] + ZH_SUFFIX))
        ):
            out.append(
                f"{name}:{link.line}: link to {link.target} (a {ZH_SUFFIX} version exists, link it)"
            )
    return out


def _git_lines(root: Path, *args: str) -> list[str]:
    out = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout
    return [t for t in out.split("\0") if t]


def changed_paths(root: Path, base: str | None, staged: bool) -> set[str]:
    """Paths touched by the change, both ends of a rename included.

    base: git diff base...HEAD; staged: the index against HEAD; otherwise staged plus working
    tree against HEAD (tracked files only).
    """
    if base:
        args = ["diff", "--name-status", "-M", "-z", f"{base}...HEAD"]
    elif staged:
        args = ["diff", "--cached", "--name-status", "-M", "-z"]
    else:
        args = ["diff", "--name-status", "-M", "-z", "HEAD"]
    tokens = _git_lines(root, *args)
    paths: set[str] = set()
    i = 0
    while i < len(tokens):
        width = 3 if tokens[i][0] in "RC" else 2
        paths.update(tokens[i + 1 : i + width])
        i += width
    return paths


def list_pages(root: Path, staged: bool = False) -> list[str]:
    return [n for n in list_markdown(root, staged) if needs_pair(n)]


@dataclass(frozen=True)
class CheckResult:
    scanned: int
    pairs: int
    failures: list[str]


def check_pairs(root: Path, changed: set[str] | None, staged: bool = False) -> CheckResult:
    """staged: read existence, contents and the pending list from the index, not the disk."""
    pages = list_pages(root, staged)
    present = set(pages)
    pending = read_pending(root, staged)
    failures: list[str] = []
    if staged:
        index = set(list_markdown(root, staged=True))

        def exists(path: Path) -> bool:
            return _rel(root, path) in index

        texts = {n: _read_index(root, n) or "" for n in pages}
    else:
        exists = Path.is_file
        texts = {n: (root / n).read_text(encoding="utf-8") for n in pages}
    keys = sorted({page_key(n) for n in pages})
    checked = 0
    for key in keys:
        sides = [n for n in (key, _zh_of(key)) if n in present]
        both = len(sides) == 2
        is_pending = key in pending
        problems: list[str] = []
        if both:
            problems += filter(None, (_switch_failure(n, key, texts[n]) for n in sides))
            checked += 1
            shape_problems = _shape_differences(
                _zh_of(key), shape_of(texts[key]), shape_of(texts[_zh_of(key)])
            )
            if is_pending and not problems and not shape_problems:
                failures.append(f"{PENDING_FILE}: {key}: pair is complete, remove it from the list")
            if not is_pending:
                problems += shape_problems
        elif not is_pending:
            missing = _zh_of(key) if sides == [key] else key
            problems.append(f"{sides[0]}: missing counterpart {missing}")
        for name in sides:
            problems += _link_failures(root, name, texts[name], exists)
        failures += problems
    for entry in sorted(pending - {page_key(n) for n in pages}):
        failures.append(f"{PENDING_FILE}: {entry}: names no existing page")
    if changed is not None:
        failures += _sync_failures(changed, present, pending)
    return CheckResult(len(pages), checked, failures)


def _sync_failures(changed: set[str], present: set[str], pending: set[str]) -> list[str]:
    """One-sided changes: only pairs that still have both files (a missing side is reported)."""
    sides: dict[str, set[str]] = {}
    for path in changed:
        if needs_pair(path) and page_key(path) not in pending:
            sides.setdefault(page_key(path), set()).add(path)
    out = []
    for key in sorted(sides):
        zh_name = _zh_of(key)
        if key not in present or zh_name not in present or len(sides[key]) == 2:
            continue
        done = next(iter(sides[key]))
        other = zh_name if done == key else key
        out.append(f"{done} changed without {other} (change both languages together)")
    return out


def run_check(root: Path, base: str | None, staged: bool) -> int:
    changed: set[str] | None = None
    if (root / ".git").exists():
        try:
            changed = changed_paths(root, base, staged)
        except subprocess.CalledProcessError as error:
            print(
                f"cannot read the change from git: {error.stderr.strip() or error}", file=sys.stderr
            )
            return 2
    elif base or staged:
        print("--staged and a base ref need a git repository", file=sys.stderr)
        return 2
    result = check_pairs(root, changed, staged)
    for line in result.failures:
        print(line)
    print(
        f"docs i18n: scanned {result.scanned} files, checked {result.pairs} pairs, "
        f"{len(result.failures)} failures"
    )
    return 1 if result.failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Documentation checks for Markdown files.")
    sub = parser.add_subparsers(dest="command", required=True)
    links = sub.add_parser("links", help="check relative links, images and #anchors")
    links.add_argument("--root", type=Path, default=REPO_ROOT, help="repo root (default: this one)")
    check = sub.add_parser("check", help="check bilingual page pairs, switch lines and sync")
    check.add_argument("base", nargs="?", default="", help="git ref; compare base...HEAD")
    check.add_argument("--staged", action="store_true", help="compare the index with HEAD")
    check.add_argument("--root", type=Path, default=REPO_ROOT, help="repo root (default: this one)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "links":
        return run_links(args.root.resolve())
    if args.command == "check":
        return run_check(args.root.resolve(), args.base or None, args.staged)
    return 2  # unreachable: argparse enforces a known subcommand


if __name__ == "__main__":
    sys.exit(main())
