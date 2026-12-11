#!/bin/bash
# Record that a head commit was reviewed with a verdict of merge, or waived
# with the user's agreement, so the merge gate lets
# `gh pr merge <n> --repo <owner/repo> --match-head-commit <sha>` through.
#
#   record-review.sh <owner/repo> <head-sha> merge "<summary>"
#   record-review.sh <owner/repo> <head-sha> --waive "<reason>"
#   record-review.sh <owner/repo> <head-sha> --retract "<reason>"
#
# <head-sha> is the full SHA the reviewer read, not a PR number: the PR's head
# can move between the review and the record. Record only after every finding
# has a disposition and none that blocks the merge is open; a review whose
# verdict is "fix first" is not recorded. --retract withdraws a record written
# in error, and every other record of the same tree, so no commit with that
# tree is covered until a review is recorded again.
#
# The script refuses a SHA that is neither in a local checkout with
# <owner/repo> as a remote nor found by `gh api repos/<owner/repo>/commits/<sha>`,
# and reads the commit's tree from whichever finds it. A record covers its
# commit and any other commit with the same tree (an empty commit pushed to
# rerun CI, for example); hooks/review_gate.py compares trees.
#
# The record is a file, $CS_REVIEW_DIR/<owner>/<repo>/<sha> (default
# ~/.claude/cs-reviews), one line per entry: the time, the verdict (reviewed,
# waived or retracted), tree=<tree sha>, and the summary. The last line is the
# one that counts. It is per machine.
set -euo pipefail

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

# The commit's tree, from a checkout of this repository if the commit is
# there, else from GitHub. A remote URL ends in /<owner>/<repo>(.git) or
# :<owner>/<repo>(.git).
tree=
if git rev-parse --git-dir >/dev/null 2>&1 &&
    git remote -v 2>/dev/null | awk '{print tolower($2)}' |
        grep -E "[/:]${lower//./\\.}(\\.git)?/?$" >/dev/null; then
    tree=$(git rev-parse --verify -q "$SHA^{tree}" 2>/dev/null || true)
fi
if [[ -z $tree ]]; then
    tree=$(gh api "repos/$REPO/commits/$SHA" --jq .commit.tree.sha 2>/dev/null || true)
fi
[[ $tree =~ ^[0-9a-f]{40}$ ]] || {
    echo "error: $SHA is not a commit in $REPO (not in a checkout here with $REPO as a remote, and gh api did not find it)" >&2
    exit 2
}

mkdir -p "$dir"
printf '%s %s tree=%s %s\n' "$now" "$KIND" "$tree" "$*" >> "$dir/$SHA"
echo "recorded: $REPO $SHA $KIND (tree $tree)"
