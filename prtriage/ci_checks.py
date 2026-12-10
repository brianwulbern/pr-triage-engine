"""The GitHub reads the moved-only board needs: a pull's CI checks, its JSON, its head's raw
CI statuses, and the cheap state that keys the board cache.

A condensed stand-in for the production helpers, with the same shapes and the same rules.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import http_cache
from .comments import _PR_PARTS_REGEX

_API = "https://api.github.com/repos"
_PENDING = frozenset({"pending", "queued", "in_progress"})
CI_STUCK_PENDING_S = 24 * 3600
SIGNOFF_LABEL = "signed-off"


@dataclass(frozen=True)
class CICheck:
    name: str
    state: str
    description: str
    url: str

    @property
    def is_pending(self) -> bool:
        return self.state in _PENDING

    @property
    def is_test_gate(self) -> bool:
        return "ci:test" in self.name.lower()


@dataclass(frozen=True)
class CICheckStatus:
    head_sha: str
    checks: Tuple[CICheck, ...]


def get_pull_json(owner: str, repo: str, num: str, token: Optional[str],
                  timeout: int = 30, fresh: bool = False) -> Optional[Dict[str, Any]]:
    data = http_cache.conditional_get_json(f"{_API}/{owner}/{repo}/pulls/{num}", token,
                                           timeout=timeout)
    return data if isinstance(data, dict) else None


def fetch_pr_check_runs(pr_url: str, token: Optional[str]) -> Optional[CICheckStatus]:
    m = _PR_PARTS_REGEX.match((pr_url or "").strip())
    if not token or not m:
        return None
    owner, repo, num = m.group(1), m.group(2), m.group(3)
    sha = ((get_pull_json(owner, repo, num, token) or {}).get("head") or {}).get("sha")
    if not sha:
        return None
    base = f"{_API}/{owner}/{repo}/commits/{sha}"
    statuses = (http_cache.conditional_get_json(f"{base}/status", token) or {}).get("statuses")
    runs = (http_cache.conditional_get_json(f"{base}/check-runs", token) or {}).get("check_runs")
    checks = [CICheck(s.get("context") or "", s.get("state") or "", s.get("description") or "",
                      s.get("target_url") or "") for s in statuses or []]
    checks += [CICheck(c.get("name") or "", c.get("conclusion") or c.get("status") or "",
                       ((c.get("output") or {}).get("title")) or "", c.get("details_url") or "")
               for c in runs or []]
    return CICheckStatus(head_sha=sha, checks=tuple(checks))


def head_ci_rows(owner: str, repo: str, sha: str, token: Optional[str]) -> List[Dict[str, Any]]:
    data = http_cache.conditional_get_json(f"{_API}/{owner}/{repo}/commits/{sha}/status",
                                           token, timeout=20) or {}
    return [s for s in (data.get("statuses") or []) if isinstance(s, dict)
            and "ci:test" in str(s.get("context") or "")]


def _iso_ts(iso: Any) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(iso or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def ci_stuck_since(rows: List[Dict[str, Any]], now: Optional[float] = None) -> Optional[float]:
    """When a test gate has sat pending past CI_STUCK_PENDING_S, the time it last changed;
    else None. A stuck gate is not "running": the pull is read and the board says it's stuck."""
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    stamps = [_iso_ts(s.get("updated_at") or s.get("created_at")) for s in rows
              if s.get("state") == "pending"]
    stamps = [t for t in stamps if t]
    if not stamps or now - max(stamps) <= CI_STUCK_PENDING_S:
        return None
    return max(stamps)


def cheap_pr_state(target: str, token: Optional[str]) -> tuple:
    """(head_sha, build_ids, signed_off) from GitHub only; (None, [], False) when unreadable.
    Here the build IDs are the head's CI status target URLs: a re-run posts a new one."""
    m = _PR_PARTS_REGEX.match((target or "").strip())
    if not m:
        return None, [], False
    pr = get_pull_json(m.group(1), m.group(2), m.group(3), token) or {}
    sha = (pr.get("head") or {}).get("sha")
    if not sha:
        return None, [], False
    labels = {lb.get("name") for lb in pr.get("labels") or [] if isinstance(lb, dict)}
    rows = head_ci_rows(m.group(1), m.group(2), sha, token)
    build_ids = sorted({str(r.get("target_url")) for r in rows if r.get("target_url")})
    return sha, build_ids, SIGNOFF_LABEL in labels

