"""Which Playwright specs a pull changes that its CI builds never ran.

A backport added a spec that could not load on its release line. CI ran no Playwright for it, so
the pull read as ready and the spec broke the line after the merge. A build can also run
Playwright and still skip the changed spec, so this compares each changed spec with the specs
that ran.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Set

SPEC_SUFFIXES = (".spec.ts", ".spec.js")
_TESTS_DIR = "/playwright/tests/"
_DELETED_RE = re.compile(r"^deleted file mode", re.MULTILINE)
_RENAME_TO_RE = re.compile(r"^rename to (.+)$", re.MULTILINE)
_RAN = ("PASSED", "FAILED")


def spec_of_case(name: str, status: str) -> Optional[str]:
    """The spec file a test case belongs to, when the case reached a result. A case is named
    `search-web/main/redirect.spec.ts > title`, relative to the Playwright tests folder."""
    if str(status or "").upper() not in _RAN:
        return None
    head = (name or "").split(" > ", 1)[0].strip()
    return head if head.endswith(SPEC_SUFFIXES) else None


def changed_specs(paths: Iterable[str], patches: Optional[Dict[str, str]] = None) -> List[str]:
    """Spec paths the diff adds, edits or renames; a deleted spec has nothing to run."""
    out: Set[str] = set()
    for path in paths or ():
        patch = (patches or {}).get(path) or ""
        moved = _RENAME_TO_RE.search(patch)
        if moved:
            path = moved.group(1).strip()
        if path and path.endswith(SPEC_SUFFIXES) and not _DELETED_RE.search(patch):
            out.add(path)
    return sorted(out)


def unrun_specs(paths: Iterable[str], patches: Optional[Dict[str, str]],
                results: Iterable[Optional[Dict[str, Any]]]) -> List[str]:
    """Changed specs with no result in any build, or [] when the builds can't tell us (none
    was read, or one doesn't say which specs ran)."""
    specs = changed_specs(paths, patches)
    read = [r for r in results if r]
    if not specs or not read or any(r.get("specs_run") is None for r in read):
        return []
    ran = {s for r in read for s in r["specs_run"]}
    return [p for p in specs if p.split(_TESTS_DIR, 1)[-1] not in ran]
