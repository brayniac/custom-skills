# custom-skills

A personal library of agent skills, packaged as a Claude Code plugin, an
Antigravity plugin (`.antigravity-plugin/plugin.json` and root `hooks.json`),
and a pi package (`package.json`). The repository root is both the plugin
(`.claude-plugin/plugin.json`) and its Claude Code marketplace
(`.claude-plugin/marketplace.json`, named `custom-skills`). Each
`skills/<name>/SKILL.md` is listed as `cs:<name>` in Claude Code: the prefix is
the `name` in `.claude-plugin/plugin.json`, kept short because it is typed
before every skill, while the marketplace and its entry stay `custom-skills`,
so installs are `custom-skills@custom-skills`. The Rust crate at the root is
not part of the plugin: it is `skillcheck`, which refuses a skills tree Claude
Code would load wrongly. Pi loads the same `skills/` and `pi/extension.ts`,
which supplies what Claude Code does for the skills and pi does not.

Most work here is **writing skills**. README.md covers install, updating, and
moving from the old MCP server. This file covers what is not obvious from the
code.

## Checks

Run all of these before claiming a change is done:

```sh
cargo run --quiet                                  # skillcheck over skills/
cargo fmt --all -- --check
cargo clippy --all-targets --locked -- -D warnings
cargo test --locked
claude plugin validate .                           # manifests only
agy plugin validate .                              # Antigravity manifest and hooks
```

Changing `hooks/`, also run `python3 hooks/test_review_gate.py` and
`python3 hooks/test_confidential_guard.py`. Changing
`pi/`, `package.json`, `hooks/review_gate.py` or `skills/review/` (the test
reads that skill), also run `python3 pi/test_extension.py`, which needs pi
installed.

GitHub Actions (`.github/workflows/ci.yml`) runs the first four and both hook
tests on every pull request and every push to `main`, as the jobs `check`
(skillcheck), `lint` (fmt and clippy) and `test` (cargo test and the hook
tests). `claude plugin validate` needs Claude Code, `agy plugin validate` needs
Antigravity and `pi/test_extension.py` needs pi; the runners have none of them,
so run them locally when a manifest, `hooks.json` or the pi extension changes.
`claude plugin validate`'s "No version specified" warning and `agy plugin
validate`'s `no version` and `hooks/hooks.json: never loaded` warnings are
expected (see Invariants; `hooks/hooks.json` is for Claude Code).

`claude plugin validate` does not look inside skills. It passed a copy of this
repository with a skill whose frontmatter was not valid YAML, a skill whose
`name` differed from its directory, and an empty skill directory. Claude Code
loads such a skill with empty metadata, so it drops out of the listing with no
error. That is why `skillcheck` exists; keep it failing on those cases.

## Invariants

- **Skills here are generic.** They must not depend on, or name, a particular
  person's machines, hosts or private infrastructure: a skill that needs such
  detail belongs in a private plugin that builds on this one, and nothing here
  refers to such a plugin. Measured evidence keeps its numbers and what was
  measured, described by hardware class rather than by host. The test
  `skills_contain_no_forbidden_term` in `src/skill.rs` fails `cargo test` when
  a tracked file contains a term from the file `$CS_FORBIDDEN_TERMS` names, or
  from `forbidden-terms.txt` at the root (git ignores it). The list is kept
  outside this repository, so its terms never appear here; with neither file
  the test checks nothing. A term matches as a whole word, case-insensitively;
  `#` matches a digit and a trailing `*` makes it a prefix
  (`the_term_check_matches_words_not_substrings` has the cases).
- **A skill must work on a host with only this plugin installed.** Ship the
  script, config values and endpoints in the skill (`references/`), and name
  them through `${CLAUDE_SKILL_DIR}`. Point at another repository only for work
  that has to happen there. One exception: the SystemsLab mechanics live in
  the `systemslab` plugin from the iopsystems/systemslab-skills repository
  (`systemslab:systemslab`, `-study`, `-metrics`), which the SystemsLab
  vendor maintains. `cs:systemslab` points at it, and every profile that
  does SystemsLab work installs both plugins.
- **Sibling files are named `${CLAUDE_SKILL_DIR}/references/<file>`.** Claude
  Code substitutes the skill's absolute directory when it loads the body. A bare
  `references/<file>` resolves against the session's working directory. Another
  skill's file is `${CLAUDE_SKILL_DIR}/../<other>/references/<file>`.
  `skillcheck` fails on a path that names no file; a path containing `<` is a
  placeholder and is skipped. The substitution happens only in a `SKILL.md`
  body: a file under `references/` names a sibling as "`<file>`, beside this
  file", "`<file>` (beside this file)" or "`<file>` beside this file", which
  `skillcheck` checks, and another skill's file by that skill's name and
  relative path, which it does not.
- **Skills do not act when loaded.** A skill returns instructions; a script
  beside it runs only when the body tells the agent to run it. Do not add hooks,
  monitors, or MCP servers to the plugin without deciding that deliberately. The
  plugin has two hooks, both PreToolUse hooks on `Bash` (Claude Code, via
  `hooks/hooks.json`) and `run_command` (Antigravity, via root `hooks.json`).
  The first,
  `hooks/review_gate.py`, refuses a PR merge unless it is pinned with
  `--match-head-commit` to a head `review`'s `record-review.sh` recorded, or to
  a commit with the same tree as one (it runs `git rev-parse` to compare). It
  backs up `pr` and `merge`, which run `review`; it is not the review, and it
  does not see a gh alias or gh run from another language.
  `python3 hooks/test_review_gate.py` tests it offline (CI's `test` job runs
  it). The pi package (`package.json`) has one extension,
  `pi/extension.ts`, which runs the same gate on pi's bash calls, resolves
  `${CLAUDE_SKILL_DIR}` for pi, and adds a `fresh_agent` tool. It acts on every
  bash call and every provider request, and was added as a deliberate exception
  to this rule, like the hooks. The second hook, `hooks/confidential_guard.py`,
  refuses a `gh issue|pr create|edit|comment`, `git commit` or `git push` whose
  text or `--body-file` contains a term from the profile's
  `confidential-terms.txt`, unless every repository it could reach is in
  `confidential-detail-repos.txt`. Both files are read from
  `$CLAUDE_CONFIG_DIR`, else for Antigravity `~/.gemini/config` when
  `confidential-terms.txt` is present there, else `~/.claude`, so each
  profile has its own lists and existing Claude Code lists protect Antigravity
  sessions by default; with no terms file it allows everything. It fails open
  on its own errors.
  It matches the space-separated forms `--body-file <path>` and `-F <path>`.
  A publishing line is checked against the session cwd's remotes (or the
  first `--repo <owner/name>` in it) and every repo a walk of the line finds:
  the walk follows `cd`, `pushd` and `git -C`, and reads gh's `-R`, `--repo`,
  `--repo=` and selector URLs. Two shapes of line are checked without the
  cwd. A line of gh publishes that each name their repo is checked against
  those repos. In Claude Code, a line in a strict form, read by its own
  parser from the raw text, is allowed when every repo it reaches is
  permitted. So `git -C <other repo> commit` and `push` from a session in
  another repository pass when the other repository is permitted. Any other
  git line (with a redirection, `;`, a newline, a heredoc, a variable, `cd`,
  `-c` or a push option not listed) is checked against the session cwd's
  remotes, or the first `--repo`, and the repos the walk finds. The strict
  form needs all of:
  - commands joined only by an unquoted `&&`, with words of plain characters
    or quoted text with no expansion;
  - each command `git -C <dir> <subcommand>`, optionally with `--no-pager`,
    with `commit`, `push`, `add`, `status`, `log`, `diff`, `show` or
    `rev-parse`, and no argument starting with `--ou`;
  - for a commit or push, a directory with at least one remote, every remote
    URL in a `https://[user@]github.com/`, `ssh://git@github.com[:22]/` or
    `git@github.com:` form, and config setting no ssh command, proxy, remote
    helper or `http.*` option;
  - a push taking a few listed options and going to one of the directory's
    remotes, or to a URL of those forms when no `insteadOf` or
    `pushInsteadOf` rule is set;
  - for a push, every configured default push destination one of the
    remotes or `.`, no `.gitmodules` in the work tree, and no
    `push.recurseSubmodules` or `submodule.recurse` in any config scope;
    with no destination, one remote or a remote named `origin`.

  The guard does not cover
  `--file`, `--body "$(cat f)"`, `gh api`, `gh release create --notes` or
  `git tag -m`.
  `python3 hooks/test_confidential_guard.py` tests it offline. The pi
  extension does not run it.
- **No `version` in `plugin.json`.** Without it, an install's version is the
  commit SHA, so `claude plugin update` and auto-update pick up every merge. A
  pinned version would hold every host on the old copy until someone changed
  the string.
- **Frontmatter holds exactly `name` and `description`.** `name` matches
  `[a-z0-9-]{1,64}` with no leading, trailing or doubled hyphen (the Agent
  Skills rule; pi warns on a name that breaks it) and equals the directory
  name; `description` is at most 1,024 characters (the Agent Skills limit; pi
  warns past it, Claude Code truncates at 1,536). `skillcheck` rejects any
  other key so a misspelled one fails instead of being ignored; add a key to
  `Frontmatter` in `src/skill.rs` when a skill needs one Claude Code supports.
- **The description listing has a budget.** In Claude Code 2.1.308 it is the
  context window in tokens (200,000 when unknown) times characters per token
  times 0.01. Characters per token is 4 for Claude 3 and 4.x models and 3 for
  later ones, so a Claude 5 model gets 30,000 characters at 1M tokens and
  6,000 at 200,000. `SLASH_COMMAND_TOOL_CHAR_BUDGET` or
  `skillListingBudgetFraction` overrides it. It counts every skill in the
  session (user, project, every plugin, bundled), each entry as
  `- cs:<name>: <description>` on its own line. Past the budget every skill
  keeps its name; bundled skills keep their descriptions, and the others keep
  theirs in order of recent use (use count decayed with a 7-day half-life)
  until the budget is spent. `skillcheck` prints the description total
  (23,677 characters for 31 skills on 2026-12-01), which fits a 1M window
  and not a 200,000 one.

## Adding or changing a skill

`cs:skill` (`skills/skill/SKILL.md`) is the authoritative process; read it
before writing one. In short:

1. `skills/<name>/SKILL.md`, named with the word a person types after `/cs:`
   (a hyphenated phrase only when one word is ambiguous), YAML frontmatter
   with `name` and `description`.
2. The `description` is the only text an agent sees when choosing a skill — it
   states what the skill does *and* ends with "Use when …". These run long (a
   few lines); that is deliberate, not sloppy.
3. The body is instructions to an agent: numbered steps, explicit inputs,
   explicit stopping conditions, and explicit "do not" lines.
4. Long material goes in `skills/<name>/references/`, named in the body as
   `${CLAUDE_SKILL_DIR}/references/<file>`, so the body stays short enough to
   read every time.
5. `cargo run --quiet`, and try it in a session: `claude --plugin-dir .`.

Conventions the existing skills follow:

- Prose wraps at 80 columns. Frontmatter `description` and Markdown tables are
  the exceptions and run long on one line.
- Skills cross-reference each other by name in backticks (`` `interpret` ``,
  `` `review` step 4 ``) rather than restating the other skill.
  Keep those references accurate when a skill is renamed or its steps are
  renumbered.
- `skills/` is a flat list. Claude Code loads `skills/<name>/SKILL.md`, and
  for each path `plugin.json` lists under `skills` (`"skills":
  ["./skills/<group>"]`), `<path>/SKILL.md` or `<path>/<name>/SKILL.md`.
  `skillcheck` fails on a skill at any other depth and on a listed path
  outside `skills/`.
  A skill directory may be a relative symlink to a directory elsewhere in the
  repository; a git install copies the target, and `skillcheck` judges the
  skill where it is listed.

### Iterating

A plugin installed from the checkout as a local-directory marketplace loads in
place: an edit takes effect at the next session or after `/reload-plugins`. One
installed from GitHub runs from a cached copy and changes only on update. For
a one-off session, `claude --plugin-dir .`.

## Layout

| Path | Responsibility |
| --- | --- |
| `.claude-plugin/plugin.json` | Claude Code plugin manifest |
| `.claude-plugin/marketplace.json` | The `custom-skills` marketplace, with this repository as its one plugin (`"source": "./"`) |
| `.antigravity-plugin/plugin.json` | Antigravity plugin manifest |
| `hooks.json` | Antigravity `PreToolUse` hook config (runs `hooks/review_gate.py` and `hooks/confidential_guard.py` on `run_command`) |
| `skills/` | The skills |
| `.github/workflows/ci.yml` | CI: skillcheck, fmt, clippy, cargo test and the hook tests |
| `hooks/` | Claude Code `hooks.json`, the review gate (`review_gate.py`) and the confidential guard (`confidential_guard.py`), each with its test |
| `package.json` | The pi package manifest: the skills and `pi/extension.ts` |
| `pi/` | The pi extension and its end-to-end test |
| `src/skill.rs` | The rules `skillcheck` enforces, and their tests |
| `src/main.rs` | The `skillcheck` command |

Tests live inline in `#[cfg(test)]` modules. A new rule in `src/skill.rs` gets a
test that fails without it.

## Commits

Subject lines are sentence-case statements of what changed and why it matters,
often `<verb> <thing>: <the point>` — "Add calibrate-to-source: what travels,
and what a local null costs", "Correct the W1 ratio's meaning, and add the
reading that replaces it". Not conventional-commit prefixes.

Bodies are substantial when the change is substantial: for a skill carrying an
empirical claim, the body records the evidence — what was measured, across
what, and what the numbers were — because that reasoning has no other home in
the repo. A correction says plainly what was wrong and what replaced it.
