"""The board's per-pull record cache, condensed: one JSON file per pull, keyed on the head SHA,
the set of CI build IDs the pull posted, and its sign-off state, and stamped with the verdict
logic version that made it. Any change to the key, or a release that changes verdicts, is a
miss. A red record also ages out after a TTL; a settled one stays until its key changes.

A stand-in for the production cache with the same key and the same lookup contract. Any read
or write problem is a miss, never a bad serve.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, Optional, Sequence

from . import config

_SETTLED_ACTIONS = ("forward", "wait")


def _path(repo: str, pr_number: str) -> str:
    return os.path.join(config.cache_root(), "prtriage", "pulls",
                        f"{(repo or '').replace('/', '_')}__{pr_number}.json")


def _key(head_sha: Optional[str], build_ids: Sequence[str], signed_off: bool) -> Dict[str, Any]:
    return {"head_sha": head_sha or "",
            "build_ids": sorted({str(b) for b in build_ids or [] if str(b)}),
            "signed_off": bool(signed_off)}


def _expires(record: Any) -> bool:
    action = (((record or {}).get("result") or {}).get("verdict") or {}).get("action")
    return action not in _SETTLED_ACTIONS


def lookup(repo: str, pr_number: str, head_sha: Optional[str], build_ids: Sequence[str],
           ttl_seconds: float, signed_off: bool = False) -> Optional[Dict[str, Any]]:
    key = _key(head_sha, build_ids, signed_off)
    if not key["build_ids"]:
        return None
    try:
        with open(_path(repo, pr_number), encoding="utf-8") as fh:
            entry = json.load(fh)
    except (OSError, ValueError):
        return None
    if entry.get("verdict_logic") != config.VERDICT_LOGIC or entry.get("key") != key:
        return None
    if _expires(entry.get("record")) and \
            time.time() - float(entry.get("stored_at") or 0) > ttl_seconds:
        return None
    return entry.get("record")


def store(repo: str, pr_number: str, head_sha: Optional[str], build_ids: Sequence[str],
          record: Dict[str, Any], signed_off: bool = False) -> None:
    key = _key(head_sha, build_ids, signed_off)
    if not key["build_ids"]:
        return
    path = _path(repo, pr_number)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"key": key, "verdict_logic": config.VERDICT_LOGIC,
                       "stored_at": time.time(), "record": record}, fh)
        os.replace(tmp, path)
    except OSError:
        pass
