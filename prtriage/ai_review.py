"""3.0.37: hold AI-resolved backport pulls until a person signs off (TICKET-1).

When an auto-backport hits a merge conflict, the backport bot lets a model resolve it and opens the pull with
the `ai-resolved-conflict` label. The release team agreed on 2026-10-14 that no
such pull forwards until a person has checked the resolution:

* The backport bot asks the authors of the original commits with a GitHub review request. When it hasn't,
  prtriage asks them once in a comment. A removed request or a comment-only review doesn't release
  the hold, and the board says so;
* a pull that changes Platform Core code (CODEOWNERS on master) or has a Platform Core commit author
  asks only Platform Core's reviewer (3.0.54), and earlier asks to the authors don't count;
* sign-off is a GitHub Approve review or an `LGTM` comment, or the `ai-resolution-signed-off`
  label added by hand, from a member of the repository's GitHub org (`product`). Never the bot that
  opened the pull and never the person forwarding it (the token owner), so a second person
  always looks at the model's work. 3.0.62: an opener who also wrote the commits can sign.
  3.0.97: the shared `product-release` account can sign (config.AI_SIGNOFF_SHARED_LOGINS);
  other bots still can't;
* only a sign-off newer than the pull's head commit counts: a push after it holds the pull again;
* a later "Request changes" review undoes an earlier sign-off.

prtriage adds `ai-resolution-signed-off` once it sees a valid sign-off, and takes it off again when
the sign-off goes stale. The forward script refuses to forward an `ai-resolved-conflict` pull whose sign-off
label is missing or older than its head commit. Everything here fails safe: anything prtriage can't
read holds the pull."""
from __future__ import annotations

import datetime
import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import config, double_agent

log = logging.getLogger(__name__)

_API = "https://api.github.com/repos"
_MARKER = "<!-- prtriage-ai-review-hold: managed by prtriage -->"
_SIGNED_MARKER = "<!-- prtriage-ai-review-signed-off -->"
_REHOLD_MARKER = "<!-- prtriage-ai-review-rehold -->"
_REMIND_MARKER = "<!-- prtriage-ai-review-reminder -->"

# The whole comment is the sign-off, so it can't be read out of a longer remark ("LGTM once
# the test passes" doesn't count). Trailing thanks and emoji are allowed. 3.0.51: also a short
# "tested it locally and it looks good" with a leading mention (dev-r, #1234/#1234).
# 3.0.84: also after a greeting ("Hi @release-mgr\nLGTM", dev-n on #1234).
# 3.1.7: quoted lines are the ask being answered, not the reply, and "No SF issues, LGTM."
# counts (dev-y on #1234/#1234).
# 3.1.15: also "changes looks good to me" and the like (dev-z on #1234).
_GREETING_RE = re.compile(r"^(?:hi|hello|hey|hola)\b[\s,!]*(?:@[\w-]+[\s,:]*)*", re.IGNORECASE)
_LGTM_RE = re.compile(
    r"^(?:@[\w-]+[\s,:]*)*(?:(?:thanks|thank you)[\s,.!]*)?"
    r"(?:no\s+(?:[\w-]+\s+){0,3}(?:issues?|problems?|concerns?)[\s,.;:]*)?"
    r"(?:(?:i\s+)?(?:tested|checked|reviewed|verified)\s+(?:this|it|the\s+(?:resolution|changes?|pull|pr))"
    r"(?:\s+locally)?(?:\s+too)?[\s,]*(?:and\s+)?)?"
    r"(?:(?:(?:all|it|everything|this(?:\s+(?:one|pr|pull))?|(?:the\s+)?(?:changes?|"
    r"resolution|code|fix|diff))\s+(?:is|are|looks?)\s+)?lgtm"
    r"|(?:(?:all|it|everything|this(?:\s+(?:one|pr|pull))?|(?:the\s+)?(?:changes?|"
    r"resolution|code|fix|diff))\s+)?looks?\s+good(?:\s+to\s+me)?)"
    r"[\s,.!:]*(?:(?:thanks|thank you|ty)[\s.!]*)?$",
    re.IGNORECASE)
# 3.0.63: "LGTM." followed by an explanation counts when the explanation carries no condition,
# doubt or problem (dev-u on #1234).
# 3.0.64: also an LGTM on its own line (#1234), and only words that put a condition on the
# sign-off hold it back; evidence such as "failed on every base run" doesn't (#1234, #1234).
_FIRST_SENTENCE_RE = re.compile(r"(.+?(?:[.!]|(?=\n)))\s+(.+)$", re.DOTALL)
# 3.1.18: "pending" holds an LGTM back only as a condition ("pending CI", "is pending"), not
# as an adjective ("the master-only pending, notification and review tests", dev-u on
# #1234).
_PENDING = (r"\bpending(?=\s+(?:the|a|an|your|ci|review|approval|merge|merging|fix|tests?|"
            r"results?|confirmation|green)\b)|\b(?:is|are)\s+pending\b|\bpending\s*$")
_HEDGE_RE = re.compile(
    r"\?|\b(?:once|if|when|until|unless|but|however|though|although|still|needs?|"
    r"needed|should|must|please|wait)\b|" + _PENDING, re.IGNORECASE)
# 3.1.16: "LGTM, <explanation>" in one sentence (dev-w on #1234-#1234).
# 3.1.18: also "LGTM: <explanation>" and "LGTM on <sha>: <explanation>" (dev-v on #1234).
_COMMA_RE = re.compile(r"[,:]\s+")
_ON_SHA_RE = re.compile(r"^((?:lgtm|looks good(?: to me)?))\s+(?:on|at|for)\s+`?[0-9a-f]{7,40}`?(?=[\s,.:!]|$)",
                        re.IGNORECASE)


def is_ai_resolved(labels: Optional[Iterable[str]]) -> bool:
    return config.AI_CONFLICT_LABEL in (labels or ())


def is_lgtm(body: Optional[str]) -> bool:
    if not body or body.lstrip().startswith("<!-- prtriage-"):
        return False
    text = "".join(ch for ch in body if ord(ch) < 0x2000)   # drop emoji
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith(">")).strip()
    text = _GREETING_RE.sub("", text, count=1)
    text = _ON_SHA_RE.sub(r"\1", text, count=1)
    if _LGTM_RE.match(text):
        return True
    m = _FIRST_SENTENCE_RE.match(text)
    if m and _LGTM_RE.match(m.group(1)) and not _HEDGE_RE.search(_plain(m.group(2))):
        return True
    for c in _COMMA_RE.finditer(text[:80]):
        if _LGTM_RE.match(text[:c.start()]) and not _HEDGE_RE.search(_plain(text[c.end():])):
            return True
    return _closing_lgtm(text)


_THANKS_RE = re.compile(r"^(?:thanks|thank you|ty)\b", re.IGNORECASE)
_REQUEST_RE = re.compile(
    r"\?|\b(?:please|must|should|needs?\s+to|once|until|unless|wait|pending|"
    r"before\s+(?:merging|landing|forwarding))\b", re.IGNORECASE)
_EVIDENCE_SHOULD_RE = re.compile(
    r"\b(?:what|as)\s+(?:\w+\s+){0,2}should(?=\s*(?:[.,;:!)]|$))", re.IGNORECASE | re.MULTILINE)


def _closing_lgtm(text: str) -> bool:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    while len(paras) > 1 and _THANKS_RE.match(paras[-1]):
        paras.pop()
    if len(paras) < 2 or not _LGTM_RE.match(paras[-1]):
        return False
    return not _REQUEST_RE.search(_EVIDENCE_SHOULD_RE.sub("", _plain("\n".join(paras))))


def _plain(text: str) -> str:
    return re.sub(r"<?https?://\S+", "", re.sub(r"`[^`]*`", "", text))


# 3.0.69: a sentence that signs off the resolution by name counts wherever it sits in the
# comment ("As this push needs a new sign-off, LGTM for the new resolution.", dev-s on
# #1234), unless that sentence puts a condition on it.
_RESOLUTION_LGTM_RE = re.compile(
    r"\b(?:lgtm|looks?\s+good(?:\s+to\s+me)?)\s+(?:for|on)\s+the\s+"
    r"(?:(?:new|updated|ai|rebased)\s+)?(?:conflict\s+)?resolution\b", re.IGNORECASE)
_SENTENCE_HEDGE_RE = re.compile(
    r"\?|\b(?:once|if|when|until|unless|pending|but|however|though|although|wait)\b",
    re.IGNORECASE)


def signs_off_resolution(body: Optional[str]) -> bool:
    if is_lgtm(body) or _checked(body):
        return True
    if not body or body.lstrip().startswith("<!-- prtriage-"):
        return False
    text = _plain(body)
    return any(_RESOLUTION_LGTM_RE.search(s) and not _SENTENCE_HEDGE_RE.search(s)
               for s in re.findall(r"[^.!?\n]+[.!?]?", text))


# 3.0.83: a short "I already checked the three of them and ran them locally" answering prtriage's
# grouped ask counts (dev-r on #1234), as long as nothing in it is a condition or a problem.
# A plural object signs off every pull of that ask, not just the one it was posted on.
_CHECKED_RE = re.compile(
    r"^(?:i\s+)?(?:(?:have|already|also)\s+|'ve\s+)*(?:checked|reviewed|tested|verified)\s+"
    r"(?P<obj>the\s+(?:two|three|four|five|six|\d+)\s+of\s+them"
    r"|all\s+(?:two|three|four|five|six|\d+|of\s+them)|them\s+all|both(?:\s+of\s+them)?"
    r"|these|them|this(?:\s+one)?|it|the\s+(?:resolutions?|changes?|pulls?|prs?))\b",
    re.IGNORECASE)
_PLURAL_RE = re.compile(r"\b(?:them|all|both|these|resolutions|changes|pulls|prs)\b",
                        re.IGNORECASE)
_PROBLEM_RE = re.compile(
    r"n't\b|\b(?:not|no|never|cannot|fail\w*|error\w*|broken|break\w*|wrong|issues?|problems?|"
    r"missing|conflicts?)\b", re.IGNORECASE)
_CHECKED_MAX = 200


def _checked(body: Optional[str]) -> Optional[str]:
    if not body or body.lstrip().startswith("<!-- prtriage-"):
        return None
    text = re.sub(r"@[\w-]+", "", _plain(body))
    text = " ".join("".join(ch for ch in text if ord(ch) < 0x2000).split()).strip(" ,:")
    m = _CHECKED_RE.match(text)
    if not m or len(text) > _CHECKED_MAX or _HEDGE_RE.search(text) or _PROBLEM_RE.search(text):
        return None
    return m.group("obj")


def signs_off_group(body: Optional[str]) -> bool:
    obj = _checked(body)
    return bool(obj and _PLURAL_RE.search(obj))


def _is_bot(login: str, user_type: str = "") -> bool:
    from . import comments
    l = (login or "").lower()
    return (not l or user_type == "Bot" or l.endswith("[bot]")
            or l in comments._ASSIGN_BOT_LOGINS)


def find_signer(reviews: List[Dict[str, Any]], comments: List[Dict[str, Any]],
                events: List[Dict[str, Any]], head_at: Optional[str], excluded: Iterable[str],
                is_member: Callable[[str], bool],
                head_sha: Optional[str] = None) -> Optional[Tuple[str, str, str]]:
    """(login, how, at) of the newest valid sign-off made after `head_at`, else None.

    An Approve review must also be on `head_sha` when given (GitHub records the commit a review
    was made on, which catches a push of an older-dated commit). `head_at` is the later of the
    head commit's date and the last force-push; "" accepts any time (used to tell a stale
    sign-off from none); None means it couldn't be read, which holds."""
    if head_at is None:
        return None
    pushed = max([head_at] + [e.get("created_at") or "" for e in events or []
                              if e.get("event") == "head_ref_force_pushed"]) if head_at else ""
    head_at = pushed
    excluded = {(e or "").lower() for e in excluded}
    cands: List[Tuple[str, str, str]] = []
    block_at = ""
    for r in reviews or []:
        user = r.get("user") or {}
        login, at = user.get("login") or "", r.get("submitted_at") or ""
        state = str(r.get("state") or "").upper()
        if state == "APPROVED":
            if head_sha and head_at and r.get("commit_id") and r["commit_id"] != head_sha:
                continue                          # approved an earlier head
            cands.append((at, login, "Approve review", user.get("type") or ""))
        elif state == "CHANGES_REQUESTED" and not _is_bot(login, user.get("type") or ""):
            block_at = max(block_at, at)
    for c in comments or []:
        user = c.get("user") or {}
        if signs_off_resolution(c.get("body")):
            cands.append((c.get("created_at") or "", user.get("login") or "",
                          c.get("_how") or "LGTM comment", user.get("type") or ""))
    for e in events or []:
        if (e.get("event") == "labeled"
                and (e.get("label") or {}).get("name") == config.AI_CONFLICT_SIGNOFF_LABEL):
            actor = e.get("actor") or {}
            cands.append((e.get("created_at") or "", actor.get("login") or "",
                          f"`{config.AI_CONFLICT_SIGNOFF_LABEL}` label", actor.get("type") or ""))
    best = None
    for at, login, how, utype in sorted(cands, reverse=True):
        if not at or at <= head_at or at <= block_at:
            continue
        if login.lower() in excluded:
            continue
        if _is_bot(login, utype) and login.lower() not in config.AI_SIGNOFF_SHARED_LOGINS:
            continue
        if not is_member(login):
            continue
        best = (login, how, at)
        break
    return best


def author_reply(comments: List[Dict[str, Any]], reviews: List[Dict[str, Any]],
                 authors: Iterable[str], since: str) -> Optional[Tuple[str, str, str]]:
    """3.0.62: (login, at, url) of an author's newest comment or review after `since`, `ci:`
    commands aside. An author who answered is waiting on a person to read it, not on a
    reminder (#1234)."""
    who = {(a or "").lower() for a in authors}
    if not since or not who:
        return None
    best = None
    for c, at_key in [(c, "created_at") for c in comments or []] + \
                     [(r, "submitted_at") for r in reviews or []]:
        login = ((c.get("user") or {}).get("login") or "")
        body = (c.get("body") or "").strip()
        at = c.get(at_key) or ""
        if login.lower() not in who or not body or body.lower().startswith("ci:") or at <= since:
            continue
        if not best or at > best[1]:
            best = (login, at, c.get("html_url") or "")
    return best


def review_requests(pull: Dict[str, Any], events: List[Dict[str, Any]],
                    reviews: List[Dict[str, Any]], authors: List[str]) -> Dict[str, Any]:
    """3.0.42: the GitHub review requests the backport bot sends the original authors. `asked` maps each
    author ever requested to when; `removed` is (reviewer, actor) for a request someone took
    away; `commented` is an asked author whose only review was a comment. None of these release
    the hold, only a sign-off does."""
    want = {a.lower(): a for a in authors}
    current = {(u.get("login") or "").lower() for u in pull.get("requested_reviewers") or []
               if isinstance(u, dict)}
    asked: Dict[str, str] = {}
    removed: List[Tuple[str, str]] = []
    for e in sorted(events or [], key=lambda e: e.get("created_at") or ""):
        who = ((e.get("requested_reviewer") or {}).get("login") or "")
        if who.lower() not in want:
            continue
        if e.get("event") == "review_requested":
            asked.setdefault(want[who.lower()], e.get("created_at") or "")
        elif e.get("event") == "review_request_removed" and who.lower() not in current:
            actor = (e.get("actor") or {}).get("login") or ""
            if actor.lower() != who.lower():
                removed.append((want[who.lower()], actor))
    for login in current:
        if login in want:
            asked.setdefault(want[login], "")
    approved = {((r.get("user") or {}).get("login") or "").lower() for r in reviews or []
                if str(r.get("state") or "").upper() == "APPROVED"}
    commented = [a for a in asked
                 if a.lower() not in approved and a.lower() not in current
                 and any(((r.get("user") or {}).get("login") or "").lower() == a.lower()
                         and str(r.get("state") or "").upper() == "COMMENTED"
                         for r in reviews or [])]
    return {"asked": asked, "removed": [x for x in removed if x[0] not in commented],
            "commented": commented}


# ---------------------------------------------------------------------------------------
# reading a pull
# ---------------------------------------------------------------------------------------
def _get(url: str, token: Optional[str]) -> Any:
    from . import http_cache
    return http_cache.conditional_get_json(url, token)


def _get_all(url: str, token: Optional[str], pages: int = 10) -> Optional[List[Any]]:
    out: List[Any] = []
    for page in range(1, pages + 1):
        data = _get(f"{url}{'&' if '?' in url else '?'}per_page=100&page={page}", token)
        if not isinstance(data, list):
            return None
        out.extend(data)
        if len(data) < 100:
            return out
    return out


_PERM: Dict[str, bool] = {}


def human_authors(commits: List[Dict[str, Any]], viewer: Optional[str]) -> List[str]:
    """The people to ask: commit authors, never a bot, the forwarder, or a login prtriage never
    mentions (3.0.49: #1234 would have asked upstream-fork)."""
    from . import comments
    out = []
    for c in commits:
        a = c.get("author") or {}
        login = a.get("login")
        if (login and not _is_bot(login, a.get("type") or "")
                and login not in comments._NON_AUTHOR_LOGINS
                and login.lower() != (viewer or "").lower()):
            out.append(login)
    return list(dict.fromkeys(out))


_CODEOWNERS: Dict[str, Optional[List[Tuple[str, List[str]]]]] = {}


def parse_codeowners(text: str) -> List[Tuple[str, List[str]]]:
    rules = []
    for line in text.splitlines():
        parts = line.split("#", 1)[0].split()
        if parts:
            rules.append((parts[0].strip("/"), [o.lstrip("@") for o in parts[1:]]))
    return rules


def owners_of(path: str, rules: List[Tuple[str, List[str]]]) -> List[str]:
    """The last matching CODEOWNERS rule wins, as on GitHub."""
    import fnmatch
    owners: List[str] = []
    for pattern, who in rules:
        if any(ch in pattern for ch in "*?["):
            hit = fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, pattern + "/*")
        else:
            hit = path == pattern or path.startswith(pattern + "/")
        if hit:
            owners = who
    return owners


def _codeowners(owner: str, repo: str, token: Optional[str]
                ) -> Optional[List[Tuple[str, List[str]]]]:
    """master's CODEOWNERS for every line: the release lines' copies lag it (1.x has no
    Platform Core entries)."""
    import base64
    key = f"{owner}/{repo}"
    if key not in _CODEOWNERS:
        data = _get(f"{_API}/{owner}/{repo}/contents/.github/CODEOWNERS?ref=master", token)
        try:
            text = base64.b64decode((data or {}).get("content") or "").decode("utf-8")
        except (ValueError, AttributeError):
            text = ""
        _CODEOWNERS[key] = parse_codeowners(text) if text else None
    return _CODEOWNERS[key]


def platform_team(authors: List[str], files: Optional[List[str]],
               rules: Optional[List[Tuple[str, List[str]]]]) -> bool:
    """3.0.54: True when Platform Core reviews the pull (a commit author on the team, or a changed
    path it owns). Unread files or CODEOWNERS fall back to the authors."""
    team = {m.lower() for m in config.PLATFORM_TEAM_MEMBERS}
    if any(a.lower() in team for a in authors):
        return True
    if files is None or rules is None:
        return False
    return any(config.PLATFORM_TEAM_CODEOWNER in owners_of(f, rules) for f in files)


def _org_member(org: str, login: str, token: Optional[str]) -> bool:
    """GET /orgs/{org}/members/{login}: 204 for a member. Developers send backports from forks
    and have no write access to product, so org membership is the "a person at
    product" test. Anything else, including a read failure, is not a member."""
    from . import http_cache, governor
    try:
        resp = governor.governed(lambda: http_cache.gh_get(
            f"https://api.github.com/orgs/{org}/members/{login}", timeout=30,
            headers={"Accept": "application/vnd.github+json",
                     "Authorization": f"token {token}"}))
        return resp.status_code == 204
    except Exception:  # noqa: BLE001
        return False


def _members(org: str, token: Optional[str]) -> Callable[[str], bool]:
    def check(login: str) -> bool:
        key = f"{org}/{login.lower()}"
        if key not in _PERM:
            _PERM[key] = _org_member(org, login, token)
        return _PERM[key]
    return check


def ci_compile_failures(comments: List[Dict[str, Any]], since: str) -> List[str]:
    """3.1.6: the compile tasks the CI bot reported FAILED after the head was committed.
    A bundle job can fail on a compile task the test report cuts off, so the verdict reads as
    a bundle failure and the double agent would count a pass."""
    from . import comments as cm
    return [t for c in comments or []
            if cm._is_ci_bot_login((c.get("user") or {}).get("login"))
            and (c.get("created_at") or "") > (since or "")
            for t in cm.parse_ci_compile_failures(c.get("body") or "")]


def pull_state(owner: str, repo: str, num: str, token: Optional[str]) -> Dict[str, Any]:
    """Everything the hold needs about one pull. {"ai": False} for a pull without the label;
    "readable": False when anything needed couldn't be read (the pull then holds)."""
    from . import comments
    if not token:
        return {"ai": False}          # nothing can be read or forwarded without a token
    pull = _get(f"{_API}/{owner}/{repo}/pulls/{num}", token)
    if not isinstance(pull, dict):
        return {"ai": None, "readable": False}
    labels = [l.get("name") for l in pull.get("labels") or [] if isinstance(l, dict)]
    if not is_ai_resolved(labels):
        return {"ai": False}
    st: Dict[str, Any] = {
        "ai": True, "readable": False, "signer": None, "stale": None, "authors": [],
        "noticed": False, "base": (pull.get("base") or {}).get("ref") or "",
        "signed_label": config.AI_CONFLICT_SIGNOFF_LABEL in labels,
        "open": pull.get("state", "open") == "open", "pointer": None}
    viewer = comments._viewer_login(token)
    sha = (pull.get("head") or {}).get("sha")
    commit = _get(f"{_API}/{owner}/{repo}/commits/{sha}", token) if sha else None
    head_at = (((commit or {}).get("commit") or {}).get("committer") or {}).get("date")
    reviews = _get_all(f"{_API}/{owner}/{repo}/pulls/{num}/reviews", token)
    comments = _get_all(f"{_API}/{owner}/{repo}/issues/{num}/comments", token)
    events = _get_all(f"{_API}/{owner}/{repo}/issues/{num}/events", token)
    commits = _get_all(f"{_API}/{owner}/{repo}/pulls/{num}/commits", token) or []
    st["authors"] = human_authors(commits, viewer)
    st.update(head=sha or "", title=pull.get("title") or "", body=pull.get("body") or "",
              commits=commits, compile_label=config.AI_COMPILE_FAILURE_LABEL in labels)
    files = _get_all(f"{_API}/{owner}/{repo}/pulls/{num}/files", token)
    paths = None if files is None else [f.get("filename") or "" for f in files]
    rules = _codeowners(owner, repo, token) if paths is not None else None
    core = platform_team(st["authors"], paths, rules)
    if not (viewer and head_at and reviews is not None and comments is not None
            and events is not None):
        return st
    if core:
        st["team"] = "Platform Core"
        st["authors"] = [config.PLATFORM_TEAM_AI_REVIEWER]
    st["readable"] = True

    def ours(c: Dict[str, Any], marker: str) -> bool:
        body = (c.get("body") or "").lstrip()
        return body.startswith(marker) and (
            not core or config.PLATFORM_TEAM_AI_REVIEWER.lower() in body.lower())

    st["noticed"] = any(ours(c, _MARKER) for c in comments)
    st["da_comments"] = double_agent.posted_comments(comments, viewer)
    st["da_heads"] = set(st["da_comments"])
    st["ci_compile"] = ci_compile_failures(comments, head_at)
    asks = [c.get("created_at") or "" for c in comments if ours(c, _MARKER)]
    reminders = [c.get("created_at") or "" for c in comments if ours(c, _REMIND_MARKER)]
    st["asked_at"] = min([a for a in asks if a], default="")
    st["reminded_at"] = max([a for a in reminders if a], default="")
    mine = sorted((c for c in comments if ours(c, _MARKER) or ours(c, _REMIND_MARKER)),
                  key=lambda c: c.get("created_at") or "")
    st["asked"] = []
    for c in reversed(mine):
        st["asked"] = [a for a in asked_in(c.get("body")) if askable(a, viewer)]
        if st["asked"]:
            break
    authors_l = {a.lower() for a in st["authors"]}
    reasks = [c.get("created_at") or "" for c in mine if ours(c, _MARKER)
              and {a.lower() for a in asked_in(c.get("body")) if askable(a, viewer)} - authors_l]
    if mine:
        last = mine[-1].get("created_at") or ""
        tags = {f"@{a.lower()}" for a in st["authors"] + st["asked"]}
        followed = any(((c.get("user") or {}).get("login") or "").lower() == viewer.lower()
                       and (c.get("created_at") or "") > last
                       and any(t in (c.get("body") or "").lower() for t in tags)
                       for c in comments)
        m = _POINTER_RE.search(mine[-1].get("body") or "")
        st["pointer"] = m.group(1) if m and not followed else None
    if reasks:
        st["asked_at"] = max([st["asked_at"]] + reasks)
    st["replied"] = author_reply(comments, reviews, st["authors"] + st["asked"], st["asked_at"])
    st["requests"] = review_requests(pull, events, reviews, st["authors"])
    requested = [at for at in (st["requests"].get("asked") or {}).values() if at]
    if requested and not reasks:
        st["asked_at"] = min([st["asked_at"]] + requested if st["asked_at"] else requested)
    opener = (pull.get("user") or {}).get("login") or ""
    excluded = [viewer] + ([] if opener.lower() in {x.lower() for x in st["authors"]} else [opener])
    is_member = _members(owner, token)
    st["signer"] = find_signer(reviews, comments, events, head_at, excluded, is_member, sha)
    if not st["signer"]:
        group = group_signoffs(owner, repo, num, comments, viewer, token)
        if group:
            st["signer"] = find_signer(reviews, comments + group, events, head_at, excluded,
                                       is_member, sha)
    pushed = max([head_at] + [e.get("created_at") or "" for e in events
                              if e.get("event") == "head_ref_force_pushed"])
    labeled = [e.get("created_at") or "" for e in events if e.get("event") == "labeled"
               and (e.get("label") or {}).get("name") == config.AI_CONFLICT_SIGNOFF_LABEL]
    st["label_fresh"] = st["signed_label"] and max(labeled, default="") > pushed
    if not st["signer"]:
        st["stale"] = find_signer(reviews, comments, events, "", excluded, is_member)
    return st


_STATES: Dict[str, Dict[str, Any]] = {}
_GROUP_MAX = 12


def _group_refs(comments: List[Dict[str, Any]], viewer: Optional[str]) -> set:
    me = (viewer or "").lower()
    return {n for c in comments or []
            if ((c.get("user") or {}).get("login") or "").lower() == me
            and (c.get("body") or "").lstrip().startswith((_MARKER, _REMIND_MARKER))
            for n in re.findall(r"#(\d+)", c.get("body") or "")}


def group_signoffs(owner: str, repo: str, num: str, comments: List[Dict[str, Any]],
                   viewer: Optional[str], token: Optional[str]) -> List[Dict[str, Any]]:
    """3.0.83: plural sign-offs posted on the other pulls of prtriage's grouped ask or reminder,
    found by following the pull numbers prtriage's own ask and pointer comments name."""
    seen, todo, out = {num}, sorted(_group_refs(comments, viewer)), []
    while todo and len(seen) < _GROUP_MAX:
        n = todo.pop(0)
        if n in seen:
            continue
        seen.add(n)
        theirs = _get_all(f"{_API}/{owner}/{repo}/issues/{n}/comments", token) or []
        todo.extend(sorted(_group_refs(theirs, viewer) - seen))
        out += [dict(c, _how=f"sign-off on #{n} covering this pull") for c in theirs
                if signs_off_group(c.get("body"))]
    return out


def _state(owner: str, repo: str, num: str, token: Optional[str]) -> Dict[str, Any]:
    key = f"{owner}/{repo}#{num}"
    if key not in _STATES:
        _STATES[key] = pull_state(owner, repo, num, token)
    return _STATES[key]


def held(st: Dict[str, Any]) -> bool:
    """True when the pull must not forward: AI-resolved (or unreadable) and not signed off."""
    if st.get("ai") is False:
        return False
    return not (st.get("readable") and st.get("signer") and st.get("label_fresh"))


def forward_gate(token: Optional[str]) -> Callable[[Dict[str, Any]], bool]:
    """`(record) -> held` for the forward set."""
    from . import comments

    def gate(record: Dict[str, Any]) -> bool:
        target = ((record.get("_audit") or {}).get("target") or "").strip()
        m = comments._PR_PARTS_REGEX.match(target)
        if not m:
            return False
        return held(_state(m.group(1), m.group(2), m.group(3), token))

    return gate


# ---------------------------------------------------------------------------------------
# the board step
# ---------------------------------------------------------------------------------------
def _mentions(authors: List[str]) -> str:
    return " ".join(f"@{a}" for a in authors)


_LOGIN_TOKEN = r"`?@?[\w-]+`?"
_ASKED_RE = re.compile(rf"^(?:Asked|Reminded)\s+({_LOGIN_TOKEN}(?:(?:\s*,\s*|\s+and\s+)"
                       rf"{_LOGIN_TOKEN})*)\s+on\s+#\d+")
_LEAD_RE = re.compile(r"^(?:(?:hi|hello|hey)\b[\s,!]*)?((?:`?@[\w-]+`?(?:[\s,:]+|$)(?:and\s+)?)+)",
                      re.IGNORECASE)
_NOT_LOGINS = {"the", "them", "you", "everyone", "authors"}


def asked_in(body: Optional[str]) -> List[str]:
    """3.1.20: the people a hold or reminder comment asks: "Hi @dev-x, ...", "@dev-x the backport bot's model ...",
    or "Asked X on #N for this pull too" (also hand-written ones, #1234 and #1234)."""
    text = "\n".join(ln for ln in (body or "").splitlines()
                     if not ln.lstrip().startswith("<!--")).strip()
    m = _ASKED_RE.match(text) or _LEAD_RE.match(text)
    if not m:
        return []
    names = [t.strip("`@") for t in re.findall(_LOGIN_TOKEN, m.group(1))]
    return [n for n in dict.fromkeys(names) if n.lower() not in _NOT_LOGINS | {"and"}]


def askable(login: str, viewer: Optional[str] = None) -> bool:
    from . import comments
    l = (login or "").lower()
    return bool(l) and not _is_bot(login) and l != (viewer or "").lower() \
        and l not in {x.lower() for x in config.AI_ASK_NEVER_LOGINS} \
        and login not in comments._NON_AUTHOR_LOGINS


def targets(st: Dict[str, Any]) -> List[str]:
    """Whom the pull's sign-off is waiting on: the people last asked, else the authors."""
    return list(st.get("asked") or st.get("authors") or [])


def ask_logins(st: Dict[str, Any], today: Optional[datetime.date] = None) -> List[str]:
    """targets() less anyone away (config.AWAY)."""
    return [a for a in targets(st) if not config.away_until(a, today)]


def assign_asked(owner: str, repo: str, num: str, logins: List[str],
                 token: Optional[str]) -> str:
    """3.1.25: whoever a sign-off ask or reminder names is also assigned, additively; some
    reviewers watch their assigned pulls, not @-mentions. PRTRIAGE_NO_HANDBACK=1 opts out."""
    import os

    from . import comments
    logins = [x for x in logins or [] if not config.away_until(x)]
    if not logins or os.environ.get("PRTRIAGE_NO_HANDBACK", "").strip():
        return ""
    res = comments.add_pr_assignees(owner, repo, num, logins, token)
    if res.get("ok"):
        return "  [👤 assigned " + " ".join(f"@{x}" for x in res.get("assigned") or logins) + "]"
    return f"  [👤 assign failed ({res.get('error', '')})]"


def away_of(st: Dict[str, Any], today: Optional[datetime.date] = None) -> List[Tuple[str, str]]:
    return [(a, u) for a in targets(st) for u in [config.away_until(a, today)] if u]


def _day(until: str) -> str:
    try:
        d = datetime.date.fromisoformat(until)
    except ValueError:
        return until
    return f"{d:%B} {d.day}"


def ask_text(st: Dict[str, Any]) -> str:
    who = _mentions(ask_logins(st))
    lead = f"{who} the backport bot's" if who else "The backport bot's"
    base = f" to `{st['base']}`" if st.get("base") else ""
    out = "If you're out" if st.get("team") else "If the original authors are out"
    return (f"{lead} model resolved a merge conflict to backport this change{base} "
            f"(`{config.AI_CONFLICT_LABEL}`), so a person needs to check the resolution before "
            f"it can forward. Please review the resolved files listed in the description, then "
            f"approve the pull or comment `LGTM`. {out}, anyone in the "
            f"`product` GitHub org can sign off; the person forwarding it can't. prtriage "
            f"and the forward script hold it until then, and a push after the sign-off needs a new one.")


def group_text(others: List[str]) -> str:
    return (f"\n\nThe same request is open on {', '.join('#' + n for n in others)}; one review "
            f"pass can cover them all.") if others else ""


_POINTER_RE = re.compile(r"\b(?:Asked|Reminded) .+? on #(\d+) for this pull too")


def sibling_text(st: Dict[str, Any]) -> str:
    sib, login = st["sibling"]
    who = _mentions(ask_logins(st))
    lead = f"{who} #{sib}" if who else f"#{sib}"
    base = f" on `{st['base']}`" if st.get("base") else ""
    return (f"{lead} carried this request too, and it is closed now: `{login}` approved its "
            f"conflict resolution there. This pull has its own resolution{base}, so it is "
            f"still held. Since #{sib}'s resolution was approved, this one likely holds up as "
            f"well; please check the resolved files here, then approve the pull or comment "
            f"`LGTM`.")


def pointer_text(first: str, kind: str = "asked", st: Optional[Dict[str, Any]] = None) -> str:
    names = ask_logins(st) if st else []
    who = (config.PLATFORM_TEAM_AI_REVIEWER if (st or {}).get("team")
           else " and ".join(names) if names else "the authors")
    return (f"{'Reminded' if kind == 'remind' else 'Asked'} {who} on #{first} for this "
            f"pull too: a person needs to check `{config.AI_CONFLICT_LABEL}`'s resolution here "
            f"before it can forward (approve the pull or comment `LGTM`).")


def remind_text(st: Dict[str, Any]) -> str:
    who = _mentions(ask_logins(st))
    lead = f"{who} a" if who else "A"
    return (f"{lead} reminder: this pull still needs a sign-off on the model's conflict "
            f"resolution before it can forward. Please check the resolved files, then approve "
            f"the pull or comment `LGTM`. If you're not the right person, anyone in the "
            f"`product` GitHub org other than the forwarder can sign off.")


def reviewer_text(st: Dict[str, Any]) -> str:
    """3.1.20: the ask to the master change's reviewer while everyone asked is away (modeled
    on the hand-written ask on #1234)."""
    m = st.get("master") or {}
    gone = st.get("away") or []
    names = " and ".join(f"@{a}" for a, _u in gone) or "the author"
    until = _day(max(u for _a, u in gone)) if gone else ""
    authors = " and ".join(f"@{a}" for a in st.get("authors") or [])
    owner = f"{authors}'s" if authors else "the"
    ticket = f" for {m['ticket']}" if m.get("ticket") else ""
    out = (f" {'is' if len(gone) < 2 else 'are'} out until {until}" if until else " is out")
    base = f" to `{st['base']}`" if st.get("base") else ""
    return (f"Hi {_mentions(m.get('reviewers') or [])}, you reviewed {owner} master change"
            f"{ticket}, and {names}{out}. Could you check the AI conflict resolution on its "
            f"backport{base} (`{config.AI_CONFLICT_LABEL}`)? A person needs to check it "
            f"before it can forward. If it looks right, approve the pull or comment `LGTM`.")


def signed_text(signer: Tuple[str, str, str]) -> str:
    login, how, at = signer
    return (f"`{login}` signed off the AI conflict resolution ({how}, {at}). prtriage added "
            f"`{config.AI_CONFLICT_SIGNOFF_LABEL}`, so this pull can forward.")


def rehold_text(st: Dict[str, Any]) -> str:
    who = _mentions(ask_logins(st))
    lead = f"{who} " if who else ""
    if st.get("stale"):
        login, how, _at = st["stale"]
        why = (f"new commits were pushed after `{login}`'s sign-off ({how}), so this pull is "
               f"held again")
    else:
        why = (f"`{config.AI_CONFLICT_SIGNOFF_LABEL}` was added without a sign-off prtriage can "
               f"verify (an Approve review or `LGTM` comment from a `product` org member "
               f"other than the forwarder), so this pull is held again")
    return (f"{lead}{why}. Please review the current changes, then approve the pull or comment "
            f"`LGTM`.")


def waiting_text(st: Dict[str, Any]) -> str:
    rq = st.get("requests") or {}
    asked = rq.get("asked") or {}
    if not asked:
        names = ", ".join(f"@{a}" for a in st.get("asked") or [])
        return f"asked {names} in a comment" if names else "prtriage asked in a comment"
    parts = ["review requested from " + ", ".join(
        f"@{a}" + (f" since {at[:10]}" if at else "") for a, at in asked.items())]
    parts += [f"@{a} commented without approving" for a in rq.get("commented") or []]
    parts += [f"@{actor or '?'} removed the request to @{who}, still held"
              for who, actor in rq.get("removed") or []]
    return "; ".join(parts)


def away_line(owner: str, repo: str, st: Dict[str, Any], token: Optional[str]) -> str:
    """3.1.20: the board row for a pull whose every asked person is away; looks up (once per
    ticket) who approved the master change and leaves it in st["master"]."""
    from . import master_reviewer
    gone = st.get("away") or []
    who = ", ".join(f"@{a}" for a, _u in gone)
    until = max(u for _a, u in gone)[5:] if gone else ""
    head = f"{who} away until {until}: ask the master reviewer"
    exclude = list(st.get("authors") or []) + [a for a, _u in gone]
    m = master_reviewer.find(st.get("title"), st.get("body"), exclude, token)
    st["master"] = m
    teams = ", ".join(m.get("team_pulls") or [])
    if m.get("reviewers"):
        return (f"{head}, {_mentions(m['reviewers'])} (approved {teams}); would ask them "
                f"here, no reminder to {who}")
    if not m.get("ticket"):
        return f"{head}; no LPD ticket in the title to find it, so ask someone by hand"
    if not m.get("read"):
        return (f"{head}; couldn't read {m['ticket']}'s master pull, so ask someone by hand "
                f"(no reminder posted)")
    if not teams:
        return (f"{head}; {m['ticket']}'s master pull isn't a forward from a team fork, so "
                f"ask someone by hand (no reminder posted)")
    return (f"{head}; nobody approved {m['ticket']}'s master change ({teams}), so ask someone "
            f"in the `product` org by hand (no reminder posted)")


def classify(records: List[Dict[str, Any]], token: Optional[str],
             repo_filter: str, now: Optional[datetime.date] = None,
             replaced: Optional[Dict[str, str]] = None) -> Dict[str, List[Tuple[str, str, str, Dict[str, Any]]]]:
    from . import comments
    out: Dict[str, List[Tuple[str, str, str, Dict[str, Any]]]] = {
        "ask": [], "release": [], "refresh": [], "rehold": [], "waiting": [], "unreadable": [],
        "remind": [], "overdue": [], "landed": [], "replaced": [], "replied": [],
        "sibling": [], "away": []}
    seen: set = set()
    for r in records:
        target = ((r.get("_audit") or {}).get("target") or "").strip()
        m = comments._PR_PARTS_REGEX.match(target)
        if not m or repo_filter not in target or m.group(3) in seen:
            continue
        owner, repo, num = m.group(1), m.group(2), m.group(3)
        seen.add(num)
        st = _state(owner, repo, num, token)
        if st.get("ai") is False:
            continue
        row = (owner, repo, num, st)
        if not st.get("readable"):
            out["unreadable"].append(row)
        elif st.get("signer"):
            if not st.get("signed_label"):
                out["release"].append(row)
            elif not st.get("label_fresh"):
                out["refresh"].append(row)
        elif st.get("signed_label"):
            out["rehold"].append(row)
        elif _landed(r):
            out["landed"].append(row)
        elif num in (replaced or {}):
            out["replaced"].append(row)
        else:
            kind = _ask_kind(owner, repo, st, token, now)
            if kind != "replied" and targets(st) and not ask_logins(st, now):
                st["away"] = away_of(st, now)
                kind = "away"
            out[kind].append(row)
    return out


def _ask_kind(owner: str, repo: str, st: Dict[str, Any], token: Optional[str],
              now: Optional[datetime.date]) -> str:
    if not st.get("noticed") and not (st.get("requests") or {}).get("asked"):
        return "ask"
    if st.get("replied"):
        return "replied"
    if _sibling_done(owner, repo, st, token):
        return "sibling"
    reminded, asked = st.get("reminded_at") or "", st.get("asked_at") or ""
    if _due(max(reminded, asked), now):
        return "overdue" if reminded and reminded >= asked else "remind"
    return "waiting"


def _sibling_done(owner: str, repo: str, st: Dict[str, Any], token: Optional[str]) -> bool:
    sib = st.get("pointer")
    if not sib:
        return False
    s = _state(owner, repo, sib, token)
    if not (s.get("ai") and s.get("readable") and s.get("open") is False and s.get("signer")):
        return False
    st["sibling"] = (sib, s["signer"][0])
    return True


def _landed(record: Dict[str, Any]) -> bool:
    """3.0.53: the pull's change is already on the upstream fork (#1234, #1234), so it closes; no ask."""
    verdict = ((record.get("result") or {}).get("verdict") or {})
    return ((verdict.get("landing") or {}).get("state") == "landed")


def workdays_between(start: str, end: datetime.date) -> int:
    """Weekdays after `start`'s date up to and including `end` (0 when unreadable)."""
    try:
        day = datetime.date.fromisoformat(start[:10])
    except ValueError:
        return 0
    n = 0
    while day < end:
        day += datetime.timedelta(days=1)
        n += day.weekday() < 5
    return n


def _due(since: Optional[str], now: Optional[datetime.date]) -> bool:
    return bool(since) and workdays_between(since, now or datetime.date.today()) \
        >= config.AI_REVIEW_REMIND_WORKDAYS


def board_step(records: List[Dict[str, Any]], token: Optional[str], apply: bool,
               repo_filter: str, interactive: bool,
               prompt: Callable[[str], str],
               replaced: Optional[Dict[str, str]] = None) -> None:
    """Print the AI-resolution holds and, on `apply` or a [y/N], ask / release / re-hold."""
    from . import github_writes, comments
    c = classify(records, token, repo_filter, replaced=replaced)
    c.setdefault("away", [])
    if not any(c.values()):
        return
    builds = {}
    for rec in records:
        m = comments._PR_PARTS_REGEX.match(((rec.get("_audit") or {}).get("target") or "").strip())
        if m:
            builds.setdefault(m.group(3), double_agent.build_state(rec))
    for rows in c.values():
        for _o, _r, num, st in rows:
            st["build"] = "failed" if st.get("ci_compile") else builds.get(num, "unbuilt")
    print("\n" + "─" * 70)
    print(f"🤖 AI-resolved conflicts (`{config.AI_CONFLICT_LABEL}`): held until a person other "
          f"than you signs off")
    for _o, _r, num, st in c["release"]:
        login, how, _at = st["signer"]
        print(f"    ✅ #{num}  signed off by @{login} ({how}); would add "
              f"`{config.AI_CONFLICT_SIGNOFF_LABEL}`")
    for _o, _r, num, st in c["refresh"]:
        login, how, _at = st["signer"]
        print(f"    🔄 #{num}  signed off again by @{login} ({how}) after the last push; would "
              f"re-add `{config.AI_CONFLICT_SIGNOFF_LABEL}` so the forward script sees a sign-off newer than "
              f"the head")
    for _o, _r, num, st in c["rehold"]:
        why = (f"pushed to after @{st['stale'][0]}'s sign-off" if st.get("stale")
               else "label added without a sign-off prtriage can verify")
        print(f"    ↩ #{num}  {why}; would remove `{config.AI_CONFLICT_SIGNOFF_LABEL}` and ask "
              f"again")
    for _o, _r, num, st in c["ask"]:
        who = _mentions(ask_logins(st)) or "(no human commit author found)"
        team = f" ({st['team']})" if st.get("team") else ""
        print(f"    → #{num}  would ask {who}{team} to review the resolution")
    for _o, _r, num, st in c["remind"]:
        print(f"    🔔 #{num}  no sign-off since {st['asked_at'][:10]}; would remind "
              f"{_mentions(ask_logins(st)) or 'the authors'}")
    for _o, _r, num, st in c["sibling"]:
        sib, login = st["sibling"]
        print(f"    ↪ #{num}  #{sib} (same request) is closed with @{login}'s sign-off; would "
              f"ask {_mentions(ask_logins(st)) or 'the authors'} here")
    for _o, _r, num, st in c["waiting"]:
        print(f"    ⏸  #{num}  awaiting sign-off: {waiting_text(st)}")
    for _o, _r, num, st in c["overdue"]:
        print(f"    ⏰ #{num}  reminded {st['reminded_at'][:10]}, still no sign-off: ask someone "
              f"else in the `product` org to review it")
    for _o, _r, num, st in c["replied"]:
        login, at, url = st["replied"]
        print(f"    💬 #{num}  @{login} replied {at[:10]}, no reminder: read it"
              + (f" ({url})" if url else ""))
    for o, r, num, st in c["away"]:
        print(f"    🏖 #{num}  {away_line(o, r, st, token)}")
    for _o, _r, num, _st in c["replaced"]:
        print(f"    ⏭  #{num}  #{replaced[num]} carries the same ticket on this branch and goes "
              f"forward, no ask")
    for _o, _r, num, _st in c["landed"]:
        print(f"    ⏭  #{num}  already on the upstream fork, no ask (close it instead)")
    if c["unreadable"]:
        print("    ⚠️  couldn't read the sign-off state, held: "
              + ", ".join(f"#{n}" for _o, _r, n, _s in c["unreadable"]))
    reviews = double_agent_step(c, token)
    relayout = double_agent_relayout(c)
    if relayout:
        print(f"    🕵 would update {len(relayout)} double-agent comment(s) to the current layout "
              f"(edited in place, no mentions): "
              + ", ".join(f"#{x[2]}" for x in relayout))
    da_recs = {num: rec for _o, _r, num, _st, rec in reviews}
    reask = [row for row in c["away"] if (row[3].get("master") or {}).get("reviewers")]
    writes = (c["release"] + c["refresh"] + c["rehold"] + c["ask"] + c["remind"] + c["sibling"]
              + reask)
    if not writes and not reviews and not relayout:
        return
    do = apply
    if not apply and interactive:
        ans = prompt(f"\n   Apply AI-review changes ({len(c['release']) + len(c['refresh'])} "
                     f"release, "
                     f"{len(c['ask']) + len(reask)} ask, "
                     f"{len(c['remind']) + len(c['sibling'])} remind, "
                     f"{len(c['rehold'])} re-hold, {len(reviews)} double-agent review, "
                     f"{len(relayout)} review relayout)? "
                     f"[y/N] ")
        do = (ans or "").strip().lower() in ("y", "yes")
    if not do:
        print("   (dry-run - nothing changed; --apply or answer y to act)")
        return
    full = lambda o, r: f"{o}/{r}"                                     # noqa: E731
    for o, r, num, st in c["release"]:
        lab = comments.add_pr_labels(o, r, num, [config.AI_CONFLICT_SIGNOFF_LABEL], token)
        ok = lab.get("ok") and github_writes._comment(
            token, full(o, r), num, f"{_SIGNED_MARKER}\n{signed_text(st['signer'])}")
        if ok:
            st.update(signed_label=True, label_fresh=True)
        print(f"    ✅ #{num}  " + ("released" if ok else f"release incomplete ({lab})"))
    for o, r, num, st in c["refresh"]:
        comments.remove_pr_label(o, r, num, config.AI_CONFLICT_SIGNOFF_LABEL, token)
        lab = comments.add_pr_labels(o, r, num, [config.AI_CONFLICT_SIGNOFF_LABEL], token)
        ok = lab.get("ok") and github_writes._comment(
            token, full(o, r), num, f"{_SIGNED_MARKER}\n{signed_text(st['signer'])}")
        if ok:
            st["label_fresh"] = True
        print(f"    🔄 #{num}  " + ("released again" if ok else f"release incomplete ({lab})"))
    for o, r, num, st in c["rehold"]:
        rm = comments.remove_pr_label(o, r, num, config.AI_CONFLICT_SIGNOFF_LABEL, token)
        ok = github_writes._comment(token, full(o, r), num, f"{_REHOLD_MARKER}\n{rehold_text(st)}")
        print(f"    ↩ #{num}  " + ("held again" if ok else f"re-hold incomplete ({rm})"))
    for _o, _r, _n, st in reask:
        st["asked"] = list(st["master"]["reviewers"])
    for kind, marker, text, rows_of in (
            ("ask", _MARKER, ask_text, c["ask"]),
            ("remind", _REMIND_MARKER, remind_text, c["remind"]),
            ("sibling", _REMIND_MARKER, sibling_text, c["sibling"]),
            ("reviewer", _MARKER, reviewer_text, reask)):
        for rows in by_authors(rows_of):
            first = rows[0][2]
            for i, (o, r, num, st) in enumerate(rows):
                body = (text(st) + group_text([x[2] for x in rows[1:]]) if i == 0
                        else pointer_text(first, "asked" if kind == "reviewer" else
                                          "remind" if kind == "sibling" else kind, st))
                body += double_agent.ask_line(
                    da_recs.get(num) or double_agent.cached(num, st.get("head") or ""),
                    st.get("build"))
                ok = github_writes._comment(token, full(o, r), num, f"{marker}\n{body}")
                assigned = ""
                if ok:
                    assigned = assign_asked(o, r, num, ask_logins(st), token)
                verb = "reminded" if kind in ("remind", "sibling") else "asked"
                print(f"    {'🔔' if verb == 'reminded' else '→'} #{num}  "
                      + ((verb if i == 0 else f"{verb} (pointer to #{first})") if ok
                         else "couldn't post; ask by hand") + assigned)
    for o, r, num, st, rec in reviews:
        mention = None if double_agent.both_pass(rec) else ask_logins(st)
        ok = github_writes._comment(token, full(o, r), num,
                                  double_agent.comment_text(rec, mention, st.get("build")))
        assigned = ""
        if ok:
            double_agent.ledger(rec, bool(st.get("compile_label")), st.get("build"))
            st.setdefault("da_heads", set()).add(rec["head"])
            if mention:
                assigned = assign_asked(o, r, num, mention, token)
        print(f"    🕵 #{num}  " + ("double-agent review posted" if ok
                                   else "couldn't post the double-agent review") + assigned)
    for o, r, num, cid, rec, *build in relayout:
        ok = github_writes._edit_comment(token, full(o, r), cid,
                                       double_agent.comment_text(rec, None, (build or [None])[0]))
        print(f"    🕵 #{num}  " + ("double-agent review updated to the current layout" if ok
                                   else "couldn't update the double-agent review"))


_DA_KINDS = ("ask", "remind", "sibling", "waiting", "overdue", "replied", "rehold", "away")


def double_agent_relayout(c: Dict[str, List[Tuple[str, str, str, Dict[str, Any]]]]
                          ) -> List[Tuple[str, str, str, Any, Dict[str, Any]]]:
    """3.1.2: the review on a held pull's current head, posted in an older layout, is edited
    in place to the current one (no mentions, so nobody is notified again). 3.1.5: also when
    CI's compile state for that head changed since it was posted."""
    out = []
    for k in _DA_KINDS:
        for o, r, num, st in c.get(k, []):
            got = (st.get("da_comments") or {}).get(st.get("head") or "")
            if not got:
                continue
            build = st.get("build")
            posted = got[2] if len(got) > 2 else None
            if got[1] >= double_agent.LAYOUT and (not build or posted == build):
                continue
            rec = double_agent.cached(num, st["head"])
            if rec:
                out.append((o, r, num, got[0], rec, build))
    return sorted(out, key=lambda x: int(x[2]))


def double_agent_step(c: Dict[str, List[Tuple[str, str, str, Dict[str, Any]]]],
                      token: Optional[str]) -> List[Tuple[str, str, str, Dict[str, Any], Dict[str, Any]]]:
    """3.1.0: two models review each held resolution once per head (double_agent.py); the
    verdicts print on every board and post on --apply. Never touches the hold.
    3.1.16: at most DOUBLE_AGENT_MAX_PER_BOARD pulls that need the models per board, taken in
    turn so the next boards reach the rest; cached reviews and siblings with the same
    resolution take no slot, a head CI couldn't compile isn't reviewed, and a pull whose last
    review got no answer waits at the back."""
    import concurrent.futures as cf
    from . import local_clone as rfc
    root = rfc.portal_root()
    if not (root and double_agent.enabled()):
        return []
    rows = [row for k in _DA_KINDS for row in c.get(k, [])
            if row[3].get("head") and row[3].get("open", True)
            and row[3]["head"] not in (row[3].get("da_heads") or set())]
    broken = [row for row in rows if row[3].get("build") == "failed"]
    if broken:
        print(f"    🕵 not reviewed, CI found a compile problem at the head: "
              + ", ".join(f"#{r[2]}" for r in sorted(broken, key=lambda x: int(x[2]))))
    failed = double_agent.failed_heads()
    rows = sorted((row for row in rows if row[3].get("build") != "failed"),
                  key=lambda x: (failed.get(x[2]) == x[3]["head"], int(x[2])))
    if not rows:
        return []

    def prep(row: Tuple[str, str, str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        o, r, num, st = row
        if not double_agent.ensure_local(root, o, r, num, st["head"]):
            return None
        body, origin = resolution_body(o, r, st.get("body") or "", token)
        return double_agent.prepare(num, st["head"], st.get("base") or "",
                                    st.get("title") or "", body, st.get("commits") or [],
                                    root, origin)

    cap, n = config.DOUBLE_AGENT_MAX_PER_BOARD, config.DOUBLE_AGENT_CONCURRENCY
    preps: List[Tuple[Tuple[str, str, str, Dict[str, Any]], Optional[Dict[str, Any]]]] = []
    keys: List[Any] = []
    i = 0
    with cf.ThreadPoolExecutor(n) as ex:
        while i < len(rows) and len(keys) < cap:
            chunk = rows[i:i + n]
            for row, p in zip(chunk, ex.map(prep, chunk)):
                if p and "prompt" in p:
                    p["slot"] = p.get("key") or ("pull", row[2])
                    if p["slot"] not in keys:
                        if len(keys) >= cap:
                            break
                        keys.append(p["slot"])
                preps.append((row, p))
                i += 1
        asked = [p for _row, p in preps if p and "prompt" in p]
        firsts = {}
        for p in asked:
            firsts.setdefault(p["slot"], p)
        done = dict(zip(firsts, ex.map(lambda p: double_agent.finish(p, root), firsts.values())))
    out = []
    for row, p in preps:
        rec = None
        if p and "prompt" in p:
            first = done.get(p["slot"])
            rec = first if firsts[p["slot"]] is p else (first and double_agent.adopt(p, first))
        elif p:
            rec = p["rec"]
        if not rec:
            print(f"    🕵 #{row[2]}  double agent: no review (no backport-bot section on this pull or "
                  f"the pulls it resends, or a model gave no answer)")
            continue
        flag = " + compile label" if row[3].get("compile_label") else ""
        via = f", via #{rec['origin']}'s backport-bot section" if rec.get("origin") else ""
        sib = f", same resolution as #{rec['sibling_of']}" if rec.get("sibling_of") else ""
        print(f"    🕵 #{row[2]}  double agent: "
              f"{double_agent.summary(rec, row[3].get('build'))}{via}{sib}{flag}")
        out.append(row + (rec,))
    rest = rows[i:]
    if firsts or rest:
        nxt = f" (next: #{rest[0][2]})" if rest else ""
        print(f"    🕵 {len(firsts)} reviewed this board, {len(rest)} waiting{nxt}")
    return out


def resolution_body(owner: str, repo: str, body: str, token: Optional[str],
                    hops: int = 3) -> Tuple[str, Optional[str]]:
    """3.1.5: the body that carries the backport bot's resolution sections, and the pull it came from. A
    resend (#1234, #1234) names its original under "Previous pull requests:" and keeps
    only its own text, so the original's body is read, up to `hops` resends back."""
    num: Optional[str] = None
    seen: set = set()
    for _ in range(hops + 1):
        if double_agent.sections(body):
            return body, num
        prev = [p for p in double_agent.previous_pulls(body) if p not in seen]
        if not prev:
            break
        num = prev[0]
        seen.add(num)
        pull = _get(f"{_API}/{owner}/{repo}/pulls/{num}", token)
        body = (pull or {}).get("body") or "" if isinstance(pull, dict) else ""
    return "", None


def by_authors(rows: List[Tuple[str, str, str, Dict[str, Any]]]
               ) -> List[List[Tuple[str, str, str, Dict[str, Any]]]]:
    """3.0.53: one @-mention per author set; the set's other pulls get a pointer comment that
    still carries the marker, so each pull counts as asked."""
    groups: Dict[Tuple[str, ...], List[Tuple[str, str, str, Dict[str, Any]]]] = {}
    for row in rows:
        names = (row[3].get("master") or {}).get("reviewers") if row[3].get("away") \
            else ask_logins(row[3])
        key = tuple(sorted(a.lower() for a in names or [])) or (row[2],)
        groups.setdefault(key, []).append(row)
    return [sorted(g, key=lambda x: int(x[2])) for g in groups.values()]
