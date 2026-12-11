#!/bin/bash
# Record that a head commit was reviewed with a verdict of merge, or waived
# with the user's agreement, so the merge gate lets
# `gh pr merge <n> --repo <owner/repo> --match-head-commit <sha>` through.
#
#   record-review.sh [--pr <n>] <owner/repo> <head-sha> merge "<summary>"
#   record-review.sh [--pr <n>] <owner/repo> <head-sha> --waive "<reason>"
#   record-review.sh <owner/repo> <head-sha> --retract "<reason>"
#
# The reviewer runs it, for the SHA it read, when its verdict is merge; the
# session that asked for the review runs it only for --waive, with the user's
# agreement, or --retract. A review whose verdict is "fix first" is not
# recorded. --retract withdraws a record written in error, and every other
# record of the same tree, so no commit with that tree is covered until a
# review is recorded again.
#
# <head-sha> is the full SHA, not a PR number: the PR's head can move between
# the review and the record. With --pr, the script reads the PR's head with
# `gh pr view` and refuses unless it is <head-sha> or has the same tree, and
# the record names the PR: the gate then lets it cover only a merge that names
# that PR by number or URL. Give --pr whenever the PR exists. A record without
# it covers a merge of any PR whose head has the same tree.
#
# The script refuses a SHA that is neither in a local checkout with
# <owner/repo> as a remote nor found by `gh api repos/<owner/repo>/commits/<sha>`,
# and reads the commit's tree from whichever finds it. A record covers its
# commit and any other commit with the same tree (an empty commit pushed to
# rerun CI, for example); hooks/review_gate.py compares trees.
#
# The record is a file, $CS_REVIEW_DIR/<owner>/<repo>/<sha> (default
# ~/.claude/cs-reviews), one line per entry: the time, the verdict (reviewed,
# waived or retracted), tree=<tree sha>, pr=<n> when --pr was given, and the
# summary. The last line is the one that counts. It is per machine.
set -euo pipefail

PR=
if [[ ${1:-} == --pr ]]; then
    PR=${2:-}
    [[ $PR =~ ^[1-9][0-9]*$ ]] || { echo "error: --pr takes a pull request number" >&2; exit 2; }
    shift 2
fi
if [[ $# -lt 4 ]]; then
    sed -n '2,9p' "$0" >&2
    exit 2
fi
REPO=$1 SHA=$2 KIND=$3; shift 3
[[ $REPO =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || { echo "error: $REPO is not owner/repo" >&2; exit 2; }
[[ ! $REPO =~ (^|/)\.\.?(/|$) ]] || { echo "error: $REPO is not owner/repo" >&2; exit 2; }
[[ $SHA =~ ^[0-9a-f]{40}$ ]] || { echo "error: $SHA is not a full 40-character commit SHA" >&2; exit 2; }
case $KIND in
    merge) KIND=reviewed ;;
    --waive) KIND=waived ;;
    --retract) KIND=retracted ;;
    *) echo "error: the verdict is 'merge', '--waive' or '--retract'; a review that found blocking problems is not recorded" >&2; exit 2 ;;
esac
[[ -n $* ]] || { echo "error: give a summary (merge) or a reason (--waive, --retract)" >&2; exit 2; }
for w in "$@"; do
    [[ $w != --pr ]] || { echo "error: --pr goes first: record-review.sh --pr <n> <owner/repo> <sha> ..." >&2; exit 2; }
done

lower=$(tr "[:upper:]" "[:lower:]" <<<"$REPO")
dir=${CS_REVIEW_DIR:-$HOME/.claude/cs-reviews}/$lower

now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if [[ $KIND == retracted ]]; then
    [[ -f $dir/$SHA ]] || { echo "error: $REPO $SHA has no record to retract" >&2; exit 2; }
    # The tree from the record's lines, so other records of it are withdrawn too.
    # Fields split as hooks/review_gate.py splits them: the third is tree=<sha>.
    tree=$(awk '$3 ~ /^tree=[0-9a-f]+$/ { t = substr($3, 6) } END { print t }' "$dir/$SHA")
    printf '%s %s %s\n' "$now" retracted "$*" >> "$dir/$SHA"
    echo "retracted: $REPO $SHA"
    [[ -n $tree ]] || exit 0
    for f in "$dir"/*; do
        name=${f##*/}
        [[ $name =~ ^[0-9a-f]{40}$ && $name != "$SHA" && -f $f && -r $f ]] || continue
        last=$(awk 'NF { l = $0 } END { print l }' "$f" 2>/dev/null || true)
        read -r _ verdict field _ <<<"$last" || true
        if [[ ($verdict == reviewed || $verdict == waived) && $field == "tree=$tree" ]]; then
            printf '%s %s %s\n' "$now" retracted "same tree as $SHA: $*" >> "$f"
            echo "retracted: $REPO $name (same tree)"
        fi
    done
    exit 0
fi

# A commit's tree, from a checkout of this repository if the commit is there,
# else from GitHub; empty if neither has it. A remote URL ends in
# /<owner>/<repo>(.git) or :<owner>/<repo>(.git).
local_checkout=
if git rev-parse --git-dir >/dev/null 2>&1 &&
    git remote -v 2>/dev/null | awk '{print tolower($2)}' |
        grep -E "[/:]${lower//./\\.}(\\.git)?/?$" >/dev/null; then
    local_checkout=1
fi
tree_of() {
    local t=
    [[ -n $local_checkout ]] && t=$(git --no-replace-objects rev-parse --verify -q "$1^{tree}" 2>/dev/null || true)
    [[ -n $t ]] || t=$(gh api "repos/$REPO/commits/$1" --jq .commit.tree.sha 2>/dev/null || true)
    [[ $t =~ ^[0-9a-f]{40}$ ]] && echo "$t"
    return 0
}

tree=$(tree_of "$SHA")
[[ -n $tree ]] || {
    echo "error: $SHA is not a commit in $REPO (not in a checkout here with $REPO as a remote, and gh api did not find it)" >&2
    exit 2
}

prfield=
if [[ -n $PR ]]; then
    head=$(gh pr view "$PR" --repo "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null || true)
    [[ $head =~ ^[0-9a-f]{40}$ ]] || { echo "error: could not read the head of $REPO#$PR with gh pr view" >&2; exit 2; }
    if [[ $head != "$SHA" && $(tree_of "$head") != "$tree" ]]; then
        echo "error: $REPO#$PR's head is $head, not $SHA, and its tree differs; review the current head" >&2
        exit 2
    fi
    prfield=" pr=$PR"
fi

mkdir -p "$dir"
printf '%s %s tree=%s%s %s\n' "$now" "$KIND" "$tree" "$prfield" "$*" >> "$dir/$SHA"
echo "recorded: $REPO $SHA $KIND (tree $tree${PR:+, PR #$PR})"
