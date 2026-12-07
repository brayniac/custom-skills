# Release discovery

Six questions, the command that answers each, and what the answer implies. Run
them all before proposing a plan; they are cheap and read-only.

## 1. Where does the version live?

```sh
grep -n '^\[package\]\|^\[workspace\]\|^\[workspace.package\]\|^version = ' Cargo.toml
# Members can nest (crates/app, cache/core), so read the list rather than globbing:
sed -n '/^members = \[/,/^\]/p' Cargo.toml
```

Then read the version out of every member the list names:

```sh
for m in $(sed -n '/^members = \[/,/^]/p' Cargo.toml | grep -oE '"[^"]+"' | tr -d '"'); do
  printf '%-28s %s\n' "$m" "$(grep -m1 '^version = ' "$m/Cargo.toml" 2>/dev/null)"
done
```

| Shape | Version source |
| --- | --- |
| `[package]` at root, no `[workspace]` | root `Cargo.toml` |
| `[workspace.package] version = ` | root `Cargo.toml`; members inherit via `version.workspace = true` |
| virtual manifest, every member on the same version | each member's manifest — they all move together, so several files change |
| virtual manifest, members on differing versions | see question 2; this is not one release |

`*/Cargo.toml` is not a substitute for the members list: members nest under
`crates/`, `cache/`, `protocol/` in these repos and a one-level glob silently
finds nothing, which reads identically to "no members".

**Cross-check the version against the latest tag before trusting it.** A root
version ahead of the newest tag is normal — it is the post-release dev bump — but
the size of the gap tells you which convention is in force. Both `0.1.18-alpha.0`
against tag `v0.1.17` and a bare `5.19.1` against tag `v5.19.0` occur here, and
they bump differently.

## 2. Shared, per-crate, or hybrid?

```sh
git tag --sort=-creatordate | head -10
```

Tag format is the first signal; agreement between member versions is the
confirming one. Use both, because the interesting case disagrees with a naive
reading of either.

| Tags | Member versions | Shape | What a release means |
| --- | --- | --- | --- |
| `v1.2.3` | one value, or inherited | **shared** | one version, all members move |
| `<crate>-v1.2.3` | all differ | **independent** | one crate per run, dependency order |
| `v1.2.3` | most agree, a few differ | **hybrid** | the agreeing set is the product and moves with the tag; the outliers are satellite crates released on their own |

The hybrid is the trap. A workspace can tag `v0.6.1` while most members sit at
`0.6.x` and a couple of utility crates sit at `0.2.0` and `0.3.8` on their own
cadence. Bumping everything to match the tag would silently version-bump crates
nobody meant to release. **Identify the product set before bumping**, and say
which members you are leaving alone and why.

For an independent workspace, release crates lowest in the dependency graph
first, so a dependent's manifest can point at a version that already exists. A
crate and the dependents whose requirement on it changes go in one release PR
where the repo does that (metriken); unrelated crates do not. Ask which crate if
it was not named.

## 3. Is `cargo-release` configured?

```sh
cat release.toml 2>/dev/null
command -v cargo-release || cargo release --version
```

Absent: bump by editing the manifest from question 1.

Present: `cargo release version <level> --execute --no-confirm` bumps, and these
keys decide what else happens. They differ between repos in this workspace, so
read them rather than recalling them:

| Key | Why it matters |
| --- | --- |
| `tag` | `false` means the workflow tags; `true` means the tool does, and a workflow that also tags will collide |
| `push` | `false` means you push the branch yourself, which is what the PR flow wants |
| `publish` | `false` means crates.io is not part of this release, whatever the workflow's name suggests |
| `pre-release-commit-message` | the commit message template — cross-check it against question 4 |
| `allow-branch` | refuses to run outside these branches; `release/*` must be listed for the PR flow |

A `release.toml` whose comments describe tagging and pushing directly, while the
repo actually releases through a PR, is drift: the file was written for an
earlier flow. Trust the keys, not the comments, and mention the discrepancy.

## 4. What triggers a release?

This is the one that silently breaks releases, and it now breaks in two ways:
by matching the wrong commit message, and by assuming the mechanism is GitHub
Actions at all.

**Establish the mechanism before reading any workflow file.** Two are in use.

```sh
gh api repos/OWNER/REPO/actions/permissions --jq '.enabled'  # is Actions on?
gh run list --limit 3                                        # has it run lately?
ls .github/workflows/                                        # Actions path
ls -a                                                        # another CI's config
```

Read every file or directory at the root that configures a CI system:
`Jenkinsfile`, `.gitlab-ci.yml`, `.circleci/`, `.buildkite/`, `.drone.yml`,
`.woodpecker.yml`, `.travis.yml`, or anything else the listing shows that a CI
system reads.

`false` from the first command, or a `gh run list` whose newest run is old and
failed in seconds, means Actions is off for this repo — which can happen after
a billing lapse. **`.github/workflows/` still contains files in that
state**, so reading them tells you what *would* run, not what does.

| Signal | Mechanism |
| --- | --- |
| Actions enabled, `tag-release.yml` present | the Actions path, below |
| a release section in another CI system's config | the other-CI path, below |
| both | read both; they are independent and can disagree |
| neither | tagging is manual — say so, and tag by hand or ask |

**Do not conclude "manual" from the absence of `tag-release.yml` alone.** That
inference is what would leave someone hand-tagging a repo that already
automates it.

### The Actions path

```sh
grep -n 'if:\|uses:\|branches' .github/workflows/tag-release.yml
```

**A caller of the shared workflow** (`uses:
brayniac/rust-workflows/.github/workflows/tag-release.yml@v1`) has no condition
to read: the gate is a step in the shared workflow. It accepts
`release: v<version>` and `release: prepare v<version>`, and the merge-commit
form naming `release/v<version>`, and fails the run when the version named is
not the manifest's. The caller's `with:` block holds what differs:
`version-manifest`, `tag-prefix`, `only-repository`, `dev-bump` (`pr`,
`direct`, `none`, and an expression choosing between them by branch),
`dev-bump-package`, `dev-bump-style` (`alpha`, `minor-alpha`, `patch`) and
`dev-bump-automerge`. Read those, and the
branches under `on.push`.

**A workflow of its own** carries the condition in a job-level `if:`. The
condition is the specification for your commit message. Derive, do not
assume — all three of these are in use across these repos:

| Condition | Commit message must be |
| --- | --- |
| `startsWith(..., 'release: prepare v')` | `release: prepare v1.2.3` |
| `startsWith(..., 'release: v')` | `release: v1.2.3` |
| `startsWith(..., 'release: ')` | `release: v1.2.3` (any suffix, but stay consistent with tag history) |

Two further clauses to read out loud before relying on a workflow of its own:

- `github.repository == '<org>/<repo>'` — the workflow is inert on a fork. If the
  release is being cut from a fork, tagging will not happen and nothing will say
  so.
- `contains(..., 'release/v')` — some workflows also match the merge-commit form,
  which makes them tolerant of a non-squash merge. Most do not.

**Maintenance branches.** Some repos cut patch releases for an older line from
a branch: `X.Y.x` (cachecannon), `release/X.Y.x` (ringline), `release/5.x`
(rezolus). There the release PR targets that branch and the new version stays
on the line. Whether a merge there tags, and whether it bumps, differs: check
`on.push.branches` in `tag-release.yml` and the caller's `dev-bump`. Where the
workflow does not run on the branch (ringline), the merge commit is tagged by
hand, as the repo's `CLAUDE.md` says. The repo's `CLAUDE.md` also says how the
release is recorded on `main`.

**Do not tag by hand where a workflow tags.** A tag pushed before the workflow
runs makes it find the tag already present and skip, so the repo is left on
the release version with no development bump.

**Prereleases may be a separate path.** In rezolus, a `-alpha.N` / `-rc.N`
version is released by pushing an annotated `v<version>` tag of the version
already on `main`, with no release PR; `release.yml` marks a tag containing
`-` as a GitHub pre-release and skips the package registries and Homebrew. The
tag-release commit path is for stable versions only. Read what `release.yml`
does with a `-` tag before cutting one in another repo.

### The other-CI path

A tag is built by another CI system, the package is published by it, and the
verdict arrives as a commit status. There is no workflow file and nothing in
`.github/`.

**Whether it is armed may not be determinable from the checkout.** When the
trigger needs a release section in the repo's CI config *and* an entry in the
CI server's own config, the second half is not in the repo at any commit, so a
repo carrying the section alone looks armed and is not. Say that out loud
rather than inferring either way, and ask whoever operates the CI to confirm
before promising the user a tag will publish.

`other-ci.md` (beside this file) has the status reading and what verifying a
publish actually requires; a skill for that CI system, if installed, has its
chain.

## 5. What happens after the tag?

```sh
sed -n '1,80p' .github/workflows/tag-release.yml
ls .github/workflows/
```

Read the steps and report only what is there. Across these repos the tail of a
release variously: creates the tag and stops; triggers a `release.yml` that
builds artifacts and cuts a GitHub release; publishes to crates.io; and commits
a bump to the next `-alpha.N` dev version. Do not describe a step you did not
read, and do not promise crates.io when `publish = false`.

List the secrets the steps reference and confirm each exists
(`gh secret list`): `RELEASE_TOKEN` for the tag and bump PR, and
`CARGO_REGISTRY_TOKEN` for a crates.io publish in `release.yml`. A missing
secret fails after the tag exists, which is the hardest point to recover from.

## 6. What are this repo's checks?

```sh
grep -n 'cargo ' .github/workflows/*.yml 2>/dev/null
grep -n -i 'clippy\|cargo test\|cargo fmt\|cargo doc' CLAUDE.md 2>/dev/null
```

A repo moved to other CI has usually had its Actions workflows deleted, so
that CI's config file and its scripts are the only CI definition; read them
too (the CI config files step 4's `ls -a` found). Reading only
`.github/workflows` finds nothing and reads as "no checks". Where `CLAUDE.md`
and CI list different commands, run the union and say which list each came from.
Use what CI uses. The variations seen here — `--all-features`, `--workspace`,
`--lib`, `--all-targets`, with and without a `cargo fmt --all -- --check` rung —
are deliberate per repo, and a check you invented can fail for reasons the repo
does not care about, or pass over the ones it does.

## Reporting discovery

State every answer, including the ones you could not determine. The plan the
user approves should let them catch a wrong reading before it becomes a merged
PR — which means naming the evidence, not just the conclusion:

> Version: `5.19.0` in root `Cargo.toml` (`[workspace.package]`), matching tag `v5.19.0`.
> Shared versioning; tags are `vX.Y.Z`.
> `release.toml` present: `tag = false`, `push = false`, `publish = false`.
> `tag-release.yml` calls the shared workflow, gated to `iopsystems/rezolus`;
> `pre-release-commit-message` gives `release: prepare v5.20.0`, which it
> accepts. After merge: tag `v5.20.0`, the next `-alpha.0` pushed to `main`,
> then `release.yml` builds packages and a GitHub release. No crates.io publish.
> Checks: `cargo clippy --all-targets -- -D warnings`, `cargo test`.
