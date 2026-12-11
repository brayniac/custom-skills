---
name: release
description: Cut a release for a Rust repo — discover the repo's own release mechanism, then bump, changelog, and open the release PR, from main or a maintenance branch; tag a prerelease; release one crate of a per-crate workspace; stop before any manual crates.io publish. Also brings a repo's release automation onto the shared tag workflow, or reports how far off it is. Use when asked to release, cut a version, tag a version or prerelease, ship a new version, or release a patch on an older line; when a release did not tag or publish and you need to find out why; when asked to unify, standardise or migrate release workflows, when a repo's release behaves differently from a sibling's, or when setting up releases in a new repo; and before relying on a repo's tag automation you have not checked.
---

# Release

Every repo here releases the same way in outline and differently in detail.
Most of the detail is recorded in the repo — in `release.toml`, in the tag
workflow, in the tag history, in the Releases section of `CLAUDE.md`. **Read
it. Do not carry a procedure in from another repo**, and do not carry one in
from a previous session.

The exception matters: a repo releasing through CI other than Actions can be
armed by config on the CI's server that is in no commit, so the checkout cannot
tell you whether a tag will publish. Knowing which questions the repo *cannot*
answer is part of discovery.

The failure this exists to prevent: a release PR that merges cleanly, reports
success, and never tags, because the commit message did not match what the
workflow was watching for. Across these repos the trigger prefix is variously
`release: prepare v`, `release: v`, and `release: ` — a one-word difference that
nothing checks and no test covers.

To bring a repo's release automation onto the shared standard, or report how
far off it is, follow `${CLAUDE_SKILL_DIR}/references/conform.md` instead of
the steps below; the standard itself is
`${CLAUDE_SKILL_DIR}/references/standard.md`.

## Step 1 — Discover, before touching anything

Answer all six. `${CLAUDE_SKILL_DIR}/references/discovery.md` has the exact
commands and what each answer implies. Read the Releases section of the repo's
`CLAUDE.md` first: what it states answers these questions where the files
cannot.

1. **Where does the version live?** Root `[package]`, `[workspace.package]`, or a
   member manifest. Some repos version a subdirectory crate, not the root.
2. **Shared, per-crate, or hybrid versioning?** Tags reading `<crate>-v<version>`
   mean independent crates released in dependency order — a different
   workflow, not a variation. Harder: a workspace can tag `vX.Y.Z`
   while most members share that version and a couple of satellite crates sit on
   their own cadence. Compare every member's version before deciding what moves.
3. **Is there a `release.toml`?** If so it configures `cargo-release`, and its
   `tag`, `push`, `publish`, and `pre-release-commit-message` keys are the
   authority on what the tool will do. These differ between repos: some set
   `tag = false, push = false` and leave both to the workflow, others set both
   true and expect the tool to do it.
4. **What triggers a release here — and is it GitHub Actions at all?** Establish
   the mechanism first. Actions can be disabled on a repo (after a billing
   lapse, for example), and **`.github/workflows/` still holds files in that
   state**,
   so reading them tells you what would run rather than what does.
   Some repos release through another CI system instead, with the verdict
   posted as a commit status; `${CLAUDE_SKILL_DIR}/references/other-ci.md`
   covers that path, and a skill for that CI system, if installed, has the
   detail. On the Actions path, a `tag-release.yml` of the repo's own carries
   an `if:` condition: derive the commit message from it — the condition is the
   specification, the skill is not. A caller of `brayniac/rust-workflows`
   accepts `release: v<version>` and `release: prepare v<version>`: use
   `release.toml`'s `pre-release-commit-message` if there is one, else the form
   in the tag history (`git log --format=%s --grep '^release: ' -3`). Where
   nothing tags, the message is the one `CLAUDE.md` gives. **The absence of
   `tag-release.yml` does not mean tagging is manual.**
5. **What does the automation do after tagging?** Publish to crates.io, build a
   GitHub release, bump to a dev version, or nothing. Read the steps — do not
   promise the user an outcome you have not seen in the workflow file.
6. **What are this repo's checks?** From its CI config (workflows, or another CI
   system's file), or `CLAUDE.md`, not from habit. `--all-features`,
   `--workspace`, `--lib`, and a `cargo fmt --check` rung all appear in
   different repos here.

## Step 2 — State the plan, then stop

Report what you found and what you are about to do: version source and current
version, new version, the exact commit message and the condition it satisfies,
the checks you will run, and what happens after merge. Name anything you could
not determine.

**If discovery was ambiguous, stop and ask.** A wrong guess here produces a
release that looks successful. Specifically stop when: no tag workflow, no
`release.toml` and no Releases section in `CLAUDE.md`, so the mechanism is
unknown; a `release.toml` that disagrees with
the workflow about who tags; or a workspace where you cannot tell whether
versions move together.

**On a path through other CI, whether releases are armed may not be in the
repository.** Where it needs a release block in the repo's CI config *and* an
entry in the CI server's own config, the second half is not at any commit — so
a repo carrying the block alone looks armed and is not. Report that as unknown
rather than inferring it either way.

## Step 3 — Execute

1. **Prerequisites.** On the base branch, clean tree, up to date with the
   remote's copy of it. The base is `main`, or the maintenance branch for a
   patch on an older line (maintenance branches, under question 4 of
   `${CLAUDE_SKILL_DIR}/references/discovery.md`). Stop on any of the three
   rather than fixing it.
2. **Run the repo's checks** with `verify`: every gate, to a file, exit
   code first. If any fails, stop and report — do not release past a red check.
3. **Compute the new version** from the level argument (`patch`/`minor`/`major`)
   or take the explicit version given. Dev suffixes like `-alpha.N` are dropped
   by the bump, not carried. First read `Unreleased` for breaks to library
   callers (`changelog` step 2.9): one in a `0.x` patch release may call for
   a minor bump, so ask.
4. **Branch** `release/v<version>`, unless the repo's `CLAUDE.md` names
   another (ringline: `prep/vX.Y.Z` for every release PR, since its ruleset
   blocks deleting `release/**`). A per-crate release names the crate in the
   branch.
5. **Bump.** With `cargo release version <level> --execute --no-confirm` when
   `release.toml` exists, by editing the manifest found in step 1 otherwise,
   and refresh `Cargo.lock` (`cargo update -p <crate> --precise <version>`).
6. **Changelog.** Move `Unreleased` into a new `<version>` section with today's
   date, open a fresh empty `Unreleased`. In a per-crate workspace, do what the
   crate's last release did (`git show <crate>-v<last> --stat`, then its
   changelog diff): some keep the root file's blocks under `Unreleased` and
   rename the crate's own `CHANGELOG.md` section instead. Then audit the
   section with `changelog` step 3: every entry re-checked against the
   present, traced to its PR, and filled from `git log "$LAST"..HEAD`
   (`changelog` step 3.1) where `Unreleased` is thin. If the audit finds a
   break for library callers that step 3 did not see, ask about the release
   level before committing. If the level changes, rename the branch to step
   4's name for the new version (`git branch -m <new name>`), redo step 5
   with the explicit new version, and retitle the section; in a per-crate
   workspace, recheck which dependents' requirements now change and tell
   the user which crates the release now covers (Never: unrelated crates).
   **Show the user the section and the list of entries you changed, and ask
   before continuing** — this is the one part of the release that carries
   prose a reader will rely on.
7. **Commit** with the message derived in step 1, question 4. Nothing before the
   prefix. On a squash merge the PR's single commit message becomes the merge
   commit message, which is what the workflow matches against. Then run
   `review` on the release commit, naming in its brief every entry step 6
   rewrote, and answer its findings (`review` step 7). Amend each fix into
   the release commit: stage the fixed files by name and run `git commit
   --amend --no-edit` (nothing is pushed yet), so the PR stays one commit
   with the step 1, question 4 message. Before amending a changed entry,
   show the user the entry and ask. Send each amended commit back to the same
   reviewer (`review` step 7), which records it when it accepts the fixes;
   a changed entry is never a mechanical fix. Go to step 8 when the reviewer
   has recorded the commit you will push.
8. **Push and open the PR** with `gh pr create --base <base>`, titled the same
   as the commit. The body states the version, the changelog section, and what
   merging will trigger, with no attribution line or session link. Confirm
   the reviewer's record covers the head you push (`review` step 8).
9. **Report the PR URL.**

### Prereleases

A prerelease (`-alpha.N`, `-rc.N`) is, where the repo has one, a tag of the
version already on the base branch, with no release PR. Instead of steps 3 to
9: run step 2's checks, read what the release workflow does with a `-` tag,
then: on the remote base's head, with a clean
tree and a manifest version containing `-`, check `git ls-remote --tags
<remote> <tag>` returns nothing, and show the user the tag and what it will
start. Push it (`git tag -a <tag> -m "Prerelease <tag>"`, `git push <remote>
<tag>`) once they agree. Never tag a stable version by hand where a workflow
tags it.

## Step 4 — Verify after merge

A release is not done because the PR merged. Once it is on the base branch:

```
git fetch --tags origin && git tag --sort=-creatordate | head -3
gh run list --workflow tag-release.yml --limit 3
```

Where nothing tags (a per-crate workspace, a maintenance branch absent from
the workflow's `on.push.branches`), there is no run, or a green one logging
"not a release commit": tag the merge commit as
the repo's `CLAUDE.md` says and push the tag. Where nothing publishes, stop
before `cargo publish -p <crate>`: report the tag and ask. A publish cannot be
undone, only yanked.

Otherwise the tag must exist and the workflow must have *run*. Read the run's
log, not only its colour. A workflow of the repo's own whose `if:` did not
match shows a skipped job. A caller of the shared workflow always runs on the
branches it lists: a green run logging "Head commit is not a release commit"
means the squash title did not match, and a red "Verify the commit names this
version" means the title and the manifest disagree. Report either plainly
rather than reporting the release as complete.

Where the workflow opens a bump PR, merge it once its checks pass. After a
maintenance-branch release, record it on `main` as the repo's `CLAUDE.md` says.

On a path through other CI there is no workflow run to check. The verdict is
the release's commit status, and an `error` from CI that separates the two can
mean the build never started — which is not the same as a failing build. **A
tag builds from the tag's tree, so fixing `main` does not fix a broken tag**;
it needs a new tag, and re-pointing a published one is never the answer.
`${CLAUDE_SKILL_DIR}/references/other-ci.md` has the status reading and what
verifying a publish actually requires.

## Never

- **Never invent the commit prefix.** It comes from the workflow condition,
  `release.toml`, the tag history or `CLAUDE.md` (Step 1, question 4), or it is
  a question for the user.
- **Never release from a dirty tree or a red check**, including "just formatting".
- **Never release unrelated crates in one run** in a per-crate workspace. A
  release covers one crate, or a crate and the dependents whose requirement on
  it changes, in dependency order, lowest first.
- **Never run `cargo publish`** without the user's go-ahead for that crate and
  version in this session.
- **Never tell the user a release published to crates.io** unless you read a
  publish step in the workflow. Several of these repos set `publish = false`.
- **Never conclude that tagging is manual from a missing `tag-release.yml`.**
  Check whether Actions is enabled and whether the repo releases through other
  CI.
- **Never report a publish as verified because the publish job went green.**
  That is three layers above the claim;
  `${CLAUDE_SKILL_DIR}/references/other-ci.md` has the five.
