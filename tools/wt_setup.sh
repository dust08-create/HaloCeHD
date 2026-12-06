#!/usr/bin/env bash
# wt_setup.sh BRANCH DIR - make a ready-to-build worktree (task 098): new BRANCH from main, or attach BRANCH if it exists;
# then copy the untracked, git-ignored inputs: base/defaultHaloCE.xbe (stock NTSC 1.0, sha-checked), re/maps/* and the main checkout's gate/target (a warm gate build).
# Asset source: $H720_ASSETS (a checkout that has base/ + re/maps/), else the main checkout (git worktree list's first
# entry), else any other worktree that has a stock base/defaultHaloCE.xbe.
# usage: tools/wt_setup.sh task/099-foo /home/claude/w099 [--from REF]   (REF: start point of a NEW branch, default main)
#        tools/wt_setup.sh --remove /home/claude/w099   (#362: remove the worktree: its builds/.snap worktree (~1 GB) and git entry first, then the worktree; the branch stays. --force: uncommitted and untracked work in DIR is DISCARDED)
set -euo pipefail
if [ "${1:-}" = --remove ]; then
  D=${2:?--remove needs DIR}
  git -C "$D" rev-parse --git-dir >/dev/null 2>&1 || { echo "wt_setup: $D is not a worktree" >&2; exit 1; }
  [ "$(git -C "$D" rev-parse --git-dir)" != "$(git -C "$D" rev-parse --git-common-dir)" ] || { echo "wt_setup: $D is the main checkout, not a linked worktree: not removed" >&2; exit 1; }
  if [ -e "$D/builds/.snap" ]; then
    exec 9>>"$D/builds/.snap.lock"   # the lock a running build_all holds (flock -n: never delete a snapshot in use)
    if command -v flock >/dev/null 2>&1; then flock -n 9; else   # Git Bash has no flock (#393): the same lock through tools/sysutil.py
      PY=${H720_PY:-python3}; "$PY" -c "" >/dev/null 2>&1 || PY=python; "$PY" "$(dirname "$0")/sysutil.py" trylock "$D/builds/.snap.lock"; fi || { echo "wt_setup: $D/builds/.snap is in use (a build_all holds builds/.snap.lock); nothing removed, retry when it ends" >&2; exit 1; }
    git -C "$D" worktree remove --force "$D/builds/.snap" 2>/dev/null || true; rm -rf "$D/builds/.snap" "$D/builds/.snap.lock"; git -C "$D" worktree prune; fi
  C=$(git -C "$D" rev-parse --path-format=absolute --git-common-dir)   # run git from the common dir: a worktree cannot remove the directory it runs in
  git --git-dir="$C" worktree remove --force "$D" && echo "wt_setup: removed $D and its builds/.snap"
  exit 0
fi
[ $# -ge 2 ] || { sed -n 2,6p "$0" | sed 's/^# \{0,1\}//'; exit 2; }
BR=$1; DIR=$2; FROM=main
[ -n "$BR" ] && [ -n "$DIR" ] || { echo "wt_setup: an empty BRANCH or DIR (PowerShell / wsl drop empty strings); name them" >&2; exit 2; }
[ "${3:-}" = --from ] && FROM=${4:?--from needs a ref}
REPO=$(git -C "$(dirname "$0")/.." rev-parse --show-toplevel)
STOCK=ed3a8e962351ad6c4b3b620768fb6a0bda658963390252439ea036d5ede3a3ac   # tools/build.py STOCK_SHA
# #328: BRANCH must be a branch name. A 40-hex sha (or anything check-ref-format --branch rejects) used to make a stray branch at main and silently check out main.
if printf '%s' "$BR" | grep -Eq '^[0-9a-fA-F]{40}$' || ! git -C "$REPO" check-ref-format --branch "$BR" >/dev/null 2>&1; then
  echo "wt_setup: '$BR' is not a valid branch name (a commit sha or a malformed name): give a branch like task/123-foo; to inspect a sha use: git worktree add --detach DIR SHA" >&2; exit 2
fi

if [ -e "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
  git -C "$DIR" rev-parse --git-dir >/dev/null 2>&1 || { echo "wt_setup: $DIR exists and is not a worktree" >&2; exit 1; }
  echo "wt_setup: $DIR already a worktree ($(git -C "$DIR" branch --show-current)); refreshing assets only"
elif git -C "$REPO" show-ref --verify -q "refs/heads/$BR"; then
  if git -C "$REPO" worktree add -q "$DIR" "$BR" 2>/dev/null; then echo "wt_setup: attached existing branch $BR at $DIR"
  else  # the branch is checked out in another worktree: git refuses a second checkout of it
    git -C "$REPO" worktree add -q --detach "$DIR" "$BR"
    echo "wt_setup: $BR is checked out in another worktree; $DIR is DETACHED at its tip ($(git -C "$REPO" rev-parse --short "$BR")); commit there, then 'git push origin HEAD:$BR'"
  fi
else
  git -C "$REPO" worktree add -q -b "$BR" "$DIR" "$FROM"; echo "wt_setup: new branch $BR from $FROM ($(git -C "$REPO" rev-parse --short "$FROM")) at $DIR"
fi

ok() { [ -f "$1/base/defaultHaloCE.xbe" ] && [ "$(sha256sum "$1/base/defaultHaloCE.xbe" | cut -d' ' -f1)" = $STOCK ]; }
SRC=""
for c in ${H720_ASSETS:-} $(git -C "$REPO" worktree list --porcelain | sed -n 's/^worktree //p'); do
  [ "$(cd "$c" 2>/dev/null && pwd -P)" = "$(cd "$DIR" && pwd -P)" ] && continue
  if ok "$c"; then SRC=$c; break; fi
done
[ -n "$SRC" ] || { echo "wt_setup: no checkout with a stock base/defaultHaloCE.xbe (set H720_ASSETS)" >&2; exit 1; }
mkdir -p "$DIR/base" "$DIR/re/maps"
cp -p "$SRC/base/defaultHaloCE.xbe" "$DIR/base/"
if [ -d "$SRC/re/maps" ] && [ -n "$(ls -A "$SRC/re/maps")" ]; then cp -rp "$SRC/re/maps/." "$DIR/re/maps/"
else echo "wt_setup: WARNING $SRC/re/maps empty: emu_menu will SKIP" >&2; fi
# #328: seed the gate's build cache from the main checkout so a fresh worktree does not compile the gate (~100 s); a cache that is already there is kept
GT=$(git -C "$REPO" worktree list --porcelain | sed -n '1s/^worktree //p')/gate/target
if [ -d "$GT" ] && [ ! -e "$DIR/gate/target" ] && [ -d "$DIR/gate" ]; then cp -a "$GT" "$DIR/gate/target" && echo "wt_setup: gate/target seeded from $GT"; fi
ok "$DIR" || { echo "wt_setup: base xbe copy failed the stock sha check" >&2; exit 1; }
echo "wt_setup: assets from $SRC: base/defaultHaloCE.xbe (stock sha ok), re/maps/ ($(ls "$DIR/re/maps" | wc -l) files)"
echo "wt_setup: next: cd $DIR && python tools/build_all.py TAG   (python3 on Linux)"
