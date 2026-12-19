#!/usr/bin/env python3
"""Documentation tooling for the Markdown docs (standard library only).

Subcommands:
  links   Check every relative Markdown link and image target, including #anchors.

Usage: python3 scripts/docs_i18n.py links [--root DIR]
"""

from __future__ import annotations

import argparse
import html
import re
import subprocess
import sys
import unicodedata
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
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
SETEXT_UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
# A code span: a backtick run closed by a run of the same length (may span lines in a paragraph).
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
REF_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:[ \t]*(?:\n[ \t]*)?(<[^>\n]*>|\S+)", re.MULTILINE)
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


def _headings(prose: list[str]) -> list[str]:
    """ATX (#) and setext (underlined with = or -) heading texts, in order."""
    headings: list[str] = []
    paragraph: list[str] = []
    for line in prose:
        atx = HEADING.match(line)
        if not line.strip() or atx:
            paragraph = []
            if atx:
                headings.append(atx.group(1))
        elif paragraph and SETEXT_UNDERLINE.match(line):
            headings.append(" ".join(p.strip() for p in paragraph))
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


def _inline_targets(line: str) -> list[str]:
    """Targets of inline links and images: `](target ...)`, with balanced parentheses."""
    targets: list[str] = []
    i = line.find("](")
    while i >= 0:
        j = i + 2
        while j < len(line) and line[j] in " \t":
            j += 1
        if line.startswith("<", j) and ">" in line[j:]:
            end = line.index(">", j)
            targets.append(line[j : end + 1])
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
            targets.append(line[j:end])
        i = line.find("](", end)
    return targets


def parse_markdown(text: str) -> Parsed:
    prose = _prose_lines(text)
    links: list[Link] = []
    explicit: set[str] = set()
    for start, paragraph in _paragraphs(prose):
        stripped = _blank_code_spans(paragraph)
        for offset, line in enumerate(stripped.split("\n")):
            explicit.update(HTML_ANCHOR.findall(line))
            links.extend(Link(start + offset, _clean(t)) for t in _inline_targets(line))
        for definition in REF_DEFINITION.finditer(stripped):
            line = start + stripped.count("\n", 0, definition.start())
            links.append(Link(line, _clean(definition.group(1))))
    return Parsed(links, _unique_slugs(_headings(prose)), explicit)


def _is_local(target: str) -> bool:
    return bool(target) and not SCHEME.match(target)


def _clean(target: str) -> str:
    """Drop <angle brackets> and undo Markdown backslash escapes."""
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1]
    return MD_ESCAPE.sub(r"\1", target)


def list_markdown(root: Path) -> list[str]:
    """Tracked Markdown files as repo-relative POSIX paths (git when available)."""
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
    kept = [n for n in names if not n.startswith(SKIP_PREFIXES) and (root / n).is_file()]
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Documentation checks for Markdown files.")
    sub = parser.add_subparsers(dest="command", required=True)
    links = sub.add_parser("links", help="check relative links, images and #anchors")
    links.add_argument("--root", type=Path, default=REPO_ROOT, help="repo root (default: this one)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "links":
        return run_links(args.root.resolve())
    return 2  # unreachable: argparse enforces a known subcommand


if __name__ == "__main__":
    sys.exit(main())
