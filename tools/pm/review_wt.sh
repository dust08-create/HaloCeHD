#!/bin/sh
# review_wt.sh NAME REF - make the reviewer's OWN worktree at REF's exact sha (task 175; 11-17: a reviewer detached the PM main
# checkout) and print the line to paste into the reviewer prompt. Reviewers never run git in any other directory.
set -e
if [ "$#" -ne 2 ]; then echo "usage: review_wt.sh NAME REF" >&2; exit 2; fi
[ -n "$1" ] && [ -n "$2" ] || { echo "review_wt: an empty NAME or REF" >&2; exit 2; }
R=$(git -C "$(dirname "$0")/../.." rev-parse --show-toplevel); N=$1; S=$(git -C "$R" rev-parse "$2^{commit}")
B=$(git -C "$R" merge-base main "$S")
if [ "$S" = "$B" ]; then
    echo "refusing empty review: REF '$2' ($S) equals its merge-base with main; it has no changes to review (stale or already merged ref)" >&2
    exit 2
fi
D=/home/claude/rv_$N; [ -d "$D" ] && git -C "$R" worktree remove --force "$D"
git -C "$R" worktree add -q --detach "$D" "$S"
echo "REVIEW CHECKOUT: $D (detached at $S, base = $(echo "$B" | cut -c1-10)). Read and run git ONLY inside $D (git -C $D ...); never checkout / switch / commit anywhere."
