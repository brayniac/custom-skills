#!/usr/bin/env python3
"""Tests for review_gate.py and record-review.sh. Offline: the gate reads the
command, the record directory, which CS_REVIEW_DIR points at a temporary
directory, and commit trees from a temporary git repository whose remotes are
owner/repo and other/x. A stub `gh` stands first on PATH, so record-review.sh
cannot reach GitHub: `gh pr view` prints $FAKE_PR_HEAD (failing when it is
unset) and every other call fails.

    python3 hooks/test_review_gate.py
"""
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
GATE = HERE / "review_gate.py"
RECORD = HERE.parent / "skills" / "review" / "references" / "record-review.sh"
FIXTURE = tempfile.TemporaryDirectory()
WORK = pathlib.Path(FIXTURE.name) / "work"
FAKE_BIN = pathlib.Path(FIXTURE.name) / "bin"


def git(*args):
    return subprocess.run(["git", "-C", str(WORK), *args], check=True, capture_output=True,
                          text=True, env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                                              GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
                                              GIT_CONFIG_GLOBAL=os.devnull)).stdout.strip()


def make_fixture():
    """A, B: commits with different trees. RERUN: an empty commit on B (B's
    tree). NOT_HERE: a SHA no repository has."""
    WORK.mkdir()
    git("init", "-q")
    git("remote", "add", "origin", "git@github.com:Owner/Repo.git")
    git("remote", "add", "other", "https://github.com/other/x")
    (WORK / "f").write_text("one\n")
    git("add", "f")
    git("commit", "-q", "-m", "one")
    a = git("rev-parse", "HEAD")
    (WORK / "f").write_text("two\n")
    git("commit", "-q", "-am", "two")
    b = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "rerun CI")
    rerun = git("rev-parse", "HEAD")
    FAKE_BIN.mkdir()
    (FAKE_BIN / "gh").write_text('#!/bin/sh\n[ "$1 $2" = "pr view" ] && [ -n "$FAKE_PR_HEAD" ] '
                                 '&& echo "$FAKE_PR_HEAD" && exit 0\nexit 1\n')
    (FAKE_BIN / "gh").chmod(0o755)
    return a, b, rerun


A, B, RERUN = make_fixture()
NOT_HERE = "a" * 40
PINNED = f"gh pr merge 7 --repo owner/repo --match-head-commit {A} --squash"


def nested(levels):
    """`gh pr merge` inside `levels` nested `bash -c`, quoted as the shell needs."""
    cmd = "gh pr merge 7 --repo owner/repo"
    for _ in range(levels):
        cmd = "bash -c " + shlex.quote(cmd)
    return cmd


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, CS_REVIEW_DIR=str(pathlib.Path(self.tmp.name) / "reviews"),
                        PATH=f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, command, tool="Bash"):
        data = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(WORK)}
        p = subprocess.run([sys.executable, str(GATE)], input=json.dumps(data),
                           capture_output=True, text=True, env=self.env)
        return p.returncode, p.stderr

    def blocked(self, command):
        return self.gate(command)[0] == 2

    def record(self, *args):
        return subprocess.run(["bash", str(RECORD), *args], capture_output=True,
                              text=True, env=self.env, cwd=WORK)

    def test_commands_that_do_not_merge_pass(self):
        for c in ["ls -la", 'echo "run gh pr merge later"', 'git log --grep "gh pr merge"',
                  "gh pr view 7", "gh pr merge --help", "gh pr merge 7 --disable-auto",
                  "git commit -F - <<'EOF'\nrefuse `gh pr merge` of a head; the review's record\nEOF",
                  "gh pr create --body-file - <<EOF\nthen gh pr merge 3 once green\nEOF"]:
            self.assertFalse(self.blocked(c), c)
        self.assertEqual(self.gate("gh pr merge 7", tool="Read")[0], 0)

    def test_an_unpinned_merge_is_refused_with_the_form_to_use(self):
        rc, err = self.gate("gh pr merge 7 --repo owner/repo --squash")
        self.assertEqual(rc, 2)
        self.assertIn("--match-head-commit", err)
        self.assertTrue(self.blocked(f"gh pr merge --match-head-commit {A} --squash"))
        self.assertTrue(self.blocked(f"gh pr merge 7 --repo owner/repo --match-head-commit abc123"))

    def test_a_pinned_merge_needs_a_record_of_that_sha(self):
        rc, err = self.gate(PINNED)
        self.assertEqual(rc, 2)
        self.assertIn(f"owner/repo {A[:12]} has no recorded review", err)
        self.assertIn(str(RECORD), err)
        self.assertEqual(self.record("owner/repo", B, "merge", "ok").returncode, 0)
        self.assertTrue(self.blocked(PINNED))
        self.assertEqual(self.record("Owner/Repo", A, "merge", "no blocking findings").returncode, 0)
        self.assertFalse(self.blocked(PINNED))
        self.assertFalse(self.blocked(f"gh pr merge https://github.com/owner/repo/pull/7 "
                                      f"--match-head-commit {A}"))

    def test_every_way_of_writing_the_merge_is_seen(self):
        for c in ["gh -R owner/repo pr merge 7", "gh --repo owner/repo pr merge 7",
                  "gh pr -R owner/repo merge 7", 'gh pr "merge" 7 --repo owner/repo',
                  "gh pr m\\erge 7 --repo owner/repo", "echo `gh pr merge 7 --repo owner/repo`",
                  "x=$(gh pr merge 7 --repo owner/repo)", 'bash -lc "gh pr merge 7 --repo owner/repo"',
                  'sh -ec "gh pr merge 7 --repo owner/repo"', 'eval "gh pr merge 7 --repo owner/repo"',
                  "/usr/local/bin/gh pr merge 7 --repo owner/repo",
                  "cd ../other && gh pr merge 7 --squash",
                  f"{PINNED} && gh pr merge 8 --repo owner/repo"]:
            self.assertTrue(self.blocked(c), c)

    def test_api_merges_and_auto_are_refused(self):
        self.record("owner/repo", A, "merge", "ok")
        for c in ["gh api -X PUT repos/owner/repo/pulls/7/merge",
                  "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
                  f"{PINNED} --auto"]:
            self.assertTrue(self.blocked(c), c)

    def test_quoted_separators_do_not_split_a_merge(self):
        self.record("owner/repo", A, "merge", "ok")
        self.assertFalse(self.blocked(f'cd x && {PINNED} --subject "a; b" --body "x | y"'))

    def test_a_merge_that_does_not_tokenise_is_refused(self):
        self.assertTrue(self.blocked(f'{PINNED} --subject "unterminated'))

    def test_record_review_takes_a_sha_and_a_verdict_of_merge_or_waive(self):
        self.assertNotEqual(self.record("owner/repo", "12", "merge", "ok").returncode, 0)
        self.assertNotEqual(self.record("owner/repo", NOT_HERE, "merge", "ok").returncode, 0)
        self.assertNotEqual(self.record("owner/repo", A, "fix-first", "x").returncode, 0)
        self.assertNotEqual(self.record("owner/repo", A, "--waive").returncode, 0)
        self.assertEqual(self.record("owner/repo", A, "--waive", "version bump").returncode, 0)
        self.assertFalse(self.blocked(PINNED))

    def test_newlines_and_comments_separate_commands(self):
        self.record("owner/repo", A, "merge", "ok")
        for c in ["gh pr view 7 --repo o/r\ngit merge --ff-only origin/main",
                  "gh pr checks 7\n# then merge it", "git log -5  # gh pr merge is gated",
                  "gh pr create --title fix --label merge", "echo gh pr merge 7"]:
            self.assertFalse(self.blocked(c), c)
        for c in [f"gh pr merge 7 --repo owner/repo --squash # --match-head-commit {A}",
                  f"gh pr merge 8 --repo owner/repo --squash\ngh pr view 8 --match-head-commit {A}",
                  "gh pr merge 9 --repo owner/repo --squash\ngh pr merge --help",
                  "true a#b; gh pr merge 7 --squash"]:
            self.assertTrue(self.blocked(c), c)

    def test_a_shell_reading_a_heredoc_or_a_pipe_is_checked(self):
        for c in ["bash <<'EOF'\ngh pr merge 7 --repo owner/repo --squash\nEOF",
                  "ssh host bash -s <<EOF\ngh pr merge 7 --repo owner/repo\nEOF",
                  'echo "gh pr merge 7 --squash" | bash',
                  "bash -x -c 'gh pr merge 7 --repo owner/repo'",
                  "bash -o pipefail -c 'gh pr merge 7 --repo owner/repo'",
                  "bash --norc -c 'gh pr merge 7 --repo owner/repo'"]:
            self.assertTrue(self.blocked(c), c)

    def test_gh_not_written_literally_and_more_api_forms(self):
        for c in ["$(command -v gh) pr merge 7 --repo owner/repo",
                  '"$(which gh)" pr merge 7 --repo owner/repo',
                  "GH=gh; $GH pr merge 7 --repo owner/repo",
                  'gh api -X PUT "repos/o/r/pulls/$N/merge"',
                  "gh api -X POST repos/o/r/merges -f base=main -f head=feature",
                  "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { x } }'",
                  "gh api graphql -f query='mutation { enqueuePullRequest(input: {}) { x } }'"]:
            self.assertTrue(self.blocked(c), c)

    def test_repository_forms(self):
        self.record("owner/repo", A, "merge", "ok")
        for c in [f"gh pr merge 7 -Rowner/repo --match-head-commit {A}",
                  f"gh pr merge 7 -dR owner/repo --match-head-commit {A}",
                  f"gh pr merge 7 --repo github.com/owner/repo --match-head-commit {A}",
                  f"GH_REPO=owner/repo gh pr merge 7 --match-head-commit {A}",
                  f"gh pr merge feature-branch --repo owner/repo --match-head-commit {A} --admin -d"]:
            self.assertFalse(self.blocked(c), c)
        self.assertTrue(self.blocked(f"gh pr merge https://github.com/other/thing/pull/5 "
                                     f"--repo owner/repo --match-head-commit {A}"))
        self.assertTrue(self.blocked('sha=x; gh pr merge 7 --repo owner/repo --match-head-commit "$sha"'))

    def test_record_review_refuses_a_path_out_of_the_record_directory(self):
        self.assertNotEqual(self.record("../..", A, "merge", "x").returncode, 0)

    def test_line_continuations_join_a_command(self):
        self.record("owner/repo", A, "merge", "ok")
        self.assertFalse(self.blocked(f"gh pr merge 7 --repo owner/repo \\\n"
                                      f"  --match-head-commit {A} \\\n  --squash"))
        for c in ["gh api graphql \\\n  -f query='mutation { mergePullRequest(input: {}) { x } }'",
                  "gh api -X PUT \\\n  repos/o/r/pulls/7/merge",
                  "gh \\\n  pr merge 7 --squash", "gh pr \\\n  merge 7 --squash"]:
            self.assertTrue(self.blocked(c), c)

    def test_quotes_in_comments_and_single_quotes_are_text(self):
        for c in ["# Check the PR's merge state\ngh pr view 7 --json mergeStateStatus",
                  "git log --merges --format='%H %s' -5   # the PR's merge commits",
                  "gh pr comment 7 --body 'Run `gh pr merge 7 --squash` once green'",
                  "git commit -m 'Gate `gh pr merge` on a review record'"]:
            self.assertFalse(self.blocked(c), c)
        self.assertTrue(self.blocked('git commit -m "x `gh pr merge 7 --repo o/r`"'))

    def test_keywords_and_wrapper_options_do_not_hide_gh(self):
        for c in ["if gh pr checks 7 --watch; then gh pr merge 7 --squash; fi",
                  "for n in 7; do gh pr merge $n; done", "{ gh pr merge 7; }", "! gh pr merge 7",
                  "sudo -u someone gh pr merge 7", "env -u GH_TOKEN gh pr merge 7",
                  "nice -n 10 gh pr merge 7", "timeout 60 gh pr merge 7",
                  "echo 7 | xargs gh pr merge", "env gh pr merge 7", "time gh pr merge 7",
                  "FOO=1 gh pr merge 7"]:
            self.assertTrue(self.blocked(c), c)

    def test_more_ways_to_feed_a_shell(self):
        for c in ["cat <<'EOF' | bash\ngh pr merge 7 --repo owner/repo\nEOF",
                  "echo 'gh pr merge 7 --repo owner/repo' |& bash",
                  "bash <<< 'gh pr merge 7 --repo owner/repo'",
                  "cat <<EOF\n$(gh pr merge 7 --repo owner/repo)\nEOF",
                  nested(5)]:
            self.assertTrue(self.blocked(c), c)
        self.assertFalse(self.blocked("cat <<'EOF' > notes.md\nthen gh pr merge 7\nEOF"))

    def test_a_url_and_a_disagreeing_repo_are_refused_even_with_records(self):
        self.record("owner/repo", A, "merge", "ok")
        self.record("other/x", A, "merge", "ok")
        self.assertTrue(self.blocked(f"gh pr merge https://github.com/owner/repo/pull/7 "
                                     f"--repo other/x --match-head-commit {A}"))

    def test_gh_repo_from_the_environment_is_the_repository_checked(self):
        self.assertTrue(self.blocked(f"GH_REPO=owner/repo gh pr merge 7 --match-head-commit {A}"))

    def test_escaped_backticks_in_messages_are_text(self):
        for c in ['git commit -m "Rename \\`merge\\` to \\`combine\\`"',
                  'gh pr create --title x --body "Refactors \\`merge_configs\\` into one pass"',
                  'gh pr edit 3 --body "Adds \\`--merge\\` to the CLI"',
                  'gh pr comment 12 --body "Fixes \\`git merge\\` handling. It\'s done"',
                  f'bash record-review.sh owner/repo {A} merge "gate fixes; \\`gh pr merge\\` pinned"',
                  'git commit -m "$(cat <<EOF\nFix the \\`merge\\` step\nEOF\n)"']:
            self.assertFalse(self.blocked(c), c)

    def test_heredoc_text_and_delimiter_forms(self):
        for c in ["cat > NOTES.md <<'EOF'\nMerge plan: land after review.\nEOF\n"
                  "curl -fsSL https://sh.rustup.rs | sh -s -- -y",
                  "cat > a.md <<\\EOF\nthe PR's merge plan\nEOF",
                  "cat > a.md <<'END-OF-BODY'\nthe PR's merge plan\nEND-OF-BODY"]:
            self.assertFalse(self.blocked(c), c)

    def test_ssh_remote_commands_and_case_are_checked(self):
        for c in ["ssh host 'gh pr merge 7 --squash'",
                  'ssh -p 2222 host "cd repo && gh pr merge 7 --squash"',
                  "case $x in y) gh pr merge 7 --squash;; esac"]:
            self.assertTrue(self.blocked(c), c)
        self.assertFalse(self.blocked("ssh host 'git log --merges -3'"))

    def test_nesting_past_four_is_refused_even_when_pinned_and_recorded(self):
        self.record("owner/repo", A, "merge", "ok")
        pinned = f"gh pr merge 7 --repo owner/repo --match-head-commit {A}"
        self.assertFalse(self.blocked(pinned))
        cmd = pinned
        for _ in range(5):
            cmd = "bash -c " + shlex.quote(cmd)
        self.assertTrue(self.blocked(cmd))

    def test_fifth_review_forms(self):
        for c in ["{ cat <<EOF\ngh pr merge 7\nEOF\n} | bash",
                  "(cat <<EOF\ngh pr merge 7\nEOF\n) | bash",
                  "ssh host -t 'gh pr merge 7'", "ssh host -- 'gh pr merge 7'",
                  "ssh -tp 2222 host 'gh pr merge 7'", "ssh -B en0 host 'gh pr merge 7'",
                  "ssh -P tag host 'gh pr merge 7'", "timeout 30 ssh host 'gh pr merge 7'",
                  "x=`echo \\`gh pr merge 7\\` `",
                  "ssh -c aes128-ctr host <<EOF\ngh pr merge 7\nEOF"]:
            self.assertTrue(self.blocked(c), c)
        for c in ["ssh -o User=merge host uptime", "ssh -p2222 merge-host 'git log --merges -3'",
                  "ssh host", "ssh -i merge_key host 'grep merge /etc/x.conf'"]:
            self.assertFalse(self.blocked(c), c)

    def test_sixth_review_forms(self):
        for c in ["{ echo start > /tmp/log; cat <<EOF\ngh pr merge 7\nEOF\n} | bash",
                  "{ cat <<EOF; echo x > /tmp/log\ngh pr merge 7\nEOF\n} | bash",
                  "{ cat >/dev/stdout <<EOF\ngh pr merge 7\nEOF\n} | bash",
                  "find /etc/ssh -exec gh pr merge 7 \\;"]:
            self.assertTrue(self.blocked(c), c)
        for c in ["cat <<EOF >notes.md\nthe merge plan\nEOF", "cat >notes.md <<EOF\nthe merge plan\nEOF"]:
            self.assertFalse(self.blocked(c), c)

    def test_record_review_refuses_a_commit_of_another_repository(self):
        p = self.record("someone/else", A, "merge", "ok")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not a commit in someone/else", p.stderr)

    def test_a_record_covers_a_commit_with_the_same_tree(self):
        rerun = f"gh pr merge 7 --repo owner/repo --match-head-commit {RERUN} --squash"
        self.assertEqual(self.record("owner/repo", A, "merge", "ok").returncode, 0)
        self.assertTrue(self.blocked(rerun))  # A's tree differs from RERUN's
        self.assertEqual(self.record("owner/repo", B, "merge", "ok").returncode, 0)
        self.assertFalse(self.blocked(rerun))
        # The tree is read in the hook's working directory; elsewhere only an
        # exact record passes.
        data = {"tool_name": "Bash", "tool_input": {"command": rerun}, "cwd": self.tmp.name}
        p = subprocess.run([sys.executable, str(GATE)], input=json.dumps(data),
                           capture_output=True, text=True, env=self.env, cwd=self.tmp.name)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not fetched here", p.stderr)

    def test_only_a_last_line_of_reviewed_or_waived_covers(self):
        path = pathlib.Path(self.env["CS_REVIEW_DIR"]) / "owner" / "repo" / A
        path.parent.mkdir(parents=True)
        tree = git("rev-parse", A + "^{tree}")
        for line in [f"2026-12-03T00:00:00Z fix-first tree={tree} PR body wrong",
                     "", "2026-12-03T00:00:00Z"]:
            path.write_text(line + "\n")
            self.assertTrue(self.blocked(PINNED), line)
        path.write_text(f"2026-12-03T00:00:00Z waived tree={tree} lockfile\n")
        self.assertFalse(self.blocked(PINNED))
        # A record from before trees were stored still covers its own SHA.
        path.write_text("2026-12-01T00:00:00Z reviewed no blocking findings\n")
        self.assertFalse(self.blocked(PINNED))
        # Nor does a non-covering record lend its tree to another commit.
        rerun = f"gh pr merge 7 --repo owner/repo --match-head-commit {RERUN} --squash"
        b_tree = git("rev-parse", B + "^{tree}")
        (path.parent / B).write_text(f"2026-12-03T00:00:00Z fix-first tree={b_tree} x\n")
        self.assertTrue(self.blocked(rerun))

    def test_a_retracted_record_covers_nothing(self):
        self.assertNotEqual(self.record("owner/repo", B, "--retract", "x").returncode, 0)
        self.record("owner/repo", B, "merge", "ok")
        rerun = f"gh pr merge 7 --repo owner/repo --match-head-commit {RERUN} --squash"
        pinned_b = f"gh pr merge 7 --repo owner/repo --match-head-commit {B} --squash"
        self.assertFalse(self.blocked(pinned_b))
        self.assertEqual(self.record("owner/repo", B, "--retract", "recorded in error").returncode, 0)
        self.assertTrue(self.blocked(pinned_b))
        self.assertTrue(self.blocked(rerun))
        self.record("owner/repo", B, "merge", "re-reviewed")
        self.assertFalse(self.blocked(pinned_b))

    def test_retracting_withdraws_every_record_of_the_tree(self):
        self.record("owner/repo", B, "merge", "ok")
        self.record("owner/repo", RERUN, "merge", "copied")
        self.record("owner/repo", A, "merge", "ok")
        p = self.record("owner/repo", B, "--retract", "recorded in error")
        self.assertEqual(p.returncode, 0)
        self.assertIn(f"{RERUN} (same tree)", p.stdout)
        for sha in (B, RERUN):
            self.assertTrue(self.blocked(f"gh pr merge 7 --repo owner/repo --match-head-commit {sha}"),
                            sha)
        self.assertFalse(self.blocked(PINNED))  # A's tree is another tree

    def test_retracting_reads_past_empty_records_and_bare_tree_lines(self):
        d = pathlib.Path(self.env["CS_REVIEW_DIR"]) / "owner" / "repo"
        d.mkdir(parents=True)
        tree = git("rev-parse", B + "^{tree}")
        (d / B).write_text(f"2026-12-11T00:00:00Z reviewed tree={tree}\n")  # no summary
        (d / ("0" * 40)).write_text("")  # sorts before RERUN; an old-style touched record
        (d / RERUN).write_text(f"2026-12-11T00:00:00Z reviewed  tree={tree}  copied\n")
        p = self.record("owner/repo", B, "--retract", "recorded in error")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.blocked(f"gh pr merge 7 --repo owner/repo --match-head-commit {RERUN}"))

    def test_a_replace_ref_does_not_lend_a_tree(self):
        clone = pathlib.Path(self.tmp.name) / "clone"
        subprocess.run(["git", "clone", "-q", str(WORK), str(clone)], check=True)
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL=os.devnull)
        (clone / "f").write_text("three\n")
        subprocess.run(["git", "-C", str(clone), "commit", "-q", "-am", "three"], check=True, env=env)
        e = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"], check=True,
                           capture_output=True, text=True).stdout.strip()
        subprocess.run(["git", "-C", str(clone), "replace", e, B], check=True)
        subprocess.run(["git", "-C", str(clone), "remote", "add", "up",
                        "git@github.com:owner/repo.git"], check=True)
        # Recording E in the clone stores E's own tree, not B's through the replace ref.
        p = subprocess.run(["bash", str(RECORD), "owner/repo", e, "merge", "x"],
                           capture_output=True, text=True, env=self.env, cwd=clone)
        self.assertEqual(p.returncode, 0, p.stderr)
        e_tree = subprocess.run(["git", "-C", str(clone), "--no-replace-objects", "rev-parse",
                                 e + "^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertIn(f"tree={e_tree} ", (pathlib.Path(self.env["CS_REVIEW_DIR"]) / "owner" / "repo" / e).read_text())
        (pathlib.Path(self.env["CS_REVIEW_DIR"]) / "owner" / "repo" / e).unlink()
        self.record("owner/repo", B, "merge", "ok")
        data = {"tool_name": "Bash", "cwd": str(clone), "tool_input": {
            "command": f"gh pr merge 7 --repo owner/repo --match-head-commit {e}"}}
        p = subprocess.run([sys.executable, str(GATE)], input=json.dumps(data),
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 2)

    def test_record_review_with_pr_checks_the_head_and_names_the_pr(self):
        def record_pr(pr, sha, head):
            env = dict(self.env, **({"FAKE_PR_HEAD": head} if head else {}))
            return subprocess.run(["bash", str(RECORD), "--pr", pr, "owner/repo", sha, "merge", "ok"],
                                  capture_output=True, text=True, env=env, cwd=WORK)
        self.assertNotEqual(record_pr("x", A, A).returncode, 0)
        self.assertNotEqual(record_pr("7", A, None).returncode, 0)  # gh cannot read the PR
        p = record_pr("7", A, B)  # the head moved to another tree
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("review the current head", p.stderr)
        self.assertEqual(record_pr("7", B, RERUN).returncode, 0)  # the head has B's tree
        line = (pathlib.Path(self.env["CS_REVIEW_DIR"]) / "owner" / "repo" / B).read_text()
        self.assertIn(" pr=7 ", line)
        for tail in (["--pr", "8", "x"], ["x", "--pr", "8"]):
            p = subprocess.run(["bash", str(RECORD), "owner/repo", B, "merge", *tail],
                               capture_output=True, text=True, env=self.env, cwd=WORK)
            self.assertNotEqual(p.returncode, 0, tail)
            self.assertIn("--pr goes first", p.stderr)

    def test_a_record_naming_a_pr_covers_only_that_pr(self):
        self.record("owner/repo", A, "merge", "ok")  # no PR: covers any
        path = pathlib.Path(self.env["CS_REVIEW_DIR"]) / "owner" / "repo" / B
        tree = git("rev-parse", B + "^{tree}")
        path.write_text(f"2026-12-11T00:00:00Z reviewed tree={tree} pr=7 ok\n")
        for pr, sha, blocked in [("7", B, False), ("8", B, True), ("7", RERUN, False),
                                 ("8", RERUN, True), ("8", A, False)]:
            self.assertEqual(self.blocked(f"gh pr merge {pr} --repo owner/repo --match-head-commit {sha}"),
                             blocked, (pr, sha))
        for sel, blocked in [("'#8'", True), ("008", True), ("some-branch", True),
                             ("feature/pull/7", True),
                             ("'#7'", False), ("007", False)]:
            self.assertEqual(self.blocked(f"gh pr merge {sel} --repo owner/repo --match-head-commit {B}"),
                             blocked, sel)
        self.assertTrue(self.blocked(f"gh pr merge https://github.com/owner/repo/pull/8 "
                                     f"--match-head-commit {B}"))
        self.assertFalse(self.blocked(f"gh pr merge https://github.com/owner/repo/pull/7 "
                                      f"--match-head-commit {B}"))
        rc, err = self.gate(f"gh pr merge 8 --repo owner/repo --match-head-commit {B}")
        self.assertIn(f"--pr 8 owner/repo {B} merge", err)
        rc, err = self.gate(f"gh pr merge some-branch --repo owner/repo --match-head-commit {B}")
        self.assertIn("by branch name", err)

    def test_an_internal_error_lets_the_command_through(self):
        p = subprocess.run([sys.executable, str(GATE)], input="not json",
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 0)

    def agy_gate(self, command, tool="run_command", cwd=WORK, workspace_paths=None, env=None):
        data = {
            "hookEventName": "PreToolUse",
            "toolCall": {"id": "toolu_01", "name": tool, "args": {"CommandLine": command}},
        }
        if cwd is not None:
            data["cwd"] = str(cwd)
        if workspace_paths is not None:
            data["workspacePaths"] = [str(p) for p in workspace_paths]
        p = subprocess.run([sys.executable, str(GATE)], input=json.dumps(data),
                           capture_output=True, text=True, env=env or self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_antigravity_payload_denies_unreviewed_merge_and_allows_reviewed(self):
        # Non-shell tool is allowed with empty JSON object.
        self.assertEqual(self.agy_gate("gh pr merge 7 --repo owner/repo", tool="read_file"), {})
        # Unpinned merge is denied with decision: deny and reason on stdout (exit 0).
        denied = self.agy_gate("gh pr merge 7 --repo owner/repo")
        self.assertEqual(denied["decision"], "deny")
        self.assertIn("BLOCKED by the review gate", denied["reason"])
        # Reviewed pinned merge is allowed.
        self.record("owner/repo", A, "merge", "ok")
        self.assertEqual(self.agy_gate(PINNED), {})
        # Same-tree rerun commit is allowed using cwd from the hook payload even
        # when the hook process's own cwd is elsewhere (e.g. plugin root).
        self.record("owner/repo", B, "merge", "ok")
        self.assertEqual(
            self.agy_gate(f"gh pr merge 7 --repo owner/repo --match-head-commit {RERUN}"),
            {},
        )
        # When cwd is absent, workspacePaths[0] supplies the repo working directory.
        self.assertEqual(
            self.agy_gate(
                f"gh pr merge 7 --repo owner/repo --match-head-commit {RERUN}",
                cwd=None, workspace_paths=[WORK],
            ),
            {},
        )

    def test_antigravity_plugin_root_and_malformed_payloads(self):
        # PLUGIN_ROOT is used when CLAUDE_PLUGIN_ROOT is unset.
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_PLUGIN_ROOT"}
        env["PLUGIN_ROOT"] = "/opt/agy-plugin"
        denied = self.agy_gate(PINNED, env=env)
        self.assertEqual(denied["decision"], "deny")
        self.assertIn("/opt/agy-plugin/skills/review/references/record-review.sh", denied["reason"])
        # Malformed Antigravity fields do not crash; non-string cwd/workspacePaths
        # still allow a normal deny on an unpinned merge, and non-dict args returns {}.
        p = subprocess.run(
            [sys.executable, str(GATE)],
            input=json.dumps({"toolCall": {"name": "run_command", "args": "not-a-dict"}}),
            capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), {})
        p2 = subprocess.run(
            [sys.executable, str(GATE)],
            input=json.dumps({
                "toolCall": {"name": "run_command", "args": {"CommandLine": "gh pr merge 7 --repo owner/repo"}},
                "cwd": 123,
                "workspacePaths": "/tmp",
            }),
            capture_output=True, text=True, env=self.env)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(json.loads(p2.stdout)["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
