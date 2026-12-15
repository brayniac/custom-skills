#!/usr/bin/env python3
"""Refuse a PR merge unless the merge is pinned to a reviewed head commit.

PreToolUse hook on Bash (Claude Code) or run_command (Antigravity). A merge
passes only in this form:

    gh pr merge <number-or-url> --repo <owner/repo> --match-head-commit <sha> ...

and only when a record in ~/.claude/cs-reviews/<owner>/<repo>/ (CS_REVIEW_DIR
overrides the root) covers <sha>. record-review.sh in skills/review/references
writes a record after a review whose verdict was merge, or as a waiver the user
agreed to; the record's last line holds the verdict and the commit's tree. A
record covers its own commit and any commit with the same tree, such as an empty
commit pushed to rerun CI; the gate reads <sha>'s tree with git in the hook's
working directory, with replace refs off and GIT_NO_LAZY_FETCH set, so git does
not fetch a missing commit in a partial clone (a git too old to know that
variable may still fetch, within the 5 second timeout). A record whose last line
is not `reviewed` or `waived` (a retraction) covers nothing, and a record that
names a PR (`pr=<n>`) covers only a merge that names that PR by number (`7`,
`#7`, `007`) or URL, not one by branch name.
`--match-head-commit` makes GitHub refuse the merge if the head moved after the
review.

The command is parsed the way the shell would split it, for the forms below.
Line continuations are joined; `#` comments (a `#` at the start of a word,
outside quotes) are dropped; the rest is split at `;`, `&`, `|`, parentheses,
redirections and newlines, with quotes and backslashes removed. In each simple
command, leading `VAR=value` assignments and the keywords `if then else elif do
while until ! { } time` are skipped; after a wrapper (`command`, `exec`, `env`,
`nohup`, `nice`, `sudo`) any later `gh` word is the command, and after a runner
(`xargs`, `timeout`, `stdbuf`, `watch`, `find`) every later `gh` or `ssh` word
is checked as one. Then:

- `gh` (by basename), or a word that is a variable or a `$( )`/backtick
  substitution (`$GH`, `$(which gh)`), followed by `pr merge`: a merge, checked
  as above. `--repo` and `GH_REPO`, `-R` in any short-flag cluster and a
  `HOST/OWNER/REPO` value are read; a PR URL names its own repository, and one
  that disagrees with `--repo` is refused.
- `gh api` touching a pull's merge endpoint, a repository's `merges` endpoint,
  or the `mergePullRequest`, `enablePullRequestAutoMerge` or
  `enqueuePullRequest` mutations: refused, with the pinned form to use.
- a shell (`bash`, `sh`, `zsh`, `dash`, `ksh`) with `-c` among its options, or
  `eval`: its script is checked the same way, as is a here-string or a heredoc
  a shell or `ssh` reads. A shell reading a pipe, in a command that mentions a
  merge, is refused; a heredoc's body counts as mentioning one unless its own
  command writes it to a file, so a heredoc that mentions a merge and an
  unrelated `| sh` in one call are refused together (split the call).

`$( )` and backtick substitutions outside single quotes are checked too, also
inside a heredoc with an unquoted delimiter; other heredoc bodies and
single-quoted text are text. Nesting deeper than four levels around a merge is
refused. The command `ssh` runs on another host is checked, with ssh's options
before or after the host. `--auto` is refused; `--disable-auto` and `--help`
pass. Not seen: a gh alias, gh run from another language (`python3 -c
"subprocess.run(['gh', ...])"`), a heredoc read by `ssh` behind a runner
(`timeout 30 ssh host <<EOF`), and a branch merged locally and pushed to the
base (`git merge` then `git push origin main`), which is not a PR merge. This is
a backstop for an agent forgetting the review, not a sandbox.

Blocks with exit 2 and the reason on stderr for Claude Code, or exit 0 with
`{"decision": "deny", "reason": "..."}` on stdout for Antigravity. A command
that mentions a merge and does not tokenise (unbalanced quotes) is refused. An
internal error in this script lets the command through, so a bug here cannot
stop all work.
"""
import json
import os
import re
import shlex
import subprocess
import sys

ROOT = os.environ.get("CS_REVIEW_DIR") or os.path.expanduser("~/.claude/cs-reviews")
PLUGIN = (
    os.environ.get("CLAUDE_PLUGIN_ROOT")
    or os.environ.get("PLUGIN_ROOT")
    or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
RECORD = '"' + os.path.join(PLUGIN, "skills", "review", "references", "record-review.sh") + '"'
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
WRAPPERS = {"command", "exec", "env", "nohup", "time", "nice", "sudo"}
SEPARATORS = set(";&|()<>\n")
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time"}
RUNNERS = WRAPPERS | {"xargs", "timeout", "stdbuf", "watch", "find"}
SSH_VALUED = set("BbcDEeFIiJLlmOoPpQRSWw")  # ssh options that take a value
SHA = re.compile(r"^[0-9a-f]{40}$")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Groups: an escaping backslash, a quote, the delimiter, the rest of the
# operator's line, the body. Either a backslash or a quote makes the body literal.
HEREDOC = re.compile(r"<<-?[ \t]*(\\?)(['\"]?)([A-Za-z_][A-Za-z0-9_-]*)\2([^\n]*)\n(.*?)\n[ \t]*\3[ \t]*(?=\n|$)", re.S)
SUBST = re.compile(r"`([^`]*)`|\$\(((?:[^()]|\([^()]*\))*)\)")
API_MERGE = re.compile(r"pulls/[^/\s]+/merge\b|repos/[^/\s]+/[^/\s]+/merges\b|"
                       r"mergepullrequest|enablepullrequestautomerge|enqueuepullrequest", re.I)
PLACEHOLDER = "__cs_subst__"
COVERING = {"reviewed", "waived"}
CWD = None  # the hook's working directory, set by main()
FORM = ("gh pr merge <number> --repo <owner/repo> --match-head-commit <reviewed-sha> "
        "--squash (or the repo's merge style)")


class Refuse(Exception):
    pass


def mentions_merge(text):
    # As the shell will read the words: `m\erge` and `"merge"` are merge.
    low = re.sub(r"[\\'\"]", "", text).lower()
    return "merge" in low or "enqueuepullrequest" in low


def substitutions(text):
    """SUBST matches in text, ignoring escaped characters: outside backticks,
    `\\`` and `\\$(` are literal to the shell. The masking keeps offsets, so
    spans index `text`."""
    return SUBST.finditer(re.sub(r"\\[\\`$]", "__", text))


def unescape_backticks(inner):
    """Inside backticks bash removes one level of backslash escaping from a
    backslash, a backtick or a dollar sign before running the text, so an
    escaped backtick there starts a real substitution."""
    return re.sub(r"\\([\\`$])", r"\1", inner)


def single_quoted_spans(cmd):
    """(start, end) of each single-quoted string, read the way the shell reads
    quotes: a `'` inside double quotes or after a backslash does not open one."""
    spans, i, q, start = [], 0, None, 0
    while i < len(cmd):
        c = cmd[i]
        if q == "'":
            if c == "'":
                spans.append((start, i + 1)); q = None
        elif c == "\\":
            i += 2; continue
        elif q == '"':
            if c == '"':
                q = None
        elif c == "'":
            q, start = "'", i
        elif c == '"':
            q = '"'
        i += 1
    if q == "'":
        spans.append((start, len(cmd)))
    return spans


def strip_comments(cmd):
    """Drop `#` comments as the shell does: a `#` at the start of a word,
    outside quotes, to the end of the line."""
    out, i, q, prev = [], 0, None, "\n"
    while i < len(cmd):
        c = cmd[i]
        if q == "'":
            q = None if c == "'" else q
        elif c == "\\":
            out.append(cmd[i:i + 2]); prev = "x"; i += 2; continue
        elif q == '"':
            q = None if c == '"' else q
        elif c in "'\"":
            q = c
        elif c == "#" and prev in " \t\n;&|()":
            j = cmd.find("\n", i)
            i = len(cmd) if j < 0 else j
            continue
        out.append(c); prev = c; i += 1
    return "".join(out)


def simple_commands(cmd):
    """[(operator_before, words)], split where the shell splits commands."""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|()<>\n")
    lex.whitespace = " \t\r"
    lex.whitespace_split = True
    lex.commenters = ""
    out, cur, op = [], [], ""
    for tok in lex:
        if tok and set(tok) <= SEPARATORS:
            if cur:
                out.append((op, cur))
            cur, op = [], tok.strip()
        else:
            cur.append(tok)
    if cur:
        out.append((op, cur))
    return out


def command_word(words):
    """(index of the command word, env assignments) after assignments and wrappers."""
    env, i = {}, 0
    while i < len(words):
        w = words[i]
        if ASSIGN.match(w):
            k, v = w.split("=", 1)
            env[k] = v
        elif w in KEYWORDS:
            pass
        elif w in WRAPPERS:
            # A wrapper's options can take values (`sudo -u x`, `nice -n 10`);
            # the command it runs is gh if any later word is.
            later = [j for j in range(i + 1, len(words)) if os.path.basename(words[j]) == "gh"]
            if later:
                return later[0], env
        elif w.startswith("-") and i > 0 and words[i - 1] in WRAPPERS:
            pass
        else:
            return i, env
        i += 1
    return None, env


def norm_repo(r):
    parts = [p for p in (r or "").strip("/").split("/") if p]
    return "/".join(parts[-2:]).lower() if len(parts) >= 2 else None


def short_flags(word, nxt, wanted):
    """Value of a short flag in `wanted` inside a cluster like -dR (value next) or -Rx/y."""
    for k, ch in enumerate(word[1:], 1):
        if ch in wanted:
            rest = word[k + 1:]
            return ch, (rest if rest else nxt), (0 if rest else 1)
    return None, None, 0


def check_gh(args, env):
    """args: the words after the gh command word."""
    repo = env.get("GH_REPO")
    i, pos = 0, []
    while i < len(args):
        w = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else None
        if w in ("-R", "--repo"):
            repo = nxt; i += 2; continue
        if w.startswith("--repo="):
            repo = w.split("=", 1)[1]
        elif w.startswith("-R") and len(w) > 2:
            repo = w[2:]
        elif not w.startswith("-"):
            pos.append(i)
            if len(pos) == 2:
                break
        i += 1
    if not pos:
        return
    first = args[pos[0]]
    if first == "api":
        if any(API_MERGE.search(x) for x in args[pos[0] + 1:]):
            raise Refuse(f"merging through `gh api` bypasses the review gate's pin. Use: {FORM}")
        return
    if first != "pr" or len(pos) < 2 or args[pos[1]] != "merge":
        return
    check_pr_merge(args[pos[1] + 1:], repo)


def check_pr_merge(args, repo):
    sel = sha = None
    auto = disable = helpw = False
    i = 0
    while i < len(args):
        w = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else None
        if w in ("-R", "--repo"):
            repo = nxt; i += 2; continue
        if w.startswith("--repo="):
            repo = w.split("=", 1)[1]
        elif w == "--match-head-commit":
            sha = nxt; i += 2; continue
        elif w.startswith("--match-head-commit="):
            sha = w.split("=", 1)[1]
        elif w == "--auto":
            auto = True
        elif w == "--disable-auto":
            disable = True
        elif w in ("-h", "--help"):
            helpw = True
        elif w in ("--body", "--body-file", "--subject", "--author-email"):
            i += 2; continue
        elif w.startswith("--"):
            pass
        elif w.startswith("-") and len(w) > 1:
            ch, val, skip = short_flags(w, nxt, "RbFtA")
            if ch == "R":
                repo = val
            if "h" in w[1:] and ch is None:
                helpw = True
            i += 1 + skip
            continue
        elif sel is None:
            sel = w
        i += 1
    if helpw or disable:
        return
    url = re.match(r"https?://[^/]+/([^/]+/[^/]+)/pull/(\d+)", sel or "")
    if url:
        if repo and norm_repo(repo) != url.group(1).lower():
            raise Refuse(f"the PR URL names {url.group(1)} but --repo names {repo}; gh merges "
                         "the URL's PR. Give one repository.")
        repo = url.group(1)
    repo = norm_repo(repo)
    if auto:
        raise Refuse("`--auto` merges whatever head is current when checks pass, "
                     f"not the reviewed one. Wait for the checks, then run: {FORM}")
    if not sel or not repo or not sha:
        missing = [n for n, v in (("the PR", sel), ("--repo <owner/repo>", repo),
                                  ("--match-head-commit <sha>", sha)) if not v]
        raise Refuse(f"the merge does not name {', '.join(missing)}. The review gate merges "
                     f"only a pinned, reviewed head, with the SHA written out: {FORM}")
    if not SHA.match(sha):
        raise Refuse(f"--match-head-commit {sha} is not a full 40-character SHA written out "
                     "(a variable is not expanded before the gate reads it).")
    # gh reads `7`, `#7` and `007` as PR 7; a branch name names no number here.
    num = re.match(r"^#?0*([1-9][0-9]*)$", sel) or (url and re.match(r"0*([1-9][0-9]*)", url.group(2)))
    pr = num.group(1) if num else None
    if not covered(repo, sha, pr):
        flag = f"--pr {pr} " if pr else ""
        byname = ("" if pr else "This merge names its PR by branch name; a record that names a PR "
                  "covers only a merge naming that PR by number or URL, so name it that way.\n")
        raise Refuse(byname +
            f"{repo} {sha[:12]} has no recorded review, and no recorded commit has its tree. "
            f"The gate reads the tree with git in the working directory; if this is not a "
            f"checkout of {repo}, or the commit is not fetched here, it can match only a record "
            f"of this exact SHA.\n"
            f"Run /cs:review on this head (a fresh agent, the `review` skill); when its verdict "
            f"is merge, the reviewer records the head it read:\n"
            f"  bash {RECORD} {flag}{repo} {sha} merge \"<summary>\"\n"
            f"A commit pushed after the review that changes a file needs its own. For a change "
            f"with nothing to review, and only if the user agrees:\n"
            f"  bash {RECORD} {flag}{repo} {sha} --waive \"<reason>\"")


def last_entry(path):
    """(verdict, tree, pr) from a record's last line; None for a part it lacks."""
    try:
        with open(path) as f:
            lines = [ln.split() for ln in f if ln.strip()]
    except OSError:
        return None, None, None
    if not lines or len(lines[-1]) < 2:
        return None, None, None
    fields = lines[-1]
    tree = fields[2][5:] if len(fields) > 2 and fields[2].startswith("tree=") else None
    pr = fields[3][3:] if tree and len(fields) > 3 and fields[3].startswith("pr=") else None
    return fields[1], tree, pr


def tree_of(sha):
    try:
        # A partial clone would fetch a missing commit, and a replace ref would
        # substitute another commit's tree.
        p = subprocess.run(["git", "--no-replace-objects", "rev-parse", "--verify", "-q",
                            sha + "^{tree}"],
                           cwd=CWD, capture_output=True, text=True, timeout=5,
                           env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"))
    except (OSError, subprocess.SubprocessError):
        return None
    out = p.stdout.strip()
    return out if p.returncode == 0 and SHA.match(out) else None


def covered(repo, sha, pr):
    """A record for sha whose last verdict covers it, or a covering record of
    another commit with the same tree; a record naming a PR covers only that
    PR, and covers nothing when pr (the merged PR's number) is None."""
    d = os.path.join(ROOT, repo)

    def covers(verdict, rec_pr):
        return verdict in COVERING and (rec_pr is None or rec_pr == pr)
    verdict, _, rec_pr = last_entry(os.path.join(d, sha))
    if covers(verdict, rec_pr):
        return True
    tree = tree_of(sha)
    if not tree:
        return False
    try:
        names = os.listdir(d)
    except OSError:
        return False
    for name in names:
        if SHA.match(name) and name != sha:
            v, t, p = last_entry(os.path.join(d, name))
            if covers(v, p) and t == tree:
                return True
    return False


def check_ssh(args, depth):
    """Check the command ssh runs on the remote host: the words after the host.
    OpenSSH reads options before and after the host; a cluster such as `-tp 2222`
    ends at the first letter that takes a value, attached (`-p2222`) or next.
    `--` ends options."""
    host, k, opts = None, 0, True
    while k < len(args):
        w = args[k]
        if opts and w == "--":
            opts = False
        elif opts and w.startswith("-") and len(w) > 1:
            for n, ch in enumerate(w[1:], 1):
                if ch in SSH_VALUED:
                    if n == len(w) - 1:
                        k += 1  # the value is the next word
                    break
        elif host is None:
            host = w
        else:
            check(" ".join(args[k:]), depth + 1)
            return
        k += 1


def check(cmd, depth=0):
    if not mentions_merge(cmd):
        return
    if depth > 4:
        raise Refuse("this command nests shells or substitutions more than four deep around a "
                     "merge. Run the merge as its own plain command.")
    cmd = cmd.replace("\\\n", "")  # a line continuation joins two lines into one command
    hidden_merge = False

    # Heredocs: a body a shell or ssh reads is commands; any other is text, but
    # an unquoted delimiter still runs the body's substitutions.
    def heredoc(m):
        nonlocal hidden_merge
        line_start = cmd.rfind("\n", 0, m.start()) + 1
        try:
            line = simple_commands(strip_comments(cmd[line_start:m.start()]))
        except ValueError:
            line = []
        words = line[-1][1] if line else []
        ci, _ = command_word(words)
        body = m.group(5)
        reader = os.path.basename(words[ci]) if ci is not None else ""
        if reader == "ssh" or (reader in SHELLS and not any(
                re.match(r"^-[A-Za-z]*c[A-Za-z]*$", w) for w in words[ci + 1:])):
            check(body, depth + 1)
        else:
            if not m.group(1) and not m.group(2):
                for sm in substitutions(body):
                    check(unescape_backticks(body[sm.start(1):sm.end(1)]) if sm.group(1) is not None
                          else body[sm.start(2):sm.end(2)], depth + 1)
            # Text counts toward a pipe into a shell unless its command writes
            # it to a file (`cat > NOTES.md <<EOF`); a group (`{ cat <<EOF; } | bash`)
            # pipes it on a later line.
            # Only the heredoc's own command: back to the last separator, on to the next.
            before = re.split(r"[;&|(){}\n]", strip_comments(cmd[line_start:m.start()]))[-1]
            after = re.split(r"[;&|#]", m.group(4))[0]
            if "|" in m.group(4) or not re.search(r"(^|[^<>&0-9])1?>\|?[ \t]*(?!&|/dev/stdout|/dev/fd/1\b)[^ \t]",
                                                  before + after):
                hidden_merge = hidden_merge or mentions_merge(body)
        return m.group(0).split("\n", 1)[0]
    cmd = HEREDOC.sub(heredoc, cmd)
    cmd = strip_comments(cmd)

    # Substitutions outside single quotes are commands: check them, then stand
    # a placeholder in. Inside single quotes they are text.
    quoted = single_quoted_spans(cmd)
    pieces, last = [], 0
    for m in substitutions(cmd):
        if any(a <= m.start() < b for a, b in quoted):
            continue
        check(unescape_backticks(cmd[m.start(1):m.end(1)]) if m.group(1) is not None
              else cmd[m.start(2):m.end(2)], depth + 1)
        pieces.append(cmd[last:m.start()]); pieces.append(PLACEHOLDER); last = m.end()
    cmd = "".join(pieces) + cmd[last:]
    if not mentions_merge(cmd) and not hidden_merge:
        return

    try:
        commands = simple_commands(cmd)
    except ValueError:
        raise Refuse("this command mentions a merge and does not tokenise (unbalanced "
                     "quotes?). Run the merge as its own plain command.")
    prev_shell = False
    for op, words in commands:
        # The tokeniser splits at `<<<`: the words after it are a here-string,
        # which a shell before it runs.
        if op == "<<<" and prev_shell and words:
            check(words[0], depth + 1)
        ci, env = command_word(words)
        prev_shell = ci is not None and os.path.basename(words[ci]) in SHELLS
        if ci is None:
            continue
        cw, rest = words[ci], words[ci + 1:]
        base = os.path.basename(cw)
        if base in SHELLS:
            script = None
            for k, w in enumerate(rest):
                if re.match(r"^-[A-Za-z]*c[A-Za-z]*$", w):
                    script = rest[k + 1] if k + 1 < len(rest) else ""
                    break
                if not w.startswith("-") and not w.startswith("+") and \
                        (k == 0 or rest[k - 1] not in ("-o", "+o", "-O", "+O")):
                    break
            if script is not None:
                check(script, depth + 1)
            elif op in ("|", "|&"):
                raise Refuse("this pipes text into a shell in a command that mentions a "
                             f"merge. Run the merge as its own plain command: {FORM}")
        elif cw == "eval":
            check(" ".join(rest), depth + 1)
        elif base == "ssh":
            check_ssh(rest, depth)
        elif base == "gh" or cw.startswith("$") or cw == PLACEHOLDER:
            check_gh(rest, env)
        elif base in RUNNERS:
            for j, x in enumerate(rest):
                if os.path.basename(x) == "gh":
                    check_gh(rest[j + 1:], env)
                elif os.path.basename(x) == "ssh":
                    check_ssh(rest[j + 1:], depth)


def parse_hook_input(data):
    """Return (is_antigravity, command, cwd) for a Claude Code or Antigravity
    PreToolUse payload; command is None when the tool call is not a shell
    command."""
    if not isinstance(data, dict):
        return False, None, None
    tc = data.get("toolCall")
    if isinstance(tc, dict):
        if tc.get("name") != "run_command":
            return True, None, None
        args = tc.get("args")
        cmd = args.get("CommandLine", "") if isinstance(args, dict) else ""
        if not isinstance(cmd, str):
            cmd = ""
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) and data.get("cwd") else None
        if not cwd:
            ws = data.get("workspacePaths")
            if isinstance(ws, list) and ws and isinstance(ws[0], str) and ws[0]:
                cwd = ws[0]
        return True, cmd, cwd
    if data.get("tool_name") != "Bash":
        return False, None, None
    tool_input = data.get("tool_input")
    cmd = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    if not isinstance(cmd, str):
        cmd = ""
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) and data.get("cwd") else None
    return False, cmd, cwd


def main():
    global CWD
    is_agy = False
    try:
        data = json.load(sys.stdin)
        is_agy, cmd, CWD = parse_hook_input(data)
        if not cmd:
            if is_agy:
                print("{}")
            return 0
    except Exception:
        return 0
    try:
        check(cmd)
    except Refuse as r:
        msg = f"BLOCKED by the review gate: {r}"
        if is_agy:
            print(json.dumps({"decision": "deny", "reason": msg}))
            return 0
        print(msg, file=sys.stderr)
        return 2
    except Exception:
        if is_agy:
            print("{}")
        return 0
    if is_agy:
        print("{}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
