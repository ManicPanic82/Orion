"""Fail if a relative Markdown link in the repository points nowhere.

External URLs, anchors and mail links are skipped; only local targets are
checked, relative to the file that contains the link.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

__all__ = ["broken_links", "iter_markdown", "main"]

_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
_SKIP_PREFIXES = ("http://", "https://", "mailto:", "tel:", "#")
_SKIP_DIRS = {".git", ".venv", "__pycache__", "artifacts", "node_modules"}


def iter_markdown(root: Path) -> Iterator[Path]:
    for path in root.rglob("*.md"):
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        yield path


def broken_links(root: Path) -> list[str]:
    """Return ``file: target`` entries for every missing relative link."""
    problems: list[str] = []
    for path in iter_markdown(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            problems.append(f"{path.relative_to(root)}: unreadable ({exc})")
            continue
        for raw_target in _LINK_RE.findall(text):
            target = raw_target.split("#", 1)[0].strip()
            if not target or target.startswith(_SKIP_PREFIXES):
                continue
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1]
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                problems.append(f"{path.relative_to(root)}: {target}")
    return problems


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    problems = broken_links(root)
    for problem in problems:
        print(f"broken link: {problem}")
    if problems:
        print(f"{len(problems)} broken documentation link(s)")
        return 1
    print("documentation links ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
