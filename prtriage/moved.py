"""The moved-only board: which open pulls are worth reading again.

A full board re-reads every open pull. Most of them have not changed since the last read: same
head, same CI builds, same sign-off state. This splits the open pulls into three groups, using
the per-pull cache key the board already keeps: unchanged (the key still matches, at any age, so
a settled red is not re-read every day), running (something changed but the CI test gates have
not finished, or have not been posted yet), and moved (changed and finished, so a read now gives
a real answer).

Extracted from the production tool; the functions below are the real implementation. The GitHub
reads and the cache they use are small stand-ins in `ci_checks.py` and `pulls_cache.py`.
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from .ci_checks import cheap_pr_state as _cheap_pr_state


def _pr_num_of(target: str) -> str:
    return target.rstrip("/").rsplit("/", 1)[-1] if target else "?"


def _ci_running(target: str, token: Optional[str], now: Optional[float] = None) -> bool:
    from . import ci_checks
    status = ci_checks.fetch_pr_check_runs(target, token)
    if status is None:
        return False
    gates = [c for c in status.checks if c.is_test_gate]
    if gates and not any(c.is_pending for c in gates):
        return False
    m = ci_checks._PR_PARTS_REGEX.match((target or "").strip())
    if not m:
        return True
    owner, repo, num = m.group(1), m.group(2), m.group(3)
    now = now if now is not None else time.time()
    if not gates:
        pr = ci_checks.get_pull_json(owner, repo, num, token) or {}
        opened = ci_checks._iso_ts(pr.get("created_at"))
        return not opened or now - opened < CI_TRIGGER_GRACE_S
    rows = ci_checks.head_ci_rows(owner, repo, status.head_sha, token)
    return ci_checks.ci_stuck_since(rows, now) is None


def _partition_moved(candidates: List[str], token: Optional[str], repo: str,
                     stats: Dict[str, int]) -> tuple:
    """3.1.29: split open pulls into (moved, running, unchanged_count). A pull is
    unchanged when its cache entry still matches (head SHA + build IDs + sign-off, current
    verdict logic) at any age, so a settled red is not re-read. A moved pull whose CI test
    gates are still running (or not posted yet) goes to `running`."""
    from . import pulls_cache
    moved: List[str] = []
    running: List[str] = []
    unchanged = 0
    for target in candidates:
        head_sha, build_ids, signed_off = _cheap_pr_state(target, token)
        hit = (pulls_cache.lookup(repo, _pr_num_of(target), head_sha, build_ids,
                                  float("inf"), signed_off=signed_off)
               if build_ids else None)
        if hit is not None:
            unchanged += 1
            stats["hit"] += 1
        elif _ci_running(target, token):
            running.append(target)
        else:
            moved.append(target)
    return moved, running, unchanged


# A pull with no test gate this long after it opened was missed by the CI bot, which
# posts its first test run within the hour.
CI_TRIGGER_GRACE_S = 2 * 3600
