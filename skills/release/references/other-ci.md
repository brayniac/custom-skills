# Releasing through CI other than GitHub Actions

Some repos do not release through GitHub Actions. A tag is picked up by
another CI system (self-hosted, often), which builds in its own environment,
publishes the package (to an apt repository, say), and reports the verdict as a
commit status. Nothing in `.github/` is involved, and where Actions has been
disabled, the workflow files that remain there describe what would run, not
what does.

If a skill for that CI system is installed, follow it; this file is what holds
on that path in general.

## Is it armed? Often not answerable from the checkout

The repo's CI config can carry a release block that does nothing by itself,
because the CI's own server config must also enable releases for the repo.
When that second half is not in the repository at any commit, **no amount of
reading the checkout tells you whether releases are armed.** Say that rather
than inferring, and confirm with whoever operates the CI before promising the
user that a tag will publish.

## A tag builds from the tag's tree

A CI that fetches the tarball of the commit the tag names builds only that
tree, and `main` is never consulted.

**Fixing main does not fix a broken tag.** A release that failed cannot be
re-run into success after the fix merges; it needs a new tag. And a tag
containing *an* attempt at the fix is not a tag that works: one release failed
on a bug whose earlier, ineffective fix was already in that tree. A fresh tag
was cut rather than re-pointing the old one, which is also the rule —
re-pointing a published tag makes one version name mean two different
contents. It costs nothing when nothing was published under the old name.

## One version string means one artifact

A publisher that compares the offered package with what is already in the pool
catches a merge that changed packaged code without bumping the version, but it
fires late, after a full build. That gap produced two collisions in one repo in
a single day — two versions each published from one tree while the main branch
held a different tree under the same version — and in the second case the
published build had a feature that hangs forever. A check that fails any PR
touching packaged paths without touching the manifest would catch it earlier.

A reproducible build makes a republish of the same tag a no-op (identical
bytes). Do not rely on that unless the build declares reproducibility as a
goal; it can regress silently.

## Reading the verdict

Read the commit status for the tag's commit. A CI that separates
infrastructure from build failures reports a build that never started (its
source was never fetched, it was cancelled or it timed out) as `error`, and a
build that ran and failed as `failure`. An `error` is not a failing build.

## Verifying a publish

"The publish job succeeded" is three layers above the claim. The full check is:

1. the index entry exists;
2. the file it names actually serves (HTTP 200, expected length);
3. the package parses — control fields (name, version, arch), dependencies
   satisfiable;
4. the payload contains what it should;
5. **the index's declared checksum matches the bytes served.**

The last is its own failure mode: an index can declare a hash that does not
match its file, and apt then refuses the download. Capturing independently —
once from index metadata, once from the downloaded bytes — is what establishes
it.

One more, if the release also deploys: **a script with an installed copy has two
versions and only one of them runs.** A publish script's fix sat committed for
eight hours while the installed copy was still the old one, and the first
publish that needed the fix failed in exactly the way the fix existed to
prevent. Editing the repo copy changed nothing.
