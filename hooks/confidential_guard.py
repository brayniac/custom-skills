#!/usr/bin/env python3
"""Keep engagement detail out of every repo except the ones we name.

Default deny. Engagement terms are permitted only in repos listed in
confidential-detail-repos.txt; anywhere else is blocked. Visibility is not the
gate -- a private repo nobody has thought about is still a repo nobody has
thought about -- but it is reported in the message, because PUBLIC changes how
urgently you care.

PreToolUse hook on Bash (Claude Code) or run_command (Antigravity), firing only
on commands that publish (gh issue/pr create|edit|comment|review|merge|close|reopen,
git commit, git push). Scans the command text, including heredoc bodies, and any
--body-file / -F referenced file.

Reads confidential-terms.txt, confidential-detail-repos.txt and
confidential-false-positives.txt from the profile's config directory
($CLAUDE_CONFIG_DIR, else for Antigravity ~/.gemini/config when
confidential-terms.txt is there, else ~/.claude): one entry per line, `#`
starts a comment. With no terms file, or an empty one, it allows everything.

A term matches case-insensitively. A bare term of five characters or fewer
matches whole words only (short terms sit inside common words: `iop` is in
IOPS); a longer bare term matches as a substring, so a client name still hits
inside an identifier. `word:TERM` and `substring:TERM` pick the mode
explicitly, and word edges are ASCII letters and digits only (`iop` matches in
`iop_trace` but not in `IOPS` or `iop2`). False-positive entries use the same
syntax and name text that must never count as a match: terms are matched on
the original text, and a hit is discarded only when it lies wholly inside a
span a false-positive entry matches, so a carve-out can never hide a term it
merely overlaps.

Fails open on internal errors: a bug here must not wedge normal work. It only
blocks on a positive term match. A publishing command whose repo it cannot
work out counts as reaching an unknown repo, which is not on the list.
"""
import json, os, re, shlex, subprocess, sys

def resolve_config_dir(is_agy):
    """Config directory holding confidential-terms.txt,
    confidential-detail-repos.txt and .repo-visibility-cache."""
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return os.environ["CLAUDE_CONFIG_DIR"]
    if is_agy:
        agy_dir = os.path.expanduser("~/.gemini/config")
        if os.path.exists(os.path.join(agy_dir, "confidential-terms.txt")):
            return agy_dir
    return os.path.expanduser("~/.claude")


# Default config directory (updated in main() for Antigravity when needed).
CONFIG_DIR = resolve_config_dir(False)
TERMS = os.path.join(CONFIG_DIR, "confidential-terms.txt")
PERMIT = os.path.join(CONFIG_DIR, "confidential-detail-repos.txt")
FALSE_POSITIVES = os.path.join(CONFIG_DIR, "confidential-false-positives.txt")
VIS_CACHE = os.path.join(CONFIG_DIR, ".repo-visibility-cache")

def load(path):
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path):
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


# A bare term this short matches whole words only; a longer one, as a
# substring.
WORD_DEFAULT_MAX = 5


def entry_pattern(entry):
    """(text, compiled pattern) for a terms-file or false-positives entry;
    (None, None) for an entry with no text.

    `word:TERM` matches TERM only as a whole word, `substring:TERM` anywhere.
    A bare TERM of WORD_DEFAULT_MAX characters or fewer matches as a whole
    word, a longer one as a substring. Always case-insensitive. Whole-word
    edges use lookarounds, not \\b, so a term that starts or ends in a
    non-word character (`.net`) still matches next to one. Only ASCII
    letters and digits bound a word: `iop` matches in `iop_trace` and
    `iop-trace` but not in `IOPS` or `iop2`. On upgrade, audit terms of
    WORD_DEFAULT_MAX characters or fewer: they matched as substrings
    before, so a short stem that must keep matching inside identifiers
    (`acme` in `acmecorp`) now needs an explicit `substring:` prefix.
    """
    lower = entry.lower()
    mode = None
    if lower.startswith("word:"):
        mode, entry = "word", entry[len("word:"):].strip()
    elif lower.startswith("substring:"):
        mode, entry = "substring", entry[len("substring:"):].strip()
    if not entry:
        return None, None
    if mode is None:
        mode = "word" if len(entry) <= WORD_DEFAULT_MAX else "substring"
    pat = re.escape(entry)
    if mode == "word":
        # Letters and digits bound a word; underscore and non-ASCII do not,
        # so `iop` still matches in `iop_trace` and `iopé`. A digit does:
        # `iop` does not match in `iop2` (use `substring:` if that matters).
        if re.match(r"[0-9A-Za-z]", entry):
            pat = r"(?<![0-9A-Za-z])" + pat
        if re.search(r"[0-9A-Za-z]\Z", entry):
            pat = pat + r"(?![0-9A-Za-z])"
    return entry, re.compile(pat, re.I)


def false_positive_spans(text, entries):
    """The spans the false-positive entries match in text.

    A term hit is discarded only when its whole span lies inside one of
    these spans: an entry carves out exactly the text it names, and can
    never hide a term it merely overlaps or cuts through. Terms are always
    matched against the original text, never a rewritten one.
    """
    spans = []
    for entry in entries:
        _, pat = entry_pattern(entry)
        if pat:
            spans.extend(m.span() for m in pat.finditer(text))
    return spans


def hit_outside(pat, text, fp_spans):
    """Whether pat matches text anywhere outside every false-positive span.

    Steps one character past a contained hit instead of past its end, so a
    self-overlapping term's next occurrence is not skipped (term `aa`,
    false positive `baa`, text `baaa`: the hit at 2-4 must still count).
    """
    pos = 0
    while True:
        m = pat.search(text, pos)
        if not m:
            return False
        if not any(s <= m.start() and m.end() <= e for s, e in fp_spans):
            return True
        pos = m.start() + 1


# Which repos a command reaches, in two layers, with a strict form read
# before both (below).
#
# The base is how this hook has always resolved a command: a line with
# publish text goes to the repo a `gh --repo OWNER/REPO` anywhere in it names,
# else to every remote of the hook input's cwd. A line with publish text and
# no such repo is an unknown repo. Publish text includes forms the walk does
# not parse, such as `sh -c "git push"`, `eval` and heredoc bodies.
#
# The walk adds repos. It removes heredoc bodies and `#` comments, splits the
# rest into simple commands with shlex, and follows them in order: `cd DIR`
# and `pushd DIR` move the directory, a `( ... )` subshell's moves end at its
# `)`, and each `gh issue|pr` publish and `git commit|push` is resolved where
# it runs: gh from its own -R/--repo or its selector URLs, git from the remotes
# after its -C options, plus a `git push URL`. A publish in a directory the
# walk cannot resolve (`cd "$W"`, `popd`, `--git-dir`, `GIT_DIR=`), or a
# wrapper around git or gh after a `cd` (`sudo git`, `env -u X git`), makes
# the line an unknown repo. Anything else the walk cannot parse adds nothing,
# so the base still applies.
#
# The walk replaces the base in one case: every simple command in the line is
# a gh publish resolved from its own -R, --repo or selector URL, and the whole
# line has no `git` word, no other `gh` word, no curl/wget/hub/xh and no
# command substitution other than `$(cat <<...` or `$(cat PATH)`. Those repos
# are then the whole answer, so `gh pr create -R OWNER/REPO` works from any
# directory. gh's options are read per verb from GH_OPTIONS; a selector URL
# counts only when every option in the command is in that table.

PUBLISHES = re.compile(
    r"\bgh\s+(issue|pr)\s+(create|edit|comment)\b|\bgit\s+(commit|push)\b")
GIT_ANYWHERE = re.compile(r"\bgit\b.*\b(?:commit|push)\b", re.S | re.I)
GIT_WORD = re.compile(r"\bgit\b", re.I)
# Command substitution other than `$(cat <<...` or `$(cat PATH)`, which only
# read a body.
SUBSTITUTION = re.compile(r"`|\$\((?!cat\s+(?:<<|[^;&|()`$\s]+\s*\)))")
# Other programs that publish; a line naming one keeps the base.
OTHER_PUBLISHERS = re.compile(r"\b(?:curl|wget|hub|xh)\b", re.I)
GIT_DIR_VARS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"}
# Publish-like text anywhere, including `sh -c "..."`, `eval`, `xargs` and
# heredoc bodies: the base checks such a line against the cwd's remotes.
LOOSE_PUBLISH = re.compile(
    r"\bgh\b.*\b(?:issue|pr)\b.*\b(?:create|edit|comment|review|merge|close|reopen)\b",
    re.S)
GH_WORD = re.compile(r"\bgh\b", re.I)
SEPARATORS = {";", "&", "&&", "|", "||", "|&", ";;"}
# Words that can come before a command without changing what it runs.
PREFIXES = {"command", "builtin", "exec", "time", "nohup", "env", "!", "{", "}",
            "if", "then", "else", "elif", "while", "until", "do"}
# gh 2.100.0: for each (group, verb), options that take a value and options
# that do not, from `gh GROUP VERB --help`. -R/--repo is handled separately.
GH_OPTIONS = {
    ('issue', 'create'): (
        {'--template', '--blocked-by', '--project', '-l', '--assignee', '--milestone', '-T', '-a', '-F', '-b', '--recover', '--type', '-p', '-t', '--attach', '--blocking', '-m', '--body', '--title', '--parent', '--label', '--body-file'},
        {'--web', '--editor', '-e', '-w'}),
    ('issue', 'edit'): (
        {'--add-project', '--remove-assignee', '--add-assignee', '--milestone', '--remove-blocking', '-F', '--remove-sub-issue', '--add-label', '--add-blocked-by', '-b', '--type', '--remove-blocked-by', '-t', '--remove-label', '--attach', '-m', '--add-blocking', '--add-sub-issue', '--body', '--remove-project', '--title', '--parent', '--body-file'},
        {'--remove-parent', '--remove-type', '--remove-milestone'}),
    ('issue', 'comment'): (
        {'-F', '--body', '-b', '--body-file', '--attach'},
        {'--delete-last', '--create-if-none', '--yes', '--editor', '-e', '-w', '--web', '--edit-last'}),
    ('issue', 'close'): (
        {'--reason', '-c', '-r', '--duplicate-of', '--comment'},
        set()),
    ('issue', 'reopen'): (
        {'-c', '--comment'},
        set()),
    ('pr', 'create'): (
        {'--template', '-B', '--project', '-l', '-r', '-H', '--assignee', '--milestone', '-T', '-a', '-F', '--base', '-b', '--recover', '-p', '-t', '--attach', '-m', '--body', '--title', '--reviewer', '--head', '--label', '--body-file'},
        {'-w', '--editor', '-d', '--fill', '--no-maintainer-edit', '-e', '--fill-verbose', '-f', '--draft', '--dry-run', '--web', '--fill-first'}),
    ('pr', 'edit'): (
        {'-B', '--add-project', '--remove-assignee', '--add-assignee', '--milestone', '-F', '--remove-reviewer', '--base', '--add-reviewer', '--add-label', '-b', '-t', '--remove-label', '--attach', '-m', '--body', '--remove-project', '--title', '--body-file'},
        {'--remove-milestone'}),
    ('pr', 'comment'): (
        {'-F', '--body', '-b', '--body-file', '--attach'},
        {'--delete-last', '--create-if-none', '--yes', '--editor', '-e', '-w', '--web', '--edit-last'}),
    ('pr', 'review'): (
        {'-F', '--body', '--body-file', '-b'},
        {'-a', '--request-changes', '-c', '--approve', '-r', '--comment'}),
    ('pr', 'merge'): (
        {'--subject', '--match-head-commit', '--body', '-A', '-F', '--author-email', '-b', '-t', '--body-file'},
        {'-m', '--auto', '--admin', '-d', '--rebase', '--squash', '--disable-auto', '-r', '--merge', '--delete-branch', '-s'}),
    ('pr', 'close'): (
        {'-c', '--comment'},
        {'--delete-branch', '-d'}),
    ('pr', 'reopen'): (
        {'-c', '--comment'},
        set()),
}

# git global options whose value can be the next word.
GIT_VALUE_OPTS = {"-C", "-c", "--namespace", "--super-prefix", "--config-env",
                  "--attr-source", "--git-dir", "--work-tree"}
URL_REPO = re.compile(
    r"^(?:[a-z+]+://(?:[^@/]+@)?[^/]+/|[^@/\s]+@[^:/\s]+:)([\w.-]+/[\w.-]+?)(?:\.git)?(?:/.*)?$",
    re.I)
HEREDOC = re.compile(
    r"(?<!<)<<(?!<)-?\s*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([\w.-]+))")
OPERATORS = re.compile(r"&&|\|\||;;|\|&|<<<|<<-|<<|>>|>&|<&|&>|>\||.", re.S)


class Unknown(Exception):
    """A publish whose directory the walk knows it cannot resolve."""


def remotes(d):
    """Repos named by the remotes of directory d; empty if there are none."""
    try:
        out = subprocess.run(["git", "remote", "-v"], cwd=d, capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return set()
    repos = set()
    for line in out.splitlines():
        m = re.search(r"[:/]([\w.-]+/[\w.-]+?)(?:\.git)?\s", line + " ")
        if m:
            repos.add(m.group(1).lower())
    return repos


def base_repos(cmd, cwd):
    m = re.search(r"--repo\s+([\w.-]+/[\w.-]+)", cmd)
    if m:
        return {m.group(1).lower()}
    return remotes(cwd)


def strip_heredocs(cmd):
    """Drop heredoc bodies. A `<<` with no terminator line is left alone."""
    lines = cmd.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in HEREDOC.finditer(line):
            delim = m.group(1) or m.group(2) or m.group(3)
            for j in range(i, len(lines)):
                if lines[j].lstrip("\t") == delim:
                    i = j + 1
                    break
    return "\n".join(out)


def strip_comments(cmd):
    """Drop text from an unquoted `#` that starts a word to the end of its
    line."""
    out, quote, i = [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if c == "\\" and quote != "'" and i + 1 < len(cmd):
            out.append(cmd[i:i + 2])
            i += 2
            continue
        if quote:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "#" and (i == 0 or cmd[i - 1] in " \t\n;&|()"):
            j = cmd.find("\n", i)
            i = len(cmd) if j < 0 else j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def words(cmd):
    """Shell words of cmd, with newlines as `;`. Raises ValueError."""
    # An odd run of backslashes before a newline continues the line; an even
    # run is escaped backslashes, and the newline ends the command.
    text = re.sub(r"(?<!\\)((?:\\\\)*)\\\n", r"\1 ", strip_comments(strip_heredocs(cmd)))
    text = text.replace("\n", " ; ")
    lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""
    out = []
    for t in lex:
        if t and all(c in ";&|()<>" for c in t):
            out.extend(OPERATORS.findall(t))
        else:
            out.append(t)
    return out


def repo_from_url(value):
    m = URL_REPO.match(value)
    return m.group(1).lower() if m else None


def repo_from_flag(value):
    """`[HOST/]OWNER/REPO` or a URL, as gh takes them, to `owner/repo`."""
    url = repo_from_url(value)
    if url:
        return url
    parts = [p for p in value.split("/") if p]
    return "/".join(parts[-2:]).lower() if len(parts) >= 2 else None


def chdir(d, arg):
    if d is None or arg is None or arg == "-" or "$" in arg or "`" in arg:
        return None
    d = os.path.normpath(os.path.join(d, os.path.expanduser(arg)))
    return d if os.path.isdir(d) else None


def gh_publish(args, d):
    """For a gh publish, (repos, explicit); None if it does not publish.

    explicit is true when the repos come from the command's own -R or --repo,
    or from URLs in the selector position (`gh pr comment URL`) of a command
    whose every option is in GH_OPTIONS for its verb.
    """
    named, positional, recognised, i = [], [], True, 0
    vals = flags = None
    while i < len(args):
        a = args[i]
        if a == "--":
            positional += args[i + 1:]
            break
        value = None
        if a in ("-R", "--repo"):
            value = args[i + 1] if i + 1 < len(args) else ""
            i += 1
        elif a.startswith("--repo="):
            value = a[len("--repo="):]
        elif a.startswith("--"):
            name = a.split("=", 1)[0]
            if vals is not None and name in vals:
                if "=" not in a:
                    i += 1
            elif flags is None or name not in flags:
                recognised = False
        elif a.startswith("-") and a != "-":
            # Short options, combined as pflag reads them: `-sdb TEXT` is
            # `-s -d -b TEXT`, and `-bTEXT` or `-b=TEXT` is `-b TEXT`.
            for j in range(1, len(a)):
                o = "-" + a[j]
                if o == "-R" or (vals is not None and o in vals):
                    rest = a[j + 1:]
                    if rest:
                        v = rest[1:] if rest.startswith("=") else rest
                    else:
                        v = args[i + 1] if i + 1 < len(args) else ""
                        i += 1
                    if o == "-R":
                        value = v
                    break
                if flags is None or o not in flags:
                    recognised = False
                    break
        else:
            positional.append(a)
            if len(positional) == 2:
                vals, flags = GH_OPTIONS.get(tuple(positional), (None, None))
                if vals is None:
                    return None
        if value is not None:
            r = repo_from_flag(value)
            if r is None:
                return set(), False
            named.append(r)
        i += 1
    if vals is None:
        return None
    # Selector URLs (`gh pr comment URL`, several for `gh issue edit`) name
    # the repo, and gh uses them over -R. `create` takes no selector.
    selectors = set()
    if positional[1] != "create":
        selectors = {r for r in map(repo_from_url, positional[2:]) if r}
    if named:
        return set(named) | selectors, True
    if selectors and recognised:
        return selectors, True
    if d is None:
        raise Unknown(d)
    return remotes(d) | selectors, False


def git_publish(args, d):
    """For a git commit or push, the repos it reaches; None otherwise."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a.startswith(("--git-dir", "--work-tree")):
            d = None
        if a == "-C" and i + 1 < len(args):
            d = chdir(d, args[i + 1])
        if a in GIT_VALUE_OPTS:
            i += 1
        i += 1
    if i >= len(args) or args[i] not in ("commit", "push"):
        return None
    if d is None:
        raise Unknown(d)
    repos = remotes(d)
    if args[i] == "push":
        repos |= {r for r in (repo_from_url(a) for a in args[i + 1:]) if r}
    return repos


def walk(cmd, cwd):
    """(repos, gh_explicit, publishes, unknown, others) for one line.

    gh_explicit counts gh publishes resolved from their own flag or URL;
    publishes counts every gh and git publish found; unknown is set when a
    publish runs in a directory the walk cannot resolve (`cd "$W"`, `popd`,
    `git --git-dir`, `GIT_DIR=` before git); others counts simple commands
    that are not gh publishes resolved from their own flag or URL (a line
    that cannot be split counts as one).
    """
    try:
        toks = words(cmd)
    except ValueError:
        return set(), 0, 0, False, 1
    repos, gh_explicit, publishes, unknown, others = set(), 0, 0, False, 0
    stack, d, i = [], cwd, 0
    while i < len(toks):
        if toks[i] == "(":
            stack.append(d)
            i += 1
            continue
        if toks[i] == ")":
            d = stack.pop() if stack else None
            i += 1
            continue
        j = i
        while j < len(toks) and toks[j] not in SEPARATORS | {"(", ")"}:
            j += 1
        simple, i = toks[i:j], j + (j < len(toks) and toks[j] in SEPARATORS)
        git_env, after_env = False, False
        while simple and (simple[0] in PREFIXES or re.match(r"^\w+=", simple[0])
                          or (after_env and simple[0].startswith("-"))):
            git_env = git_env or simple[0].split("=")[0] in GIT_DIR_VARS
            after_env = after_env or simple[0] == "env"
            simple = simple[1:]
        if not simple:
            continue
        prog, args = os.path.basename(simple[0]).lower(), simple[1:]
        explicit_before = gh_explicit
        if prog in ("cd", "pushd"):
            # `cd -P DIR`, `cd -- DIR`; a lone `-` is the previous directory.
            args = [a for a in args if a == "-" or not a.startswith("-")]
            if args and args[0] in ("$PWD", "${PWD}", "."):
                pass
            elif args and args[0] == "$(git rev-parse --show-toplevel)":
                pass
            else:
                d = chdir(d, args[0] if args else "~")
        elif prog == "popd":
            d = None
        elif d != cwd and any(os.path.basename(a).lower() in ("gh", "git")
                              for a in args):
            # `env -u X git`, `sudo git`, `xargs git` after a cd: the walk does
            # not parse the wrapper, so it cannot say where git runs.
            unknown = True
        elif prog in ("gh", "git"):
            try:
                if prog == "gh":
                    found = gh_publish(args, d)
                    if found is not None:
                        repos |= found[0]
                        gh_explicit += found[1]
                else:
                    found = git_publish(args, None if git_env else d)
                    if found is not None:
                        repos |= found
            except Unknown:
                found, unknown = True, True
            if found is not None:
                publishes += 1
        if gh_explicit == explicit_before:
            others += 1
    return repos, gh_explicit, publishes, unknown, others


# The strict form. One small shape of line is read by its own parser, on the
# raw command text before any rewriting. It only ever allows, and only for
# Claude Code, whose Bash tool runs bash or zsh: when it reads the line and
# every repo it reaches is on the permit list, those repos are the whole
# answer, so `git -C B commit` and `git -C B push r0 HEAD:x` from a session
# in repo A are checked against B alone. Otherwise (the line is not in the
# strict form, or reaches a repo not on the list) the walk and base above
# decide it. The conditions:
#
# - Syntax: commands joined only by an unquoted `&&`. Each word is built
#   from unquoted characters from STRICT_LITERAL, single-quoted text, and
#   double-quoted text with no `$`, backtick, backslash or `!`. Any other
#   character outside quotes rejects the line: a newline, `;`, `|`, a lone
#   `&`, a redirection, `#`, a brace, a glob, a backslash, a parenthesis or
#   `~`. So does an unquoted `=` at the start of a word, which zsh expands
#   to a program's path. A quoted operator is part of a word, so the word
#   git or gh inside a quoted message does not matter.
# - Each command is exactly `git -C DIR SUBCOMMAND ARGS...`, with at most
#   `--no-pager` beside the one -C. DIR is a literal path, resolved with
#   realpath as git's chdir follows symlinks.
# - SUBCOMMAND is commit, push or one of STRICT_READ_ONLY, which cannot
#   publish, run a program named on its command line, write a file outside
#   the index or change what a path names. No argument may start with `--ou`
#   (`--output` writes a file; git 2.47 refuses its abbreviations, and the
#   prefix match keeps them refused on a git that does not).
# - A commit in DIR reaches every repo DIR's remotes name, and is resolved
#   only when DIR has a remote and every remote URL has a GITHUB_PUSH_URL
#   form.
# - A push is resolved only with options from STRICT_PUSH_FLAGS, when
#   push_remotes(DIR) can read every remote and default push destination,
#   and its destination is absent, one of DIR's remotes, or a
#   GITHUB_PUSH_URL URL (the last only when no url.*.insteadOf or
#   pushInsteadOf rule could rewrite it). An absent destination needs one
#   remote or a remote named origin.
# - DIR's config, in every scope, may set nothing in STRICT_TRANSPORT_CONFIG,
#   and for a push nothing in STRICT_RECURSE_CONFIG.
# - DIR's hooks and its other config are trusted, as the walk trusts the
#   session cwd's; so are the session's environment (GIT_SSH_COMMAND,
#   GIT_SSH, https_proxy) and its ssh config, which the real push reads.

# Characters that stand for themselves outside quotes in bash, and in zsh
# with its default options except `=` at the start of a word (strict_words
# rejects that).
STRICT_LITERAL = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./:@%+=,^-")
STRICT_READ_ONLY = {"add", "status", "log", "diff", "show", "rev-parse"}
# A `git remote -v` line whose name is plain: `NAME<TAB>URL (fetch|push)`.
STRICT_REMOTE_LINE = re.compile(
    r"^([A-Za-z0-9._-]+)\t(\S+) \((?:fetch|push)\)$")
# Config in DIR that changes how a push reaches its host or reads its URL:
# a remote helper (remote.<name>.vcs), an ssh or proxy command, or any http
# setting (a proxy, a resolve override, sslVerify).
STRICT_TRANSPORT_CONFIG = (
    r"^(remote\..*\.(vcs|proxy)|core\.(sshcommand|gitproxy)|http\..*)$")
# Config that makes a push also push submodules, each to its own remote. A
# push can send a branch that is not checked out, whose .gitmodules the work
# tree does not show, so a push needs it unset even when the work tree has no
# .gitmodules.
STRICT_RECURSE_CONFIG = r"^(push\.recursesubmodules|submodule\.recurse)$"
# `git push` options that do not change where it goes and run nothing the
# push would not (`--no-verify` only skips the pre-push hook).
STRICT_PUSH_FLAGS = {
    "-u", "--set-upstream", "-f", "--force", "--force-with-lease",
    "--force-if-includes", "-q", "--quiet", "-v", "--verbose", "-n",
    "--dry-run", "-d", "--delete", "--no-verify", "--atomic", "--porcelain",
    "--tags", "--follow-tags",
}
# The URL forms a strict push may name, all on github.com: https with an
# optional user with no colon, ssh as git (port 22 only), and scp-style git@.
# Any other form (another host, a transport or remote helper, a user with
# `:`, a `?` or `#`) can reach a host other than the one it seems to name.
# ASCII only (re.A): case-insensitive Unicode matching would read `gıthub`
# (dotless i) as github.
GITHUB_PUSH_URL = re.compile(
    r"^(?:https://(?:[\w.-]+@)?github\.com/|ssh://git@github\.com(?::22)?/"
    r"|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.I | re.A)


def push_url_repo(value):
    """The `owner/repo` a URL names when it has a GITHUB_PUSH_URL form; None
    for any other URL."""
    m = GITHUB_PUSH_URL.match(value)
    return m.group(1).lower() if m else None


def git_out(d, *args):
    """Output of `git ARGS` in d; None when it cannot be run or exits with a
    status other than 0 or 1 (`git config` exits 1 for a key that is unset;
    a higher status is an error, whose empty output must not read as unset).
    GIT_CONFIG is dropped from the environment: it replaces the file
    `git config` reads but not the config a push obeys, so with it set these
    lookups would read set config as unset."""
    env = {k: v for k, v in os.environ.items() if k != "GIT_CONFIG"}
    try:
        p = subprocess.run(["git", *args], cwd=d, capture_output=True,
                           text=True, timeout=5, env=env)
    except Exception:
        return None
    return p.stdout if p.returncode in (0, 1) else None


def git_lines(d, *args):
    """Output lines of `git ARGS` in d; None when it cannot be run."""
    out = git_out(d, *args)
    return None if out is None else out.splitlines()


def strict_remotes(d):
    """(names, repos) of d's remotes when d has at least one, every remote
    line has the STRICT_REMOTE_LINE shape, every URL of every remote
    has a GITHUB_PUSH_URL form, and d's config sets nothing in
    STRICT_TRANSPORT_CONFIG; None otherwise. `git remote -v` prints URLs
    after insteadOf and pushInsteadOf rewriting, and push URLs too."""
    lines = git_lines(d, "remote", "-v")
    transport = git_lines(d, "config", "--get-regexp", STRICT_TRANSPORT_CONFIG)
    if not lines or transport is None or transport:
        return None
    names, repos = set(), set()
    for line in lines:
        # A name with a space or tab would shift the URL column.
        m = STRICT_REMOTE_LINE.match(line)
        repo = push_url_repo(m.group(2)) if m else None
        if not repo:
            return None
        names.add(m.group(1))
        repos.add(repo)
    return names, repos


def push_remotes(d):
    """(names, repos) as strict_remotes(d) gives them, when also every
    configured default push destination (remote.pushDefault,
    branch.<name>.remote and .pushRemote) is one of those remotes or `.`, and
    the work tree has no .gitmodules and d's config sets nothing in
    STRICT_RECURSE_CONFIG; None otherwise."""
    found = strict_remotes(d)
    if found is None:
        return None
    # A push from a repository with submodules can push each submodule to
    # its own remote (push.recurseSubmodules, submodule.recurse).
    top = git_lines(d, "rev-parse", "--show-toplevel")
    if not top or os.path.exists(os.path.join(top[0], ".gitmodules")):
        return None
    recurse = git_lines(d, "config", "--get-regexp", STRICT_RECURSE_CONFIG)
    if recurse is None or recurse:
        return None
    # -z ends each entry with NUL and puts a newline between key and value,
    # so a value with a space in it is read whole.
    defaults = git_out(
        d, "config", "-z", "--get-regexp",
        r"^(remote\.pushdefault|branch\..*\.(remote|pushremote))$")
    if defaults is None:
        return None
    for entry in defaults.split("\0"):
        if not entry:
            continue
        value = entry.split("\n", 1)[1] if "\n" in entry else ""
        if value not in found[0] and value != ".":
            return None
    return found


def strict_words(cmd):
    """The commands of cmd as lists of (word, unquoted) when cmd is in the
    strict form's syntax; None otherwise."""
    commands, words, word, unquoted, in_word = [], [], [], True, False
    i, n = 0, len(cmd)

    def end_word():
        nonlocal word, unquoted, in_word
        if in_word:
            words.append(("".join(word), unquoted))
        word, unquoted, in_word = [], True, False

    while i < n:
        c = cmd[i]
        if c in " \t":
            end_word()
            i += 1
        elif c == "&":
            # `&&` only; in `&&&` the third `&` is a lone one.
            if cmd[i:i + 2] != "&&":
                return None
            end_word()
            commands.append(words)
            words = []
            i += 2
        elif c == "'":
            j = cmd.find("'", i + 1)
            if j < 0:
                return None
            word.append(cmd[i + 1:j])
            unquoted, in_word, i = False, True, j + 1
        elif c == '"':
            j = cmd.find('"', i + 1)
            if j < 0 or any(ch in cmd[i + 1:j] for ch in "$`\\!"):
                return None
            word.append(cmd[i + 1:j])
            unquoted, in_word, i = False, True, j + 1
        elif c in STRICT_LITERAL:
            # zsh expands an unquoted word `=name` to the path of name.
            if c == "=" and not in_word:
                return None
            word.append(c)
            in_word, i = True, i + 1
        else:
            return None
    end_word()
    # An empty command (`&& x`, `x &&`, `x && && y`) fails strict_publish.
    commands.append(words)
    return commands


def strict_publish(words, cwd):
    """(publishes, repos) for one strict command: whether it is a commit or
    push, and the repos it reaches (none for a read-only one); None when the
    command is not in the strict form or a repo it can reach cannot be
    named."""
    if not words or words[0] != ("git", True):
        return None
    i, d, pager = 1, None, False
    while i < len(words) and words[i][0].startswith("-"):
        w = words[i][0]
        # `-C ""` leaves git where it is, as realpath(cwd) does. A path that
        # is not a directory fails git_lines, so a publish there is not read.
        if w == "-C" and d is None and i + 1 < len(words):
            d = os.path.realpath(os.path.join(cwd, words[i + 1][0]))
            i += 2
        elif w == "--no-pager" and not pager:
            pager, i = True, i + 1
        else:
            return None
    if d is None or i >= len(words):
        return None
    sub, args = words[i][0], [w for w, _ in words[i + 1:]]
    if any(a.startswith("--ou") for a in args):
        return None
    if sub in STRICT_READ_ONLY:
        return False, set()
    if sub == "commit":
        found = strict_remotes(d)
        return (True, found[1]) if found else None
    if sub != "push":
        return None
    positional = []
    for k, a in enumerate(args):
        if a == "--":
            positional += args[k + 1:]
            break
        if a.startswith("-"):
            if a not in STRICT_PUSH_FLAGS \
                    and not a.startswith("--force-with-lease="):
                return None
        else:
            positional.append(a)
    found = push_remotes(d)
    if found is None:
        return None
    names, repos = found
    if not positional:
        # With no destination configured for the branch, git pushes to the
        # one remote, or else to origin, which a file in .git/remotes or
        # .git/branches can define where `git remote -v` does not show it.
        if len(names) > 1 and "origin" not in names:
            return None
        return True, repos
    if positional[0] in names:
        return True, repos
    url = push_url_repo(positional[0])
    rewrites = git_lines(d, "config", "--get-regexp",
                         r"^url\..*\.(insteadof|pushinsteadof)$")
    if not url or rewrites is None or rewrites:
        return None
    return True, repos | {url}


def strict_repos(cmd, cwd):
    """(publishes, repos) when the raw line cmd is in the strict form and
    every repo its publishes reach can be named; None otherwise."""
    commands = strict_words(cmd)
    if commands is None:
        return None
    publishes, repos = 0, set()
    for words in commands:
        found = strict_publish(words, cwd)
        if found is None:
            return None
        publishes += found[0]
        repos |= found[1]
    return publishes, repos


def target_repos(cmd, cwd, permitted, bash=True):
    """(publishes, repos, unknown) for one Bash command line. bash is false
    for Antigravity, whose shell may not parse the line as bash does, so the
    strict form is not read there."""
    try:
        strict = strict_repos(cmd, cwd) if bash else None
    except Exception:
        # realpath raises on a NUL; the walk and base then decide.
        strict = None
    if strict is not None and strict[1] <= permitted:
        return bool(strict[0]), strict[1], False
    walked, gh_explicit, walk_publishes, walk_unknown, others = walk(cmd, cwd)
    if gh_explicit and not others \
            and not GIT_WORD.search(cmd) \
            and not OTHER_PUBLISHERS.search(cmd) \
            and gh_explicit == len(GH_WORD.findall(cmd)) \
            and not SUBSTITUTION.search(cmd):
        return True, walked, False
    loose = bool(PUBLISHES.search(cmd) or GIT_ANYWHERE.search(cmd)
                 or LOOSE_PUBLISH.search(cmd))
    if not loose and not walk_publishes:
        return False, set(), False
    if not loose:
        return True, walked, walk_unknown or not walked
    # As before the walk: a publish with no repo named and no remotes in the
    # cwd is an unknown repo, whatever the walk found.
    base = base_repos(cmd, cwd)
    return True, base | walked, walk_unknown or not base


def visibility(repo):
    """PUBLIC / PRIVATE / INTERNAL / UNKNOWN, cached.

    Informational only: it sharpens the warning, it does not decide it.
    """
    cache = {}
    if os.path.exists(VIS_CACHE):
        try:
            cache = json.load(open(VIS_CACHE))
        except Exception:
            cache = {}
    if repo in cache:
        return cache[repo]
    try:
        out = subprocess.run(["gh", "repo", "view", repo, "--json", "visibility",
                              "--jq", ".visibility"],
                             capture_output=True, text=True, timeout=8)
        vis = out.stdout.strip().upper() or "PUBLIC"
    except Exception:
        return "UNKNOWN"
    cache[repo] = vis
    try:
        json.dump(cache, open(VIS_CACHE, "w"))
    except Exception:
        pass
    return vis


def body_files(cmd):
    return re.findall(r"(?:--body-file|-F)\s+(\S+)", cmd)


def parse_hook_input(data):
    """Return (is_antigravity, command, cwd) for a Claude Code or Antigravity
    PreToolUse payload; command is None when the tool call is not a shell
    command."""
    if not isinstance(data, dict):
        return False, None, ""
    tc = data.get("toolCall")
    if isinstance(tc, dict):
        if tc.get("name") != "run_command":
            return True, None, ""
        args = tc.get("args")
        cmd = args.get("CommandLine", "") if isinstance(args, dict) else ""
        if not isinstance(cmd, str):
            cmd = ""
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
        if not cwd:
            ws = data.get("workspacePaths")
            if isinstance(ws, list) and ws and isinstance(ws[0], str):
                cwd = ws[0]
        return True, cmd, cwd
    if data.get("tool_name") != "Bash":
        return False, None, ""
    tool_input = data.get("tool_input")
    cmd = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    if not isinstance(cmd, str):
        cmd = ""
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
    return False, cmd, cwd


def allow(is_agy):
    if is_agy:
        print("{}")
    return 0


def main():
    global CONFIG_DIR, TERMS, PERMIT, FALSE_POSITIVES, VIS_CACHE
    is_agy = False
    try:
        data = json.load(sys.stdin)
        is_agy, cmd, raw_cwd = parse_hook_input(data)
    except Exception:
        return allow(is_agy)
    try:
        if not cmd or not (GH_WORD.search(cmd) or GIT_ANYWHERE.search(cmd)):
            return allow(is_agy)

        CONFIG_DIR = resolve_config_dir(is_agy)
        TERMS = os.path.join(CONFIG_DIR, "confidential-terms.txt")
        PERMIT = os.path.join(CONFIG_DIR, "confidential-detail-repos.txt")
        FALSE_POSITIVES = os.path.join(CONFIG_DIR, "confidential-false-positives.txt")
        VIS_CACHE = os.path.join(CONFIG_DIR, ".repo-visibility-cache")

        terms = load(TERMS)
        if not terms:
            return allow(is_agy)

        cwd = os.path.join(os.getcwd(), raw_cwd)
        permitted = {r.lower() for r in load(PERMIT)}
        publishes, repos, unknown = target_repos(
            cmd, cwd, permitted, not is_agy)
        if not publishes:
            return allow(is_agy)
        external = sorted(r for r in repos if r not in permitted)
        if not external and not unknown:
            return allow(is_agy)

        haystack = cmd
        for f in body_files(cmd):
            try:
                haystack += "\n" + open(os.path.join(cwd, f), errors="replace").read()
            except Exception:
                pass

        fp_spans = false_positive_spans(haystack, load(FALSE_POSITIVES))
        patterns = [entry_pattern(t) for t in terms]
        hits = sorted({text for text, pat in patterns
                       if pat and hit_outside(pat, haystack, fp_spans)})
        if not hits:
            return allow(is_agy)

        labelled = ", ".join([f"{r} [{visibility(r)}]" for r in external]
                             + (["an unknown repo"] if unknown else []))
        msg = (
            f"BLOCKED: confidential term(s) {', '.join(hits)} in a command that "
            f"publishes to {labelled}.\n"
            f"Engagement detail is permitted only in repos we have named. Describe "
            f"the workload generically instead (e.g. 'a cache workload', 'a storage "
            f"characterisation run'). Instance types, block sizes, rates and "
            f"latencies are fine.\n"
            f"If engagement detail belongs there, add the repo to {PERMIT}."
        )
        if is_agy:
            print(json.dumps({"decision": "deny", "reason": msg}))
            return 0
        print(msg, file=sys.stderr)
        return 2
    except Exception:
        return allow(is_agy)


sys.exit(main())
