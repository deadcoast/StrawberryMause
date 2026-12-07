"""Check local Markdown link targets, exact path case, and heading fragments."""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

EXCLUDED = {
    '.git',
    '.venv',
    '.uv-cache',
    'node_modules',
    '.mypy_cache',
    '.pytest_cache',
    '.artifacts',
    'build',
    'dist',
    '__pycache__',
}
INLINE_LINK = re.compile(r'\[[^\]\n]+\]\(([^)\n]+)\)')
REFERENCE = re.compile(r'^\s{0,3}\[[^\]]+\]:\s*(.+)$')


@dataclass(frozen=True)
class LinkIssue:
    source: Path
    line: int
    target: str
    reason: str


def markdown_files(root: Path) -> Iterator[Path]:
    for folder, directories, files in os.walk(root):
        directories[:] = sorted(name for name in directories if name not in EXCLUDED)
        for name in sorted(files):
            if name.lower().endswith('.md'):
                yield Path(folder) / name


def prose_lines(path: Path) -> Iterator[tuple[int, str]]:
    fence = ''
    for number, line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
        match = re.match(r'^\s{0,3}(`{3,}|~{3,})', line)
        if match:
            marker = match[1]
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ''
            continue
        if not fence:
            yield number, line


def local_links(path: Path) -> Iterator[tuple[int, str]]:
    for number, line in prose_lines(path):
        targets = [match[1] for match in INLINE_LINK.finditer(line)]
        reference = REFERENCE.match(line)
        if reference and re.fullmatch(
            r"""(?:<[^>]+>|\S+)(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?""",
            reference[1],
        ):
            targets.append(reference[1])
        for target in targets:
            target = target.strip()
            if target.startswith('<'):
                target = target[1 : target.index('>')]
            else:
                target = target.split(' "', 1)[0].split(" '", 1)[0]
            if not urlsplit(target).scheme and not target.startswith('//'):
                yield number, target


def anchors(path: Path) -> set[str]:
    result: set[str] = set()
    counts: dict[str, int] = {}
    for _, line in prose_lines(path):
        for match in re.finditer(r'<a\s+(?:id|name)=["\']([^"\']+)', line):
            result.add(match[1])
        heading = re.match(r'^\s{0,3}#{1,6}\s+(.+?)\s*#*$', line)
        if heading:
            text = re.sub(r'<[^>]*>', '', heading[1]).strip().lower()
            text = re.sub(r'[^\w\- ]', '', text).replace(' ', '-')
            count = counts.get(text, 0)
            result.add(f'{text}-{count}' if count else text)
            counts[text] = count + 1
    return result


def _resolve_case(path: Path, root: Path) -> tuple[Path | None, str | None]:
    lexical = Path(os.path.abspath(path))
    if not lexical.is_relative_to(root):
        return None, 'target leaves repository'
    current = root
    mismatch = False
    for part in lexical.relative_to(root).parts:
        if not current.is_dir():
            return None, 'missing target'
        choices = {child.name.casefold(): child for child in current.iterdir()}
        match = choices.get(part.casefold())
        if match is None:
            return None, 'missing target'
        mismatch |= match.name != part
        current = match
    return current, 'path case differs from filesystem' if mismatch else None


def check_links(root: Path) -> tuple[LinkIssue, ...]:
    root = root.resolve()
    issues: list[LinkIssue] = []
    anchor_cache: dict[Path, set[str]] = {}
    for source in markdown_files(root):
        for number, target in local_links(source):
            parts = urlsplit(target)
            candidate = source.parent / unquote(parts.path) if parts.path else source
            resolved, error = _resolve_case(candidate, root)
            if error:
                issues.append(
                    LinkIssue(source.relative_to(root), number, target, error)
                )
            if resolved and parts.fragment and resolved.suffix.lower() == '.md':
                if resolved not in anchor_cache:
                    anchor_cache[resolved] = anchors(resolved)
                if unquote(parts.fragment) not in anchor_cache[resolved]:
                    issues.append(
                        LinkIssue(
                            source.relative_to(root),
                            number,
                            target,
                            'missing heading fragment',
                        )
                    )
    return tuple(issues)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--root', type=Path, default=Path(__file__).resolve().parents[1]
    )
    root = parser.parse_args().root
    issues = check_links(root)
    for issue in issues:
        print(f'{issue.source}:{issue.line}: {issue.target}: {issue.reason}')
    print(f'{len(issues)} broken local documentation links')
    return int(bool(issues))


if __name__ == '__main__':
    raise SystemExit(main())
