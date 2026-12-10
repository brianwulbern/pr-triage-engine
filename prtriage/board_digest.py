#!/usr/bin/env python3
"""Boil a board run's log down to what a person acts on.

A board run with --apply prints a few hundred lines: per-pull progress, every comment it
posted or would post, asks, reminders, holds. The digest keeps the board's header, its counts,
the pull numbers per section (whole lines only for the sections that need reading: DO NOT
LAND, BLOCKED, INVESTIGATE, STOP), the lines that need a decision, and folds the repetitive
ask and hold lines into one numbered list per kind.

    python -m prtriage.board_digest board.log
"""
import re
import sys

W = 160
DETAIL = re.compile(r"DO NOT LAND|BLOCKED|INVESTIGATE|STOP")
GROUPS = [
    ("⏰ stale asks, need a new reviewer", re.compile(r"^\s*⏰ #(\d+)")),
    ("🔔 reminded", re.compile(r"^\s*🔔 #(\d+)  reminded")),
    ("🔔 would remind", re.compile(r"^\s*🔔 #(\d+)  no sign-off")),
    ("⏸ awaiting sign-off", re.compile(r"^\s*⏸  #(\d+)")),
    ("🛢 database team held", re.compile(r"^🛢️\s+already held.*?: ([#\d, ]+) \u2014")),
]
KEEP = re.compile(
    r"^🔧 prtriage|GitHub budget low|Traceback|Error|"
    r"WOULD POST|  (updated|posted|new): https|"
    r"💬 #\d+ +@|💡 #|🔴 https|post the CI trigger on:|CI trigger posted|"
    r"^🟢 FORWARD-SAFE \(|^▶ the forward script|goes forward|🤖 held for|\u2014 \d+ posted|^⏱|"
    r"^🔀 |🔁 rebase #|🔁 needs a rebase|^⏳ CI still running|^Nothing moved since|^--only:|"
    r"^⛓️  base-blocked|^👤 your own|database team hold quiet")


def cut(s):
    s = s.strip()
    return s if len(s) <= W else s[:W] + "…"


def digest(path):
    lines = open(path, encoding="utf-8", errors="replace").read().splitlines()
    out, groups, in_board, sec, detail = [], {g: [] for g, _ in GROUPS}, False, None, False
    for ln in lines:
        if "OPEN-PR READINESS BOARD" in ln:
            in_board = True
            out.append(cut(ln.strip("═ ")))
            continue
        if in_board:
            if re.match(r"^\s+(⛔|🔴|🟠|⚠️|⏳|🟢|🔵) \d+", ln):
                out.append("counts: " + ln.strip())
                in_board = False
            elif re.match(r"^\S.*\(\d+\)$", ln):
                sec, detail = ln.strip(), bool(DETAIL.search(ln))
                out.append(sec + ("" if detail else ":"))
            elif re.match(r"^    #\d+", ln):
                if detail:
                    out.append("  " + cut(ln))
                else:
                    out[-1] += " " + ln.split()[0]
            continue
        hit = False
        for g, rx in GROUPS:
            m = rx.search(ln)
            if m:
                groups[g].extend(re.findall(r"\d+", m.group(1)))
                hit = True
        if not hit and KEEP.search(ln):
            out.append(cut(ln))
    for g, nums in groups.items():
        if nums:
            nums = list(dict.fromkeys(nums))
            out.append(f"{g} ({len(nums)}): " + " ".join("#" + n for n in nums))
    return "\n".join(out)


if __name__ == "__main__":
    print(digest(sys.argv[1]))
