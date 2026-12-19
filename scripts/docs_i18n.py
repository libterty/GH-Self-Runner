#!/usr/bin/env python3
"""Documentation tooling for the Markdown docs (standard library only).

Subcommands:
  links   Check every relative Markdown link and image target, including #anchors.

Usage: python3 scripts/docs_i18n.py links [--root DIR]
"""

from __future__ import annotations

import argparse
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

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
INLINE_CODE = re.compile(r"(`+).+?\1")
INLINE_LINK = re.compile(r"\]\(\s*(<[^>]*>|[^)\s]*)")
REF_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
HTML_ANCHOR = re.compile(r"""<a\s[^>]*?\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
SCHEME = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|//)")
MD_LINK_IN_HEADING = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
HTML_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Link:
    line: int
    target: str


@dataclass(frozen=True)
class Parsed:
    """What one Markdown file contributes: its links and the anchors it defines."""

    links: list[Link]
    anchors: set[str]


def slugify(heading: str) -> str:
    """GitHub's heading slug, without the duplicate suffix."""
    text = MD_LINK_IN_HEADING.sub(r"\1", heading)
    text = HTML_TAG.sub("", text).lower()
    kept = [c for c in text if _keeps_in_slug(c)]
    return "".join(kept).replace(" ", "-")


def _keeps_in_slug(char: str) -> bool:
    if char in "-_ ":
        return True
    return unicodedata.category(char)[0] in "LNM"


def _fence_toggle(line: str, open_fence: str | None) -> str | None:
    """Return the fence marker still open after this line (None when outside a fence)."""
    match = FENCE.match(line)
    if not match:
        return open_fence
    marker = match.group(1)
    if open_fence is None:
        return marker
    closes = marker[0] == open_fence[0] and len(marker) >= len(open_fence)
    return None if closes and not line.strip().strip(marker[0]) else open_fence


def parse_markdown(text: str) -> Parsed:
    links: list[Link] = []
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    open_fence: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        was_open = open_fence is not None
        open_fence = _fence_toggle(line, open_fence)
        if was_open or open_fence is not None:
            continue
        heading = HEADING.match(line)
        if heading:
            slug = slugify(heading.group(1))
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            anchors.add(slug if count == 0 else f"{slug}-{count}")
        stripped = INLINE_CODE.sub("", line)
        anchors.update(HTML_ANCHOR.findall(stripped))
        links.extend(Link(number, _clean(t)) for t in INLINE_LINK.findall(stripped))
        definition = REF_DEFINITION.match(stripped)
        if definition:
            links.append(Link(number, _clean(definition.group(1))))
    return Parsed(links, anchors)


def _is_local(target: str) -> bool:
    return bool(target) and not SCHEME.match(target)


def _clean(target: str) -> str:
    return target[1:-1] if target.startswith("<") and target.endswith(">") else target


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
    raw_path, _, anchor = unquote(link.target).partition("#")
    path_part = raw_path.split("?", 1)[0]
    target = _resolve(root, source, path_part) if path_part else root / source
    if not target.exists():
        return f"dead link: {link.target} (no such file or directory)"
    if not anchor or target.suffix != ".md" or not target.is_file():
        return None
    anchors = _anchors_of(root, target, parsed)
    if anchor.lower() not in {a.lower() for a in anchors}:
        return (
            f"dead anchor: {link.target} (no heading or anchor '{anchor}' in {_rel(root, target)})"
        )
    return None


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _anchors_of(root: Path, target: Path, parsed: dict[str, Parsed]) -> set[str]:
    key = _rel(root, target)
    if key not in parsed:
        parsed[key] = parse_markdown(target.read_text(encoding="utf-8"))
    return parsed[key].anchors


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
