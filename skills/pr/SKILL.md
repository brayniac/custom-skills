---
name: pr
description: Open a pull request from local work in any of these repositories — find the upstream and fork remotes, branch if on main, sweep the comments the change touches (where each fact lives, every claim of absence or equivalence checked by a grep), run the repo's gates, stage files by name, follow its commit convention and per-repo PR steps, run a `review` of the commits and answer it, push, and write a short body for the maintainer (what changed and why, the evidence, and only what they must decide or do). Use when asked to open, create, submit, or send a PR; when uncommitted changes or unpushed commits need to become a PR; and when asked to write or update a PR description, or to add, document, sweep, clean up or check the comments in a change, in any language.
---

# Open a PR

The mechanics are the same in every repository here; what differs is the
commit convention, a few per-repo steps, and which repository is upstream. Take
all three from the repository, never from another repo's habits. Ten repos
carried their own copy of this procedure, and one of them opened PRs against a
different project than its own.

## 1. Find the remotes and the target

```sh
git remote -v
git branch --show-current
git status --short
```

- **Fork layout** (`origin` = your fork, `upstream` = the project): the PR goes
  to `upstream` with `--head <fork-owner>:<branch>`.
- **Single remote** (`origin` is the project): the PR goes to `origin` with
  `--head <branch>`.
- Derive owners from the URLs; accept both `git@github.com:owner/repo(.git)`
  and `https://github.com/owner/repo(.git)`.

If `CLAUDE.md` names a target repository, check it against these remotes. If
they disagree, stop and ask.

Before writing anything that will be published, read the destination's
visibility (`gh repo view <repo> --json visibility`) and apply
`publish`. A branch name, commit message, or PR body pushed to a
public repository cannot be taken back.

## 2. Branch

If on `main`, create a branch named for the change in kebab-case. If already on
a feature branch with unrelated unpushed commits, stop and ask rather than
mixing two changes into one PR.

## 3. Read the repo's conventions

```sh
git log --format='%s' -15 upstream/main 2>/dev/null || git log --format='%s' -15
```

and the "Commits" / "Pull requests" section of `CLAUDE.md` if there is one.

- **Subject style differs by repo**: some use conventional commits
  (`fix(scope): …`), others sentence-case statements of what changed. Match
  the recent history.
- **Per-repo PR steps live in that repo's `CLAUDE.md`**, for example a docs
  version sync script, per-crate CHANGELOG subsections, or opening as a draft.
  Do each one listed.
- **The `-alpha.N` bump.** When the version on the remote development branch
  (`main`) carries `-alpha.N`, every PR into it other than a release PR bumps
  `N` by one from that value, docs-only and dependency-only PRs included. A PR
  into a maintenance branch does not. Read it with `git show
  <remote>/<base>:<manifest> | grep '^version'`, from the manifest `release`
  discovery names (a member's in some workspaces). The bump covers every
  manifest sharing that version, workspace requirements on it, and
  `Cargo.lock`; `cargo release version <new> --execute --no-confirm`, with
  `-p <crate>` where only one crate carries it, edits all three. A repo whose
  version has no `-alpha.N` takes no bump.
- **CHANGELOG.** If the repository keeps one and the change is visible to a
  user (behaviour, config, CLI, public API, a security advisory), add the
  entry under `Unreleased` by `changelog` step 2, in the same commit as the
  change.
- **Attribution**: use the commit trailer the harness specifies for this
  session. Do not copy a model name from an old commit or from a repo skill;
  several hard-code one that is out of date. The PR body takes none
  (`${CLAUDE_SKILL_DIR}/references/pr-body.md` section 3).

## 4. Sweep the comments, then verify

Sweep every comment and doc comment the change touches with
`${CLAUDE_SKILL_DIR}/references/sweep-comments.md`: where each fact lives,
what a reader derives from the code and so is deleted, every surviving claim
of absence, equivalence or who-does-what checked with a grep, and text written
from the session's vantage removed. It reports one line per comment touched.
Run it alone (mode `audit`) when asked to check a change's comments.

Then run the repository's declared gates with `verify`. If a gate fails,
fix it or stop and report; do not open a PR on a red gate without saying so in
the body.

## 5. Stage and commit

- Stage files **by name**. Never `git add -A` or `git add .`; they pick up
  scratch files, logs, and secrets.
- Review `git diff --staged` before committing.
- Write the message with a heredoc so it is not mangled by the shell.
- Do not amend or force-push commits that are already on the remote.

## 6. Review the commits

Run `review` on the commits (a fresh agent; its mandates for what breaks, and
for API and docs when they changed). Answer every finding before pushing:
fix, dispute with evidence, or defer with the user. Fix commits are part of
what goes up; send them back to the reviewer (`review` step 7), which records
the head it accepts. The PR does not exist yet, so the record has no `--pr`.
Skip only when the user says to, and say so in the step 8 report.

## 7. Push and create the PR

```sh
git push -u origin <branch>
gh pr create --repo <owner/repo> --head <head> --base main \
  --title "<subject>" --body-file <file>
```

Write the body with `${CLAUDE_SKILL_DIR}/references/pr-body.md`: what changed
and why, the evidence, and only what the maintainer must decide or do. Use the
same file to update a body after new commits, or when asked to write a PR
description. For an API change, state what a caller can no longer do, not only
what was added. Review history stays out of the body; step 8 reports it. Keep
engagement or client detail out of public repositories (`publish`; a hook
enforces the literal terms).

If a PR already exists for the branch, report its URL instead of creating
another.

## 8. Confirm the recorded head and report

```sh
git rev-parse HEAD origin/<branch>     # must match
gh pr view --json url,state,isDraft,headRefOid
```

The head must be the SHA the reviewer recorded in step 6, or have its tree
(`review` step 8); the merge gate refuses anything else. If the head differs,
send it to the reviewer; do not record it yourself. Report the URL to the user,
with the recorded SHA, what the review found, how each finding was answered,
whether each fix was re-reviewed or only reported (never "re-review pending"
when none is scheduled), and the per-gate lines from `verify`, with any skipped
check and why. If CI has started, give its state, from commit statuses as well
as check runs (`merge` step 1). When a reviewer answers, reply with `review`
step 7.

## Never

- **Never `git add -A`.**
- **Never open a PR against a repository you have not matched to a remote.**
- **Never force-push** without the user asking, and then only with
  `--force-with-lease=<branch>:<observed-sha>`.
- **Never hard-code a co-author trailer**; use the harness's.
