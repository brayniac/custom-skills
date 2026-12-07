# Job recipes

Each block here has run to success in a SystemsLab job (2026-09-09). Copy, do
not re-derive.

## Test uncommitted work without pushing a branch

Locally, from the checkout. The job clones the remote, so the
diff must be taken against a commit the remote has: the merge-base with the
pushed branch, not HEAD, whenever there are unpushed commits. `git diff`
alone also drops new files and staged hunks, so untracked files get their own
new-file diffs:

```sh
base=$(git merge-base HEAD origin/main)     # the sha the job will check out
{
  git diff "$base"
  git ls-files --others --exclude-standard | while read -r f; do
    git diff --no-index /dev/null "$f" || true
  done
} > /tmp/x.patch
base64 -i /tmp/x.patch | tr -d '\n' > /tmp/x.b64      # one line, no braces
```

In the job's script (base64 sidesteps both TOML escaping and `{VAR}`
templating):

```sh
git clone -q https://github.com/ORG/REPO /tmp/job/src && cd /tmp/job/src \
  || { echo "CLONE FAILED"; exit 1; }
git checkout -q <the $base sha> || { echo "CHECKOUT FAILED"; exit 1; }
echo "<paste of /tmp/x.b64>" | base64 -d > /tmp/job/x.patch \
  || { echo "PATCH DID NOT DECODE"; exit 1; }
git apply --stat /tmp/job/x.patch
git apply /tmp/job/x.patch || { echo "PATCH DID NOT APPLY"; exit 1; }
```

In a step that records its status to a file and ends `exit 0` (`specs.md`,
"A failed step skips the uploads after it", beside this file), run this
inside a `{ ...; } 2>&1 | tee work.log` group. Put `set +e` before the group,
not inside it: with `pipefail` on, `set +e` inside the group lets the
group's `exit 1` fail the pipeline and kill the step. Each `exit 1` then ends
the group with `status` still at 1, and the step still reaches its `exit 0`
and the uploads after it. With `set +e`, a command that fails without its own
`|| { ...; exit 1; }` goes unnoticed, which is why every command a later one
depends on carries one. Without the `exit 1`, the tests run on the unpatched
base and can report green for code that was never applied.

Generate the spec with a small script rather than pasting 30 KB by hand; keep
the spec file outside the checkout or it becomes part of the next patch.

## Install a package: attempt, do not probe

Do not gate an install behind a probe. Measured on a Debian image, same
moment, same package: `apt-cache policy <pkg> 2>&1` printed a
candidate version, the identical command with stderr discarded matched
nothing, and `apt-get install -y <pkg>` then succeeded. A probe written as
`apt-cache policy X 2>/dev/null | grep -q` had therefore been answering "no"
on every run since it was written, and the failure surfaced 300 lines later as
`command not found`.

```sh
sudo apt-get install -y <pkg> || { echo "<pkg> unavailable"; exit 1; }
```

An action that fails reports itself. A probe that quietly answers no is
indistinguishable from a box that legitimately lacks the package.

## Read results

```sh
systemslab experiment show <id>                       # state per job
systemslab logs --experiment <id>                     # all the job printed
systemslab api /api/v1/experiment/<id> | jq '.artifacts[] | {id,name,size}'
systemslab api /api/v1/artifact/<artifact-id> > run.log
```

MCP: `wait_for_experiment`, `get_logs` (`grep`, `tail`, `offset`/`limit`),
`download_artifact(artifactId, outputPath)`.

`artifact list --experiment` and `download-all` scope correctly. Verified
against CLI 160.0.0: two sibling experiments carrying identical artifact
names returned 11 artifacts each with zero id overlap, the CLI's id set was
byte-identical to `api /api/v1/artifact?experiment=<id>`, and `download-all`
rejects `--experiment` outright rather than widening. An earlier "do not use"
here was wrong.

**Experiment-scoped queries exclude context-attached artifacts by design.** A
file pre-staged on a context is absent from `list --experiment`: correct, and
indistinguishable from the tool lying. `artifact list` has no `--context` flag
at all, so such a file is unreachable through that command by every route it
offers; the raw API (`api "/api/v1/artifact?context=<ctx>"`) is the only way to
see it. Still untested: a re-run with `run_id > 0`.

## Make a syscall fail without changing the host

To exercise an EPERM/seccomp path, do it per-process rather than by sysctl:

```sh
systemd-run --user --pipe --wait -p SystemCallFilter=~io_uring_setup \
  -p SystemCallErrorNumber=EPERM ./path/to/binary
```
