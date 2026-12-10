"""Adding a missing TypeScript import the way the file's author would have.

When a backported spec uses a name that the original change imported, the fix is one import. It
goes into the file's existing import from the same module when there is one, names kept in
order, and a joined line wider than the formatter's print width breaks into one name per line,
keeping the block's indent. Otherwise it becomes a new import line in path order among the
file's imports of the same kind (relative or package).

Extracted from the production tool; the functions below are the real implementation.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple


TS_PRINT_WIDTH = 80


_TS_IMPORT_STMT_RE = re.compile(r"^import\s+(?:type\s+)?([\s\S]*?)\s+from\s+'([^']+)';[ \t]*$",
                                re.M)


def _ts_bindings(spec: str) -> List[Tuple[str, bool]]:
    """[(local name, is_default)] bound by an import clause."""
    out: List[Tuple[str, bool]] = []
    spec = spec.strip()
    m = re.match(r"^(\w+)\s*(?:,\s*(.*))?$", spec, re.S)
    if m and not spec.startswith("{") and not spec.startswith("*"):
        out.append((m.group(1), True))
        spec = (m.group(2) or "").strip()
    m = re.match(r"^\*\s+as\s+(\w+)$", spec)
    if m:
        return out + [(m.group(1), False)]
    m = re.match(r"^\{([\s\S]*)\}$", spec)
    if m:
        for part in m.group(1).split(","):
            part = re.sub(r"^\s*type\s+", "", part).strip()
            if part:
                out.append((part.split(" as ")[-1].strip(), False))
    return out


def ts_imports(text: str) -> Dict[str, Tuple[str, bool]]:
    """{local name: (module source, is_default)}"""
    out = {}
    for spec, src in _TS_IMPORT_STMT_RE.findall(text or ""):
        for name, dflt in _ts_bindings(spec):
            out[name] = (src, dflt)
    return out


def insert_ts_import(text: str, name: str, src: str, default: bool) -> Optional[str]:
    """Add `name` from `src`: into an existing `import {…} from src` (names in ASCII order),
    else as a new import line in path order among the file's imports of the same kind
    (relative or package). None when the file has no import to place it by."""
    if name in ts_imports(text):
        return text
    stmts = list(_TS_IMPORT_STMT_RE.finditer(text))
    if not stmts:
        return None
    for m in stmts:
        if m.group(2) == src and not default:
            braces = re.search(r"\{([\s\S]*)\}", m.group(1))
            if braces:
                names = [x.strip() for x in braces.group(1).split(",") if x.strip()]
                names = sorted(set(names + [name]))
                line = m.group(0).replace(braces.group(0), "{" + ", ".join(names) + "}")
                if "\n" in m.group(0) or len(line) > TS_PRINT_WIDTH:
                    ind = re.search(r"\{\n([ \t]+)", m.group(0))
                    ind = ind.group(1) if ind else "\t"
                    line = m.group(0).replace(braces.group(0), "{\n" + "".join(
                        f"{ind}{n},\n" for n in names) + "}")
                return text[:m.start()] + line + text[m.end():]
    line = (f"import {name} from '{src}';" if default else f"import {{{name}}} from '{src}';")
    relative = src.startswith(".")
    same = [m for m in stmts if m.group(2).startswith(".") == relative]
    if not same:
        return None
    after = None
    for m in same:
        if m.group(2) < src:
            after = m
        else:
            break
    if after is None:
        return text[:same[0].start()] + line + "\n" + text[same[0].start():]
    return text[:after.end()] + "\n" + line + text[after.end():]
