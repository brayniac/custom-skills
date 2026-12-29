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


# Which repos a command reaches, in two layers.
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
#
# The walk also replaces the base when it accounts for the whole line (CS-2):
# every simple command is a directory step or a git/gh command it resolved --
# a publish reaching at least one repo that the walk can name in full (see
# git_publish), or a builtin git subcommand in GIT_NO_PUBLISH run in a
# directory the walk resolved, with only GIT_PLAIN_OPTS and no `--output` --
# no command has a variable assignment or env option before it or an output
# redirection other than to /dev/null or a descriptor, no simple command is a
# bare assignment, every `git` and `gh` word in the line belongs to one of
# those commands, no publish ran after a `cd`, `pushd` or `popd` moved the
# directory, and the line has no curl/wget/hub/xh and no command substitution
# other than the `$(cat ...)` forms above. Then the walked repos are the
# whole answer, so `git -C B commit` from cwd A reaches only B. Any other
# command on the line (`| tail`, `&& echo`) keeps the base, and so does the
# word git or gh anywhere else in the line (a message, `~/git/B`). A publish
# after the directory moved keeps it too: `cd B; git push` runs in A when the
# cd fails at run time, where `git -C B push` cannot run anywhere but B.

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
                  "--attr-source", "--git-dir", "--work-tree", "--exec-path"}
# git global options that leave a command resolvable. Any other (-c and
# --config-env above all) can point git at another remote, hooks directory,
# pager or fsmonitor program at run time, so the command is not resolved.
GIT_PLAIN_OPTS = {"-C", "--no-pager", "-P", "-p", "--paginate",
                  "--no-optional-locks", "--literal-pathspecs",
                  "--glob-pathspecs", "--noglob-pathspecs",
                  "--icase-pathspecs", "--no-replace-objects", "--no-advice"}
# Builtin git subcommands that cannot publish. git ignores an alias that
# shadows a builtin, so one of these words after git's global options always
# means the builtin; any other word may be an alias for commit or push. Run in
# a directory the walk resolved, with only GIT_PLAIN_OPTS, no `--output` and
# no output redirection, no entry can run a program named on its command
# line, write a commit or message into the directory's history, or change
# which repository a later push reaches. Absent for those reasons: rebase,
# bisect, grep, fetch and init (they can run a program), merge, pull,
# cherry-pick, revert and stash (they write history), and remote, config and
# apply (they can rewrite a remote).
GIT_NO_PUBLISH = {
    "add", "blame", "branch", "cat-file", "checkout", "clean",
    "describe", "diff", "log", "ls-files", "ls-tree", "mv", "reflog",
    "reset", "restore", "rev-list", "rev-parse", "rm", "shortlog", "show",
    "show-ref", "sparse-checkout", "status", "switch", "worktree",
}
# `git push` options, from git 2.47 builtin/push.c: those that take a value
# (the next word unless written `--opt=value`), and those that take none or
# only an `=value`. --repo is absent: it names the destination, which the
# walk then cannot read, so a push with it is not resolved; so is a push
# with any option not listed (git also accepts abbreviations of long names).
PUSH_VALUE_OPTS = {"--push-option", "--receive-pack", "--exec",
                   "--recurse-submodules"}
PUSH_FLAGS = {
    "--all", "--branches", "--mirror", "--delete", "--tags", "--dry-run",
    "--porcelain", "--force", "--force-with-lease", "--no-force-with-lease",
    "--force-if-includes", "--no-force-if-includes", "--thin", "--no-thin",
    "--set-upstream", "--progress", "--no-progress", "--prune", "--no-prune",
    "--verify", "--no-verify", "--follow-tags", "--no-follow-tags",
    "--signed", "--no-signed", "--atomic", "--no-atomic", "--quiet",
    "--verbose", "--ipv4", "--ipv6", "--no-recurse-submodules",
}
PUSH_SHORT_FLAGS = set("dnfuqv46")
# Output redirections; one to anything but /dev/null or a descriptor can
# write a repository's config or hooks before a later command runs.
REDIRECTS = {">", ">>", ">|", "&>", ">&"}
# The URL forms a resolved push may name, all on github.com: https with an
# optional token-free user, ssh as git (port 22 only), and scp-style git@.
# Any other form (another host, a transport or remote helper, a user with
# `:`, a `?` or `#`) can reach a host other than the one it seems to name.
# ASCII only (re.A): case-insensitive Unicode matching would read `gıthub`
# (dotless i) as github.
GITHUB_PUSH_URL = re.compile(
    r"^(?:https://(?:[\w.-]+@)?github\.com/|ssh://git@github\.com(?::22)?/"
    r"|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?$", re.I | re.A)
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


def git_lines(d, *args):
    """Output lines of `git ARGS` in d; None when it cannot be run."""
    try:
        return subprocess.run(["git", *args], cwd=d, capture_output=True,
                              text=True, timeout=5).stdout.splitlines()
    except Exception:
        return None


def push_remotes(d):
    """The names of d's remotes when every URL of every remote names a repo
    push_url_repo reads, every configured default push destination
    (remote.pushDefault, branch.<name>.remote and .pushRemote) is one of
    them, and the work tree has no .gitmodules; None otherwise, so a push
    there is not resolved."""
    lines = git_lines(d, "remote", "-v")
    if not lines:
        return None
    # A push from a repository with submodules can push each submodule to
    # its own remote (push.recurseSubmodules, submodule.recurse).
    top = git_lines(d, "rev-parse", "--show-toplevel")
    if not top or os.path.exists(os.path.join(top[0], ".gitmodules")):
        return None
    names = set()
    for line in lines:
        parts = line.split()
        if len(parts) < 2 or not push_url_repo(parts[1]):
            return None
        names.add(parts[0])
    defaults = git_lines(
        d, "config", "--get-regexp",
        r"^(remote\.pushdefault|branch\..*\.(remote|pushremote))$")
    if defaults is None:
        return None
    for line in defaults:
        value = line.rsplit(" ", 1)[-1] if " " in line else ""
        if value not in names and value != ".":
            return None
    return names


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


def push_url_repo(value):
    """The `owner/repo` a push URL names when it has one of the
    GITHUB_PUSH_URL forms, as the repos on the permit list are on GitHub;
    None for any other URL."""
    m = GITHUB_PUSH_URL.match(value)
    return m.group(1).lower() if m else None


def repo_from_flag(value):
    """`[HOST/]OWNER/REPO` or a URL, as gh takes them, to `owner/repo`."""
    url = repo_from_url(value)
    if url:
        return url
    parts = [p for p in value.split("/") if p]
    return "/".join(parts[-2:]).lower() if len(parts) >= 2 else None


def chdir(d, arg, physical=False):
    """The directory `cd ARG` (logical, as bash's cd) or `git -C ARG`
    (physical: git follows each symlink, so `B/link/..` is the link target's
    parent) reaches from d; None when the walk cannot tell."""
    if d is None or arg is None or arg == "-" or "$" in arg or "`" in arg:
        return None
    d = os.path.join(d, os.path.expanduser(arg))
    d = os.path.realpath(d) if physical else os.path.normpath(d)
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


def git_globals(args, d):
    """(index of the subcommand, directory, plain) after git's global options.

    The directory follows -C (physically, as git does) and is None after
    --git-dir or --work-tree. plain is false when any option outside
    GIT_PLAIN_OPTS was given.
    """
    i, plain = 0, True
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        if a.startswith(("--git-dir", "--work-tree")):
            d = None
        if a == "-C" and i + 1 < len(args):
            d = chdir(d, args[i + 1], physical=True)
        if a not in GIT_PLAIN_OPTS:
            plain = False
        if a in GIT_VALUE_OPTS:
            i += 1
        i += 1
    return i, d, plain


def push_destination(args, d):
    """For `git push ARGS` in d, (url repos, resolved).

    resolved is true only when the push names no destination or its first
    positional is a remote configured in d, and push_remotes(d) can read
    every remote and default; or when the destination is a URL
    push_url_repo reads. A destination it cannot read
    (`"$URL"`, a path, `host:owner/repo`, any URL not in GITHUB_PUSH_URL),
    --repo, --recurse-submodules other than no or check, or an unlisted
    option leaves the push unresolved.
    """
    positional, i, ok = [], 0, True
    while i < len(args):
        a = args[i]
        if a == "--":
            positional += args[i + 1:]
            break
        if a.startswith("--"):
            name = a.split("=", 1)[0]
            if name in PUSH_VALUE_OPTS:
                if "=" in a:
                    value = a.split("=", 1)[1]
                else:
                    value = args[i + 1] if i + 1 < len(args) else ""
                    i += 1
                # on-demand and only push submodules to their own remotes.
                if name == "--recurse-submodules" \
                        and value not in ("no", "check"):
                    ok = False
            elif name not in PUSH_FLAGS:
                ok = False
        elif a.startswith("-") and a != "-":
            for j in range(1, len(a)):
                if a[j] == "o":
                    i += j + 1 == len(a)
                    break
                if a[j] not in PUSH_SHORT_FLAGS:
                    ok = False
        else:
            positional.append(a)
        i += 1
    urls = {r for r in map(repo_from_url, positional) if r}
    if not ok:
        return urls, False
    names = push_remotes(d)
    if not positional:
        return urls, names is not None
    dest = positional[0]
    if push_url_repo(dest):
        return urls, True
    return urls, names is not None and dest in names


def git_publish(args, d):
    """For a git commit or push, (repos, resolved); None otherwise.

    resolved is true when the walk knows every repo the command can reach:
    only plain global options, and for a push, a destination
    push_destination reads.
    """
    i, d, plain = git_globals(args, d)
    if i >= len(args) or args[i] not in ("commit", "push"):
        return None
    if d is None:
        raise Unknown(d)
    repos, resolved = remotes(d), plain
    if args[i] == "push":
        urls, dest_ok = push_destination(args[i + 1:], d)
        repos |= urls
        resolved = resolved and dest_ok
    return repos, resolved and bool(repos)


def walk(cmd, cwd):
    """(repos, gh_explicit, publishes, unknown, resolved, others) for one line.

    gh_explicit counts gh publishes resolved from their own flag or URL;
    publishes counts every gh and git publish found; unknown is set when a
    publish runs in a directory the walk cannot resolve (`cd "$W"`, `popd`,
    `git --git-dir`, `GIT_DIR=` before git); others counts simple commands
    that are not gh publishes resolved from their own flag or URL (a line
    that cannot be split counts as one). resolved is set when the walk
    accounted for the whole line: every simple command was a directory step
    or a git/gh command it resolved, with no assignment or env option before
    it and no output redirection other than to /dev/null or a descriptor (a
    publish git_publish or gh_publish names every repo of, or a
    GIT_NO_PUBLISH subcommand in a resolved directory with only
    GIT_PLAIN_OPTS and no `--output`), no simple command was a bare
    assignment, every `git` and `gh` word in the line belongs to one of
    those commands, and no publish ran after a `cd`, `pushd` or `popd` moved
    the directory (such a publish runs in the session cwd when the cd fails
    at run time, so the cwd must stay checked).
    """
    try:
        toks = words(cmd)
    except ValueError:
        return set(), 0, 0, False, False, 1
    repos, gh_explicit, publishes, unknown, others = set(), 0, 0, False, 0
    accounted, moved, git_ok, gh_ok = True, False, 0, 0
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
        git_env, after_env, assigned = False, False, False
        while simple and (simple[0] in PREFIXES or re.match(r"^\w+=", simple[0])
                          or (after_env and simple[0].startswith("-"))):
            git_env = git_env or simple[0].split("=")[0] in GIT_DIR_VARS
            # An assignment or env option (`HOME=x`, `GIT_CONFIG_COUNT=1`,
            # `env -C DIR`) can retarget git or gh where the walk cannot see.
            assigned = assigned or re.match(r"^\w+=", simple[0]) \
                or (after_env and simple[0].startswith("-"))
            after_env = after_env or simple[0] == "env"
            simple = simple[1:]
        redirect = any(
            t in REDIRECTS and not (
                k + 1 < len(simple) and (
                    simple[k + 1] == "/dev/null"
                    or (t == ">&" and re.fullmatch(r"\d+|-", simple[k + 1]))))
            for k, t in enumerate(simple))
        if not simple:
            if assigned:
                # `HOME=/x; git push`: the variable may be exported already.
                accounted = False
            continue
        prog, args = os.path.basename(simple[0]).lower(), simple[1:]
        explicit_before, ok = gh_explicit, False
        if prog in ("cd", "pushd"):
            # `cd -P DIR`, `cd -- DIR`; a lone `-` is the previous directory.
            ok = True
            args = [a for a in args if a == "-" or not a.startswith("-")]
            if args and args[0] in ("$PWD", "${PWD}", "."):
                pass
            elif args and args[0] == "$(git rev-parse --show-toplevel)":
                pass
            else:
                d = chdir(d, args[0] if args else "~")
        elif prog == "popd":
            d, ok = None, True
        elif d != cwd and any(os.path.basename(a).lower() in ("gh", "git")
                              for a in args):
            # `env -u X git`, `sudo git`, `xargs git` after a cd: the walk does
            # not parse the wrapper, so it cannot say where git runs.
            unknown = True
        elif prog in ("gh", "git"):
            found = None
            try:
                if prog == "gh":
                    found = gh_publish(args, d)
                    if found is not None:
                        repos |= found[0]
                        gh_explicit += found[1]
                        if found[0]:
                            ok, gh_ok = True, gh_ok + 1
                else:
                    found = git_publish(args, None if git_env else d)
                    if found is not None:
                        repos |= found[0]
                        if found[1]:
                            ok, git_ok = True, git_ok + 1
                    else:
                        i_sub, d_sub, plain = git_globals(args, d)
                        if plain and d_sub is not None and i_sub < len(args) \
                                and args[i_sub] in GIT_NO_PUBLISH \
                                and not any(a.startswith("--ou")
                                            for a in args[i_sub + 1:]):
                            ok, git_ok = True, git_ok + 1
            except Unknown:
                found, unknown = True, True
            if found is not None:
                publishes += 1
                if d != cwd:
                    moved = True
            if assigned:
                ok = False
        if redirect:
            ok = False
        if not ok:
            accounted = False
        if gh_explicit == explicit_before:
            others += 1
    resolved = (accounted and not unknown and not moved
                and git_ok == len(GIT_WORD.findall(cmd))
                and gh_ok == len(GH_WORD.findall(cmd)))
    return repos, gh_explicit, publishes, unknown, resolved, others


def target_repos(cmd, cwd):
    """(publishes, repos, unknown) for one Bash command line."""
    walked, gh_explicit, walk_publishes, walk_unknown, resolved, others = \
        walk(cmd, cwd)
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
    if walk_publishes and resolved \
            and not OTHER_PUBLISHERS.search(cmd) \
            and not SUBSTITUTION.search(cmd):
        # Every publish on the line resolved to a directory or repo, and none
        # ran after the directory moved, so the session cwd's remotes are not
        # reached: `git -C B commit` from cwd A goes only to B (CS-2).
        return True, walked, False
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
        publishes, repos, unknown = target_repos(cmd, cwd)
        if not publishes:
            return allow(is_agy)
        permitted = {r.lower() for r in load(PERMIT)}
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
