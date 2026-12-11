---
name: merge
description: Watch an open pull request's CI and reviews until it is green, reviewed and mergeable, or blocked, and merge it when asked — one snapshot per poll covering GitHub check runs and commit statuses, each failure classified before acting (billing, infrastructure, caused by the branch, flaky), fixes pushed only for failures the branch caused, at most one rerun per infrastructure failure per commit, flakes recorded instead of rerun until green, human review comments answered only with the user's approval, Copilot review rounds driven until a review of the current head adds no threads, a `review` of the exact head before any merge, and a heartbeat and deadline on the wait. Use when asked to babysit, watch, shepherd, land or merge a PR, to "get CI green", to iterate with or resolve Copilot's review, or to keep an eye on a PR's checks and comments; and after pushing to a PR whose checks you are responsible for.
---

# Drive a PR to green

The loop is: snapshot, classify, act, wait, repeat. The part that goes wrong is
classification. A GitHub check that fails in two or three seconds with zero
steps and no runner is billing, not code: in one repository three PRs
each showed exactly that. Rerunning it cannot pass, and editing code to fix it
changes nothing.

A repository's CI may post commit statuses as well as check runs: a
self-hosted CI that reports through the statuses API, for one. Read both;
`gh pr checks` and the rollup show both, and a status has no Actions run
behind it.

Copilot review rounds have their own mechanics (thread pagination, the
`[bot]` re-request, re-raised findings); they are in
`${CLAUDE_SKILL_DIR}/references/copilot.md`, which drives its GraphQL helper
as `H=${CLAUDE_SKILL_DIR}/references/copilot_review.py`.

## Inputs

- The PR number or URL (default: the PR for the current branch).
- Whether the user wants you to merge when it is ready. The default is no.

## 1. Snapshot

`${CLAUDE_SKILL_DIR}/references/pr_state.sh` prints one `PR` line, one `CHECK`
line per check run or commit status, and one `VERDICT` line:

```sh
bash ${CLAUDE_SKILL_DIR}/references/pr_state.sh <pr> [OWNER/REPO]
```

Also read the review state:

```sh
gh pr view <pr> --json reviews,comments,reviewDecision
gh api repos/OWNER/REPO/pulls/<pr>/comments --paginate   # inline comments
```

If the PR is merged or closed, report that and stop.

## 2. Classify every failing check before acting

| Shape | Class | Action |
| --- | --- | --- |
| GitHub check run, fails in seconds, `hint=suspect-billing`; `gh run view <id> --json jobs` shows no steps and no runner | billing | none; report it. Rerunning cannot pass until billing is fixed or the repository moves to other CI |
| a commit status in `error` (where the CI that posts it uses `error` for infrastructure and `failure` for the build; which states a CI system reserves for infrastructure is in that system's docs or, if one is installed, its skill; check before classifying), or an Actions runner-provisioning, network, or registry timeout | infrastructure | one rerun for this commit (step 4) |
| compile, lint, format, or a test that fails the same way on rerun, in code the branch touches | caused by the branch | fix (step 3) |
| a test that fails on this commit and passes on rerun, or fails on `main` too | flaky or pre-existing | record it (step 4); do not edit the test to pass |
| an audit, lint or build check failing on a crate version or a line the branch did not change, though `main`'s last run of it passed | changed outside the branch: a new advisory, a newer toolchain or lint | do not fix it on this branch; report it (below) |
| no checks at all on a repository whose CI posts statuses | nothing triggered | CI that builds only when it sees a PR head move may not build a PR opened on a commit it has already seen; the next push builds it |

Read the failed job's log before choosing a class. For Actions, a failed job's
log is available before the whole run finishes:

```sh
gh api repos/OWNER/REPO/actions/jobs/<job-id>/logs
```

For a commit status, the `url` on the `CHECK` line is the CI's own page for the
build; read its log there. Check the base branch too: if the same check is red
on `main`, the failure predates the PR (`verify` step 1).

A check can be green on `main` and still fail there on its next run, because
its inputs moved since: a new RustSec advisory against a pinned dependency
(rustls-webpki, h2, quinn-proto), or a `stable` toolchain with a new lint
(clippy 1.99's `double_must_use`). Confirm it is outside the branch: the
advisory's crate and version are in `git show <remote>/main:Cargo.lock`, and
the lint's file and line are unchanged in `git diff <remote>/main...HEAD`. If
current `main` no longer has that crate version or that lint, the branch is
behind: bring it up to date (`sync`). Otherwise name the advisory IDs the job
reported as errors, or the lint, and say that `main` will fail the same way on
its next run. A green audit on another PR proves nothing unless it ran after
the advisory was published. The fix is a separate PR to `main`; merging over
the failure is the user's decision.

## 3. Fix failures the branch caused

Check the worktree is clean apart from your own changes; if it has unrelated
edits, stop and ask. Fix, run the repository's gates (`verify`),
commit, and push. A push starts a new round of checks, so return to step 1 on
the new head.

If a review comment and a CI failure both need a commit, make both changes
before pushing, so one round of checks covers both.

## 4. Reruns and flakes

- Rerun an infrastructure failure once for a given commit. On Actions:
  `gh run rerun <run-id> --failed`. A commit status has no rerun button; a
  rerun is the CI's own command, which may need its operator. Ask for it, or
  push a new commit if the user agrees. A second infrastructure failure on the
  same commit is a blocker to report.
- Do not rerun a test failure to get a pass. A pass on rerun says the test is
  intermittent, and a clean rerun proves little (`debug`
  step 1: at a 5% failure rate, a single rerun passes 95% of the time).
  Record it in the PR (test name, run links, commit), open or update an issue,
  and tell the user. Whether to merge over a known flake is their decision.
- Never rerun a check on an old commit when you are about to push a new one.

## 5. Review comments

- A comment from a person: if it asks for a change you agree with, make it
  (step 3) and reply with the commit. If it needs a written answer, a
  disagreement, or a product decision, draft the reply and show it to the
  user; post only what they approve.
- A bot's comment: triage as `${CLAUDE_SKILL_DIR}/references/copilot.md`
  step 2 does. On a PR Copilot reviews, run its rounds from that file until a
  review of the current head adds no threads.
- Resolve a thread only after replying to it.

## 6. Wait with a heartbeat and a deadline

Poll step 1 every minute or two while checks are pending. Follow
`watch`: print one line per poll (time, head, `VERDICT` line), and
stop with `watcher-timeout` after about twice the checks' usual duration. A
watcher that has printed nothing is broken until shown otherwise. For one or
more PRs, run `${CLAUDE_SKILL_DIR}/../watch/references/watch-prs.sh` in the
background with a list file: it polls `pr_state.sh`, prints a count per poll,
and on exit prints each PR's `PR` and `VERDICT` lines.

## 7. Stop

Stop and report when one of these holds:

- **ready**: `VERDICT green`, `mergeable=MERGEABLE`, no unanswered review
  comment, and `reviewDecision` not `CHANGES_REQUESTED` or `REVIEW_REQUIRED`.
  Merge only if the user asked, and only after step 8.
- **merged or closed** by someone else.
- **blocked**: billing, a repeated infrastructure failure, a flake awaiting
  the user's decision, a comment awaiting an approved reply, a merge conflict
  you were not asked to resolve, a failure from a change outside the branch,
  an approval the author cannot give, or a permission error.

The report: head commit, the final `VERDICT` line, what was fixed with
commits, what was rerun and why, flakes recorded with links, and anything
waiting on the user.

## 8. Review the head that will merge, then merge

Before merging, run `review` on the PR's current head and answer its findings;
the reviewer records the head with `--pr <pr>` when its verdict is merge
(`review` step 8). The plugin's merge gate refuses a merge that
is not pinned to a recorded head, so merge with `--match-head-commit`; GitHub
then refuses the merge if anyone pushed after the review:

```sh
gh pr view <pr> --repo <owner/repo> --json headRefOid -q .headRefOid   # must print <head-sha>
gh pr merge <pr> --repo <owner/repo> --match-head-commit <head-sha> --squash
gh pr view <pr> --repo <owner/repo> --json state,mergedAt,baseRefName
```

`<head-sha>` is the PR's head, written out in full. It must be the SHA
recorded in `review` step 8, or a later commit with the same tree, such as an
empty commit pushed to rerun CI (`git rev-parse <head-sha>^{tree}
<recorded-sha>^{tree}` prints one tree twice). The gate reads the command
before the shell expands a variable, so a substituted SHA is refused, and a SHA
read from the PR without that check pins whatever the head is now, not what
was reviewed. Use the repo's merge style in place of `--squash`.

Do not use `--auto`: it merges whatever head is current when the checks
pass, and the gate refuses it.

Then read `state` from the last command. On a repository with a merge queue,
`gh pr merge` adds the PR to the queue when its required checks have passed,
and otherwise enables auto-merge, which the gate exists to prevent. Read
`state` and `autoMergeRequest` (`gh pr view --json`) and
`gh api graphql -f query='{repository(owner:"<o>",name:"<r>"){
pullRequest(number:<n>){isInMergeQueue}}}'`; report a queued PR as queued,
not merged. `--admin` on a queue repository skips the queue.

When the merge is refused for a missing approval (`REVIEW_REQUIRED`, or a
ruleset's "At least 1 approving review is required"), the author cannot
approve their own PR, and `--admin` bypasses a ruleset only for someone on
its bypass list; `never` from this command means `--admin` will be refused:

```sh
gh api repos/<owner/repo>/rulesets/<id> -q .current_user_can_bypass
```

Classic branch protection lets a repository admin's `--admin` through unless
it enforces admins. Report it: someone else approves, or the owner changes
the rule. Use `--admin` only when the user has said so for that PR.

For a stack, merge bottom-up. After a squash merge, the next PR's branch
still carries the parent's commits. Move only its own commits onto the new
base: `git log --oneline <parent-tip>..<branch>` lists them, where
`<parent-tip>` is the parent branch's commit this branch was built on (from
`git merge-base <branch> <parent-branch>`, taken before the parent was
rebased or deleted). Cherry-pick those onto the new base. Do not take the list
from `gh pr view --json commits` after GitHub retargets the PR: it then
includes the parent's original commits. Check `git diff` against the PR's
original change, push, retarget, and review the new head before merging it.

## Never

- **Never rerun a check that failed in seconds with no steps.** It is billing.
- **Never read a commit status's `error` as a code failure** where the CI
  that posts it reserves `error` for infrastructure. Which states a CI system
  reserves for infrastructure is in that system's docs or, if one is
  installed, its skill; check before classifying.
- **Never edit a test, CI config, or dependency pin to get a failure unrelated
  to the branch to pass.**
- **Never rerun a test failure until it passes** and report the PR green
  without recording the flake.
- **Never post a reply to a person's review comment** without the user's
  approval of the text.
- **Never merge unless the user asked**, or merge a head that was not the
  one reviewed.
- **Never pass `--admin`** without the user's go-ahead for that PR.
