---
name: review
description: Review a change adversarially with a fresh-context agent, then answer the findings. The reviewer tries to break the change — concrete failure scenarios, every factual claim in comments, docs, commit messages and PR bodies checked against the code, staleness against the base branch, what a caller can no longer do when a public interface changed, and whether changed docs state current behaviour. Findings come back as file:line with a failure scenario, marked confirmed or plausible; blocking ones are reproduced before anything is applied. Records the reviewed head so the merge gate lets it through. Separate procedures cover someone else's PR and a design. Use before opening a PR (`pr` runs it), before merging (`merge` runs it; a hook refuses `gh pr merge` of an unreviewed head), when asked to review, adversarially review or sanity-check a change, a set of open PRs, someone else's PR, or a design doc, RFC or plan, and when answering findings from a person, Copilot or another agent.
---

# Review

Green gates show that a change is valid. They do not show that it works for
the people and systems that use it, or that what it says about itself is
true. A fresh reviewer told to break the change finds what the author, who
argued for it all session, cannot: a removed capability no caller in the tree
exercised, a doc claim the code contradicts, a PR that would undo one merged
the day before, a rebase that replayed someone else's commits.

| What is being reviewed | Procedure |
| --- | --- |
| a change by the user or this session, or any PR the user asks this session to merge | steps 1 to 8 |
| someone else's pull request, for the user to answer | steps 1 to 5 with `${CLAUDE_SKILL_DIR}/references/others.md`, which replaces 6 to 8 |
| a design, RFC, plan or proposal with no code yet | `${CLAUDE_SKILL_DIR}/references/design.md` |
| findings someone made on this session's change | step 7 |

A change whose gates are still red is not ready for review; fix those first
(`verify`).

## 1. Dispatch a fresh agent, not a fork

A fork inherits the context that produced the change and argues for it. Start
a new agent (`subagent_type` general-purpose; in pi, the `fresh_agent` tool)
and give it everything in the brief. For several PRs, one agent per PR, in
parallel. The reviewer is
read-only: no push, comment, approve, merge, submitted job or host change; a
worktree under the scratch directory if it needs a checkout. In steps 1 to 8,
its one write is the record of step 8, when its verdict is merge.

## 2. Write the brief

In this order:

1. **What the change does**, before and after stated plainly, and what has
   happened since it was written (merged neighbours, rebases), so the reviewer
   does not reconstruct intent or history from the diff.
2. **The mandates that apply** (steps 3 to 5), kept as separate sections.
   Combined into one instruction they produce a review that does none of them.
3. **Concerns as questions** ("does the cancel race with placement?"), not a
   checklist; a checklist invites agreement.
4. **Where to look**: the PR number or diff command, the files, the base.
5. **Conventions to check against**, by path: the repo's CLAUDE.md and style
   docs, `rust`, `prose`, `~/.claude/CLAUDE.md`.
6. **The output shape**: findings ranked most severe first, each with
   `file:line`, the offending text quoted, the concrete failure scenario, a
   concrete replacement (findings you have to interpret get half-applied),
   and **confirmed** (ran it, read the code path) or **plausible**.
   Unsubstantiated findings are dropped, not listed. Then the
   commands run and what they returned, what could not be checked, and a
   one-line verdict (merge, fix first, rebase, close as superseded).
7. **Permission to say a section is fine**, or the reviewer pads.
8. **The record command** (step 8), for the reviewer to run after its report
   when its verdict is merge, with the SHA it read written out:
   `bash ${CLAUDE_SKILL_DIR}/references/record-review.sh --pr <n> <owner/repo> <sha> merge "<summary>"`,
   without `--pr <n>` when no PR exists yet. A verdict other than merge is not
   recorded.

## 3. Mandate: what breaks (always)

- The failure scenario for each change: what input, state, timing or host
  makes it do the wrong thing. Partial failure, retries, restarts, a cancel
  mid-step, a host that is busy, a second run.
- **Every factual claim** in comments, docs, the commit message and the PR
  body, checked against the code or the live system (`evidence` step 2):
  numbers against the fixture they cite, "X has no Y" by a grep, "Z is gone
  from upstream" by looking. A false claim in a PR body ends up quoted as
  fact.
- **The branch against the base as it is now**: does it merge, does it undo
  or duplicate something merged since it was opened, does its base still
  exist. A stacked branch rebased onto a squash-merged parent carries the
  parent's commits again.
- Tests: would they fail on the regression the change prevents, and do they
  reach it through the real entry point.

## 4. Mandate: what a caller can no longer do (public interface changed)

- What could a caller do before that they cannot now? Hold two at once, call
  concurrently, use it across an `.await`, recover from an error, construct it
  without a builder. A removed capability produces no compiler error. An API
  change once passed every gate while removing the ability to hold two pooled
  connections at once, because every in-tree caller was sequential.
- Trace **every consumer** of each changed interface, here and in known
  dependents, and say what each does with it.
- The compiler error on misuse; a broken crate convention (units, naming,
  fallibility, borrow shape); anything now unreachable or exported but
  unusable.

## 5. Mandate: docs state current behaviour (docs or comments changed)

Ask for every instance of:

- metaphor, personification, idiom, imagery;
- rhetorical questions, asides, argument aimed at a reader, emphasis
  mid-sentence;
- long sentences where plain declarative ones would do;
- history instead of behaviour: what it used to be, why the old shape was
  wrong. The most common finding of this mandate is a doc comment written as
  the justification of the change;
- references a reader at HEAD cannot resolve (a plan section, a review thread,
  "the new approach");
- wording against `prose` (the reader, modality, one name per
  thing);
- a claim of absence, equivalence or who-does-what not checked by a grep
  (`pr`'s comment sweep,
  `${CLAUDE_SKILL_DIR}/../pr/references/sweep-comments.md` step 5);
- in a configuration or declaration file (TOML, YAML, a unit file, a host
  declaration), a comment that carries history (a date, "before that", the
  incident behind a constraint), run IDs, backup paths,
  argument for the change, or measured figures beyond the one a constraint
  rests on. What such a comment keeps, and where the rest goes, is
  `${CLAUDE_SKILL_DIR}/../pr/references/sweep-comments.md` step 1.

A comment can be well worded and false, so each claim is checked against the
code. Reference documentation describes the result; the argument goes in the
CHANGELOG, the PR or the journal. Name conventions to keep (issue-number
references, for example), and exclude registers meant to differ: a journal
entry is not reference documentation.

## 6. Check the findings

- **Reproduce a blocking finding before acting on it**: compile the misuse,
  run the input, read the code path. Do not apply what you have not
  reproduced, and say when you disagree.
- **Check the findings' own claims** before applying them (`evidence` step
  4): the quote is at the cited line, each count and behaviour it states is
  true, and every sentence of a proposed replacement is true. A reviewer's
  release count once went into a PR body as seven when `git log` gave nine.
- **Fix the class, not the instance.** When a finding is one case of a kind
  (a stale reference, a missing bound, a wrong unit), grep the files the
  change touches for the same kind and fix every instance before the next
  round.
- **Design findings go to the owner** before implementation; a reviewer can
  show a capability was lost, only the owner decides whether to restore it.
- **A finding against a PR body corrects or deletes the claim**, by section 4
  of `${CLAUDE_SKILL_DIR}/../pr/references/pr-body.md`.
- After applying a prose replacement, **check the old text is gone**
  (`rewrite-mechanically` step 5): a correction appended to a stale paragraph
  leaves documentation that says both things.
- **Re-run the full gate list** afterwards (`verify`); doc comments are
  compiled by doctests and checked by the intra-doc link lint.

## 7. Answer every finding

One disposition each: **fixed** (the commit), **disputed** (the evidence),
or **deferred** (why, where tracked, what reopens it). Reply where the finding
was made and list changes nobody asked for. The full procedure, including
answering a person's or Copilot's review, is
`${CLAUDE_SKILL_DIR}/references/answering.md`. Report the findings to the user
with the dispositions; an empty list means nothing actionable was found, not
that the change is correct.

Fix commits have not been reviewed, and a fix that changes a file changes the
tree, so the reviewer's record no longer covers the head. Send the new head
and the diff of the fixes to the same reviewer (resume it; in Claude Code,
SendMessage to its agent id) with the dispositions. It reviews the fixes and,
when its verdict is merge, records the new head; when every fix is mechanical
(a typo, a wrapped line, a renamed reference), it checks that they are and
records. Start a fresh reviewer when the first one cannot be resumed. When the
findings came from a person or Copilot, they cannot record: run a `review` of
the new head, whose reviewer records it.

## 8. Record the review

The reviewer records the head it read, when its verdict is merge, so the merge
gate (a PreToolUse hook) lets a merge pinned to it through:

```sh
bash ${CLAUDE_SKILL_DIR}/references/record-review.sh --pr <n> <owner/repo> <head-sha> merge "<summary>"
```

The session that asked for the review does not run this for a merge verdict:
not to copy a record onto a new head, not after correcting what a fix-first
review found, and not for a reviewer that did not run it. A head the reviewer
did not record goes back to the reviewer (step 7). The session confirms the
record exists before merging (`ls` the record directory, or let the gate
refuse) and reports the recorded SHA.

The merge must then pin that head: `gh pr merge <n> --repo <owner/repo>
--match-head-commit <head-sha>`, so GitHub refuses it if the head moved. For a
change with nothing to review (a version bump, a lockfile refresh), and only
when the user agrees, the session records `--waive "<reason>"` in place of
`merge "<summary>"`. The record does not cover the base: if the base branch
moved after the review, check the PR still merges and re-review when the base
change touches the same files.

The script refuses a SHA that is neither in a local checkout with
`<owner/repo>` as a remote nor found by `gh api` in `<owner/repo>`, and stores
the commit's tree. With `--pr <n>`, it reads the PR's head with `gh pr view`
and refuses unless the head is `<head-sha>` or has its tree, and the record
then covers only a merge that names that PR by number or URL. Pass `--pr`
whenever the PR exists; a review before the PR is opened (`pr` step 6) records
without it, and such a record covers a merge of any PR whose head has the same
tree, whatever its base, until `merge` step 8 reviews the PR and its reviewer
records with `--pr`. A record covers its commit and any commit with the same
tree, so an empty commit pushed to rerun CI needs no record of its own: the
gate reads the new head's tree with git in the working directory and finds the
reviewed one. A commit that changes any file has a different tree and needs
its own record, from the reviewer (step 7). To withdraw a record written in
error, the session or the reviewer runs the script with `--retract "<reason>"`
in place of the verdict; it withdraws every record of that tree. Do not delete
record files.

Nothing enforces who runs the script: the gate sees a record, not its author.
The rule is that only a reviewer whose verdict was merge writes one.

## Never

- **Never fork for a review.**
- **Never merge because the gates are green**, or merge a head whose tree no
  reviewer recorded.
- **Never apply a finding you have not reproduced** when it claims a failure,
  or implement a design finding without the owner's decision.
- **Never record a merge verdict for a reviewer** that did not record it
  itself, a review with a blocking finding open, or a waiver without the
  user.
- **Never ask for "illustrative examples"** of problems; ask for every
  instance.
