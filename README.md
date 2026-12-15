# custom-skills

A personal library of agent skills, packaged for Claude Code, Antigravity and
pi. This repository is both the plugin and the Claude Code marketplace it is
installed from. Each skill is a directory under `skills/` holding a `SKILL.md`;
Claude Code lists it as `cs:<name>` and loads its instructions when the skill
is invoked.

## Install

On any machine with Claude Code:

```sh
claude plugin marketplace add brayniac/custom-skills
claude plugin install --scope user custom-skills@custom-skills
```

Both commands run without prompts, so they work when provisioning a VM. Start a
new session, or run `/reload-plugins` in one that is open, and the skills are
listed as `cs:*`.

Turn on auto-update, so each machine picks up every merge:

```sh
python3 - <<'PY'
import json, os
cfg = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
p = os.path.join(cfg, "settings.json")
d = json.load(open(p))
m = d.setdefault("extraKnownMarketplaces", {}).setdefault("custom-skills", {})
m.setdefault("source", {"source": "github", "repo": "brayniac/custom-skills"})
m["autoUpdate"] = True
json.dump(d, open(p, "w"), indent=2)
PY
```

Toggling **Enable auto-update** for the marketplace under `/plugin` →
**Marketplaces** does the same. A value in settings overrides the one `/plugin`
stores in `known_marketplaces.json`; with neither, a third-party marketplace
does not auto-update. Without auto-update, run
`claude plugin update custom-skills@custom-skills` after a merge. The plugin
sets no `version`, so its version is the commit it was installed from and every
merge is an update.

An install from GitHub runs from a copy Claude Code takes at install time
(`plugins/cache/custom-skills/custom-skills/<commit>` in the config directory),
so a merge reaches sessions only after an update. `claude plugin list` shows
the commit a config directory runs.

Each Claude Code config directory (`CLAUDE_CONFIG_DIR`, such as `~/.claude`
and a second profile directory) has its own marketplaces, plugins and settings,
so install and turn on auto-update in each, with `CLAUDE_CONFIG_DIR` set for
the commands above.

### On a machine with the repository checked out

Add the checkout instead of GitHub, and the plugin loads in place from it: an
edit takes effect at the next session start or after `/reload-plugins`, with
nothing to update. `claude plugin list` shows `Read from: <checkout>`.

```sh
claude plugin marketplace add /path/to/custom-skills
claude plugin install --scope user custom-skills@custom-skills
```

A marketplace name is registered once per config directory, so remove the GitHub
one first (`claude plugin marketplace remove custom-skills`) if it is already
added.

### Testing a change before it merges

`claude --plugin-dir <checkout>` loads a checkout for one session, without
touching the installed copy. A GitHub install stays on the commit it last
updated to. A checkout install follows the branch checked out in it, so test a
branch in a separate worktree or clone.

### Moving from the MCP server

This repository used to build an MCP server, `custom-skills-mcp`. Once the plugin
is installed, remove the server so the skills are not listed twice:

```sh
claude mcp remove custom-skills --scope user
rm -f ~/.cargo/bin/custom-skills-mcp
```

### Antigravity

The repository is also an Antigravity plugin (`.antigravity-plugin/plugin.json`
and root `hooks.json`). Install it from a checkout:

```sh
agy plugin install /path/to/custom-skills
```

Or load it live in place from your checkout by adding the parent directory to
`~/.gemini/config/plugins.json`:

```json
{
  "entries": [
    { "path": "/path/to/parent-of-custom-skills", "include_only": ["custom-skills"] }
  ]
}
```

Both `PreToolUse` hooks (`hooks/review_gate.py` and
`hooks/confidential_guard.py`) are wired through root `hooks.json` on
`run_command` and accept both Claude Code and Antigravity hook payloads. For
Antigravity payloads, `confidential_guard.py` reads both
`confidential-terms.txt` and `confidential-detail-repos.txt` from
`$CLAUDE_CONFIG_DIR` when set, else from `~/.gemini/config/` when
`confidential-terms.txt` is present there, else from `~/.claude/` so existing
Claude Code lists protect Antigravity sessions by default.

### Pi

The repository is also a [pi](https://pi.dev) package (`package.json`). Install
it from GitHub, or from a checkout to load it in place:

```sh
pi install git:github.com/brayniac/custom-skills
pi install /path/to/custom-skills
```

`pi update --extensions` updates a GitHub install; a checkout install picks up
an edit after `/reload`. Pi lists each skill by its bare name and runs one as
`/skill:<name>` (`/skill:review`, not `/cs:review`).

The package carries one extension, `pi/extension.ts`, which supplies what
Claude Code does for these skills and pi does not:

- `${CLAUDE_SKILL_DIR}`. A `/skill:<name>` expansion has it replaced with the
  skill's directory. A `SKILL.md` opened with the read tool gets a note naming
  the directory, and the file text is left as it is so an edit still matches. A
  read or bash call that still names the variable gets the directory of the
  skill loaded last, which is wrong after a second skill's `SKILL.md` was read
  or when the skill was loaded with `cat`.
- The review gate. The extension runs `hooks/review_gate.py` on every bash
  call; a merge it refuses comes back to the model as a blocked call. It lets
  the command through when `python3` is missing, when the gate takes over 10
  seconds, and, with a warning at startup, when `extension.ts` is loaded
  without `hooks/` beside it.
- `fresh_agent`. Skills such as `review` and `audit` start an agent that has
  not seen the session. This tool runs each task in a new `pi -p` process on
  the session's model and thinking level, up to four at once, and returns
  each agent's final message. An agent that ends in an error is reported as
  `FAILED` with pi's error. An agent started this way does not get the
  tool.

## The review gate

The plugin installs two hooks. The first refuses a PR merge from a `Bash`
(Claude Code) or `run_command` (Antigravity) call unless the merge is pinned to
a head commit with a review recorded on this machine:

```sh
gh pr merge <n> --repo <owner/repo> --match-head-commit <sha> --squash
```

`/cs:review` reviews a change with a fresh agent and, once its findings are
answered and its verdict is merge, records the head it read; `pr` and
`merge` run it before opening and merging. `--match-head-commit`
makes GitHub refuse the merge if the head moved after the review. The SHA has to
be written out: the gate reads the command before the shell expands a variable.

The gate parses common shell forms: line continuations, comments, newlines and
`;`, `&&` and `|`, `if`/`for`/`while` bodies, wrappers such as `sudo` and
`xargs`, `bash -c`, `eval`, `$( )` and backticks, and heredocs and here-strings
a shell reads, and the command `ssh` runs on another host.
`hooks/review_gate.py` lists exactly what it reads. It refuses `--auto`, a pipe
into a shell in a command that mentions a merge, and `gh api` merges (the pull
merge and repository `merges` endpoints, and the merge, auto-merge and
merge-queue mutations). It does not see a gh alias, gh run from another
language, or a branch merged locally and pushed to the base (not a PR merge), it
does not check the base branch, and whether GitHub re-checks the pinned head
when a merge queue or auto-merge completes is untested. It is a backstop for an
agent that skipped the review, not an access control.

When the gate refuses a merge, it prints the command that records a review. The
`review` skill has the reviewer agent run it when its verdict is merge, with
`--pr <n>` when the PR exists; the command then refuses unless the PR's head is
the SHA or has its tree, and the record covers only a merge that names that PR
by number or URL; a record without `--pr` covers a merge of any PR whose head
has the same tree. Nothing checks who runs it. For a change with nothing to
review, the same command takes `--waive "<reason>"` in place of the verdict, and
`--retract "<reason>"` withdraws a record and every other record of the same
tree. The command refuses a SHA that is neither in a local checkout with the
named repository as a remote nor found by `gh api` in that repository. A record
covers its commit and any commit with the same tree, such as an empty commit
pushed to rerun CI; the gate reads the merged commit's tree with git in the
working directory, so that commit must be fetched there. Records are files under
`~/.claude/cs-reviews` (`CS_REVIEW_DIR` moves them), so a merge from another
machine needs its own record there. To turn the gate off, disable the plugin;
removing `hooks/hooks.json` or root `hooks.json` lasts only until the plugin
next updates.

## The confidential guard

The second hook keeps named terms (a client, an engagement, a product under
test) out of repositories that have not been cleared for them. It fires on a
`Bash` (Claude Code) or `run_command` (Antigravity) call that publishes: `gh issue|pr` with `create`, `edit`, `comment`,
`review`, `merge`, `close` or `reopen`, `git commit` or `git push`. `gh api`
is not covered. It searches the command, including heredoc bodies, and any
`--body-file` or `-F` file for the terms in `confidential-terms.txt`,
case-insensitively, and refuses the command if one matches, unless every
repository the command could reach is listed in `confidential-detail-repos.txt`.

It finds those repositories in two layers.

- The base: the repository a `gh --repo OWNER/REPO` anywhere in the line
  names, else every remote of the hook input's `cwd`. With neither, the
  command counts as reaching an unknown repository, which is refused on a
  match. The base applies to any line with publish text, including forms
  such as `sh -c "git push"`, `eval` and heredoc bodies.
- The walk adds repositories. It removes heredoc bodies and `#` comments,
  splits the rest into shell words and simple commands, and follows them in
  order. `cd DIR` and `pushd DIR` move the directory for the commands after
  them (a `cd` in a pipeline, in the background or after `&&` is applied as
  if it always ran), and a `( ... )` subshell's moves end at its `)`. A `gh`
  publish goes to its own `-R`, `--repo` or `--repo=` value (`OWNER/REPO`,
  `HOST/OWNER/REPO` or a URL), else the URLs in its selector position, such as
  `gh pr comment https://github.com/OWNER/REPO/pull/3`, else the current
  directory's remotes. Option values are never read as either: which options
  take a value comes from a per-verb table of gh 2.100.0's options, and a
  selector URL in a command with an option outside that table is checked
  together with the current directory's remotes. A `git`
  publish goes to every remote of the directory it runs in, after its `-C`
  options, so a fork whose upstream is public is checked against the
  upstream too, and `git push URL` adds the URL's repository. A publish in
  a directory the walk cannot resolve (`cd "$W"`, `cd -`, `popd`,
  `git --git-dir` or `--work-tree`, `GIT_DIR`, `GIT_WORK_TREE` or
  `GIT_COMMON_DIR` before `git`), or a wrapper around `git` or `gh` after a
  `cd` (`sudo git`, `env -u X git`), makes the line an unknown repository.

The walk replaces the base in one case: every simple command in the line is
a `gh` publish resolved from that command's own `-R`, `--repo` or selector
URL (`gh pr comment URL`), and the whole line, heredoc bodies included, has
no `git` word, no other `gh` word, no `curl`, `wget`, `hub` or `xh`, and no
command substitution other than `$(cat <<...` or `$(cat PATH)`. So `gh pr
create -R OWNER/REPO ... --body-file F` works from any directory. A heredoc
body that mentions `git` or contains a backtick, and any other command in the
line, keep the base. A line the walk splits differently from bash (a quoted
`<<EOF`, a `#` inside `${...}`) can hide a following command other than those
publishers while the relaxation applies. A `git` publish made from outside any
repository is an unknown repository even when the walk resolves it.

Both files live in the profile's config directory: `$CLAUDE_CONFIG_DIR` when
set, else `~/.gemini/config` for Antigravity when `confidential-terms.txt` is
present there, else `~/.claude`. Both `confidential-terms.txt` and
`confidential-detail-repos.txt` come from that one directory, so profiles can
carry different lists. One entry per line; `#` starts a comment. Repositories
are `owner/name`. With no terms file the hook allows everything. Repository
visibility, cached in `.repo-visibility-cache` in the same directory, is
reported in the refusal and does not decide it.

It matches literal terms: a description that identifies a client without
using a listed term passes. It fails open on its own errors, and the pi
extension does not run it.

## Add a skill

Create `skills/<name>/SKILL.md`:

```markdown
---
name: my-skill
description: What it does. Use when <the situation that should trigger it>.
---

# My skill

1. First step.
2. Read `${CLAUDE_SKILL_DIR}/references/table.md` for the details.
```

`name` must match `[a-z0-9-]{1,64}`, with no leading, trailing or doubled
hyphen, and equal the directory name. `description` is the only text an agent
sees when choosing a skill, so it carries the trigger. It is at most 1,024
characters, the Agent Skills limit; Claude Code truncates at 1,536 and pi warns
past 1,024. Files beside `SKILL.md` are named through `${CLAUDE_SKILL_DIR}`,
which Claude Code replaces with the skill's absolute directory, so a bundled
script runs in place.

`cs:skill` says the same thing to an agent, with the rest of the conventions.
Skills here are generic: they must not depend on a particular person's
machines or infrastructure (`CLAUDE.md`, Invariants).

## Checks

Claude Code loads a skill whose frontmatter does not parse with empty metadata,
so a broken skill drops out of the listing without an error, and
`claude plugin validate` checks only the manifests. The `skillcheck` crate at
the repository root refuses those cases:

```sh
cargo run --quiet                 # check skills/
cargo fmt --all -- --check
cargo clippy --all-targets --locked -- -D warnings
cargo test --locked               # with CS_FORBIDDEN_TERMS set, also the term check
python3 hooks/test_review_gate.py  # the review gate, offline
python3 hooks/test_confidential_guard.py  # the confidential guard, offline
python3 pi/test_extension.py      # the pi extension; needs pi
claude plugin validate .          # manifests; a missing-version warning is expected
agy plugin validate .             # Antigravity manifest and hooks; missing-version and hooks/hooks.json warnings are expected
```

GitHub Actions runs all but the last three (`.github/workflows/ci.yml`).

## Layout

| Path | Responsibility |
| --- | --- |
| `.claude-plugin/plugin.json` | Claude Code plugin manifest |
| `.claude-plugin/marketplace.json` | The `custom-skills` marketplace, listing this repository as its one plugin |
| `.antigravity-plugin/plugin.json` | Antigravity plugin manifest |
| `hooks.json` | Antigravity `PreToolUse` hook config (runs `hooks/review_gate.py` and `hooks/confidential_guard.py` on `run_command`) |
| `skills/` | The skills |
| `.github/workflows/ci.yml` | CI on GitHub Actions |
| `hooks/` | Claude Code `hooks.json`, the review gate (`review_gate.py`) and the confidential guard (`confidential_guard.py`), each with its test |
| `package.json` | The pi package manifest |
| `pi/` | The pi extension (`extension.ts`) and its test |
| `src/skill.rs` | The rules `skillcheck` enforces, and their tests |
| `src/main.rs` | The `skillcheck` command |

Claude Code loads `skills/<name>/SKILL.md`. A skill in a grouping directory
(`skills/<group>/<name>/SKILL.md`) loads only when `plugin.json` lists
`./skills/<group>` under `skills`, which adds one level; `skillcheck` fails
on a skill Claude Code would not load.

## Credit

The skill structure started from
[iopsystems/skills-mcp](https://github.com/iopsystems/skills-mcp).

Dual-licensed under MIT or Apache-2.0.
