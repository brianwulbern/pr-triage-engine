# PR triage engine

Turns a noisy CI run into one confident verdict on whether a pull request is ready to land, then
posts that verdict to the PR without spamming the thread. It triages a whole queue of open PRs
concurrently while staying inside GitHub's rate limits.

> This is a generalized, sanitized extract of an internal tool used to gate backport pull requests
> on a large product. The two external services it depends on (an internal test-reporting service
> and the organization's GitHub) are replaced here by small mocks in `prtriage/mocks.py`, so the
> demo runs offline. There is no real customer data, no credentials, and no internal references in
> this repository. The rate governor, the classifier, the comment engine, and the board-limit logic
> are the real implementation, extracted as-is; the verdict ladder is a condensed version of the
> production one.

## Why it exists

On a long-lived release branch, most CI runs are red, and most of that red has nothing to do with
the pull request: flaky tests, infrastructure hiccups, tests that are already failing on the base
branch. Reviewers end up either re-reading every failure by hand or learning to ignore red builds,
which is how a real break gets through. This engine does the reading. For each PR it separates
failures the change caused from failures it merely inherited, and says so in one line a reviewer
can act on.

## How it works

```
 CI results ─┐
             ├─▶ classifier ─▶ verdict ladder ─▶ comment engine ─▶ PR thread
 PR diff  ───┘   (history)      (one verdict)     (edit / new / skip)
                     ▲                                  ▲
                     └──────── GitHub governor ─────────┘
                        (pacing, buckets, breaker)
 board: runs the pipeline for many PRs at once and groups them by verdict
```

### Classifier (`prtriage/classifier.py`)

Looks at each failing test's recent history on other pull requests. A test that fails the same way
on most other PRs is standing on the base branch. One that flips between pass and fail is flaky.
One whose error matches a known infrastructure signature (a network reset, an HTML error page where
JSON was expected, a full disk) is environmental. What is left is genuinely new. Error matching is
fuzzy (normalized prefixes, then a similarity ratio), because the same failure rarely produces
byte-identical stack traces twice.

### Verdict ladder (`prtriage/verdict.py`)

Turns classified failures plus facts about the diff into one verdict, from most to least decisive:
a compile break in a module the change edits, a failure in code the change edits, a failure in an
edited module that usually passes (re-run to decide), base noise that sits in an edited module
(masking), thin coverage, then noise elsewhere. The rules it encodes:

* **Never call a real break green.** Calling a real break safe is the worst error; blaming the
  change for base noise is the second worst. When the evidence is short, the verdict holds.
* **A hold names what is missing.** "Not ready: this usually passes, so one red run can't tell a
  fresh break from a one-off. Re-run at this commit." Not "might be related".
* **Base noise can mask a real break.** A failure that is standing on the base does not implicate
  the change, unless it sits in a module the change edits, where it can hide one. That case never
  reads green.
* **Zero failures over a run that barely executed proves nothing.**

### GitHub governor (`prtriage/governor.py`)

Every GitHub call goes through one process-wide governor:

* **Adaptive pacing.** A small baseline spacing between request starts. Each rate-limit response
  widens it (multiplicatively) and a streak of clean responses narrows it back (additively).
  Retry-After is honored.
* **Concurrency cap.** A semaphore bounds in-flight GitHub requests independently of the pacing,
  because GitHub's secondary limit trips on simultaneity, not just rate.
* **Circuit breaker.** After enough consecutive throttled responses it stops pacing and fails fast,
  so a run that has hit a hard wall ends in seconds instead of grinding for an hour.
* **Isolated buckets.** GitHub meters code search in its own tiny bucket (10 requests a minute),
  separate from the main budget. Exhausting it says nothing about the rest of GitHub, so it cools
  only that bucket until its reset time. (This was a real bug: code-search exhaustion used to widen
  the spacing for every call and abort whole boards while most of the budget sat unused.)
* **Telemetry.** Every throttle is appended to a local log with the endpoint and bucket, because
  the secondary limit is invisible to GitHub's own rate-limit endpoint. Read the log before
  theorizing about why a run slowed down.

### Comment engine (`prtriage/comments.py`)

One self-updating comment per PR, identified by a hidden marker and carrying a hidden signature of
the conclusion:

* **Same conclusion:** edit the existing comment in place, no new notification.
* **Changed conclusion:** post a new comment and leave the old one as a paper trail.
* **Same conclusion, but the thread moved on:** post fresh at the bottom so the verdict isn't
  buried, but only if there is something new to say. A number that drifts on its own (how far
  behind base the branch is) is not news unless it crosses into rebase-needed territory.
* **Reads the thread first.** If a human already offered a fix (a commit link or a sha to
  cherry-pick) that the PR hasn't picked up, the post leads with that instead of telling the
  authors to fix the PR as if nobody had helped.
* **Never duplicates on a bad read.** If listing the existing comments fails (a rate limit, a
  network error), it skips the post rather than creating blind. It never posts to a closed PR.

### Board (`prtriage/board.py`, `prtriage/board_limits.py`)

Triages many PRs concurrently and groups them by verdict. Before starting it probes the budget it
can see (the free rate-limit endpoint) and the one it can't (a single cheap authenticated call that
reveals an active secondary limit). If the governor falls into a crawl mid-run, the board stops
with a partial result instead of grinding, but only when enough PRs remain for grinding to be the
worse option: a short tail always finishes.

### Sign-off hold for AI-resolved conflicts (`prtriage/ai_review.py`)

When the backport bot lets a model resolve a merge conflict, the pull is held until a person who
isn't the forwarder signs off: an Approve review or a short `LGTM` comment from an org member,
newer than the pull's head. A push after the sign-off holds it again.

* **One ask per person.** Pulls waiting on the same authors get a single mention that lists the
  others; the rest get a pointer comment with no mention.
* **One reminder, then escalation.** Two working days without a sign-off get one reminder; after
  that the board suggests asking someone else rather than posting again.
* **Team routing.** A pull that changes code CODEOWNERS gives a team, or that a team member wrote,
  asks that team's designated reviewer instead of each author.

### Waiting on a person (`prtriage/waiting.py`)

A pull can pass every check and still not be ready, because someone asked a question about it.
Two signals keep a green out of the forward set: a teammate labeled it `waiting_for_dev` after its
latest push (the tool's own hand-back label doesn't count), or your latest plain comment on it asks
an @-mentioned person something and none of them has replied, reviewed, or pushed since. The board
lists these with the reason instead of dropping them silently.

### Re-run reconciliation (`prtriage/run_reconciliation.py`)

A pull's trigger is often built more than once. Comparing a test across those runs is the strongest
reliability signal there is: at the same commit, a test that passed and then failed is flaky, and
one that failed every time reproduced. A pass from a run whose compile gate was red doesn't count,
since that run never built the code that fails now.

### Moved-only board (`prtriage/moved.py`)

Most open pulls haven't changed since the last board: same head, same CI builds, same sign-off
state. The moved-only board reuses the board's cache key to split the open pulls three ways:
unchanged (left off at any age, so a settled red isn't re-read every day), running (something
changed but the CI test gates haven't finished or haven't been posted), and moved, the only ones
worth reading now. A test gate that has sat pending for a day counts as moved, not running, so a
stuck run gets looked at. The GitHub reads and the cache it uses are small stand-ins here
(`ci_checks.py`, `pulls_cache.py`).

### A git call that can't hang the run (`prtriage/safe_git.py`)

A push runs the repository's hooks, and one slow hook used to stall a whole board. Git runs in
its own process session, so a timeout stops git and every hook it started, and the caller gets
exit status 124 with a message rather than an exception or an orphaned process.

### Board log digest (`prtriage/board_digest.py`)

A board run with `--apply` prints a few hundred lines. The digest keeps what a person acts on:
the board's counts, the pull numbers per section (full lines only for the sections that need
reading), and the lines that need a decision. Repeated asks, reminders and holds fold into one
numbered list per kind.

### Missing TypeScript imports (`prtriage/ts_import.py`)

When a backported spec uses a name the original change imported, the fix is one import, placed
the way the file's author would have: into the existing import from the same module, names in
order, broken into one name per line (keeping the block's indent) when the joined line would
pass the formatter's print width. Otherwise it's a new line in path order among the file's
imports of the same kind.

### Changed specs that never ran (`prtriage/spec_coverage.py`)

A green run says nothing about a test it never started. CI can skip Playwright for a pull, or run
it without the spec the pull changes, and either way the result reads green. This compares the
specs a pull adds, edits or renames with the specs that reached a result in any of its builds, and
names the ones that didn't run. When a build doesn't say which specs it ran, it reports nothing
rather than guess.

## Try the demo

```bash
python3 -m pip install -e ".[test]"
python3 demo.py        # five synthetic PRs through the whole pipeline, offline
python3 -m pytest -q   # the test suite
```

The demo triages five PRs against an in-memory GitHub: a clean run, one with only flaky and
infrastructure noise, a compile break where a reviewer has already offered the fix in the thread,
a usually-reliable failure that needs a re-run, and a masked failure whose earlier verdict comment
gets edited in place instead of duplicated. Partway through, code search runs out of its own
bucket; the governor summary at the end shows the rest of GitHub never slowed down.

## Layout

```
prtriage/
  governor.py          rate governor: pacing, concurrency cap, breaker, isolated buckets
  http_cache.py        pooled GitHub HTTP + ETag conditional GETs
  classifier.py        history-based failure classification
  baseline.py          rolling failure baseline (is the environment noisier than usual?)
  standing_registry.py failures seen across many PRs (standing on base)
  verdict.py           condensed verdict ladder + comment rendering
  comments.py          idempotent, thread-aware verdict comments
  board.py             concurrent readiness board
  board_limits.py      rate-limit preflight and early-abort decisions
  ai_review.py         sign-off hold for AI-resolved merge conflicts
  waiting.py           holds a ready pull that is waiting on a person's answer
  run_reconciliation.py  cross-run reconciliation of a pull's re-runs
  build_transition.py  a build's tests split by outcome
  github_writes.py     the comment write the sign-off hold uses
  moved.py             the moved-only board: moved, running, or unchanged
  ci_checks.py         the CI reads the moved-only board needs (condensed)
  pulls_cache.py       the board's per-pull record cache (condensed)
  safe_git.py          a git call that stops itself and its hooks on a timeout
  board_digest.py      boils a board run's log down to what a person acts on
  ts_import.py         adds a missing TypeScript import in the file's own style
  spec_coverage.py     names the changed Playwright specs no CI build ran
  config.py            tunables
  mocks.py             synthetic history + in-memory GitHub
demo.py                end-to-end demo
tests/                 the extracted production tests plus tests for the condensed parts
```

## Notice

Internal working tooling. All rights reserved, no license granted.
See `NOTICE.md`.
