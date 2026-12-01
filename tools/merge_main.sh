#!/usr/bin/env bash
# merge_main.sh [REF] - merge REF (default origin/main) into the checked-out branch and leave the generated code map
# green (#217). .gitattributes makes docs/codemap's generated files merge without conflict (merge=union); this then
# regenerates them from the merged tree (`gate --fix-codemap`: five builds, rewrites sizes.tsv, hooks, cards and
# reports) and commits docs/codemap. A conflict anywhere else stops here for a person (exit 1).
# Needs the worktree set up by tools/wt_setup.sh (base/defaultHaloCE.xbe) and ~/.cargo/bin on PATH.
set -euo pipefail
REF=${1:-origin/main}
cd "$(git rev-parse --show-toplevel)"
export PATH=$HOME/.cargo/bin:$PATH
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "merge_main: uncommitted changes; commit or stash first" >&2; exit 1; }
case $REF in origin/*) git fetch -q origin "${REF#origin/}";; esac
git merge --no-edit "$REF" || { echo "merge_main: conflicts outside the generated code map files; resolve and commit, then rerun" >&2; exit 1; }
gate() { cargo run --release -q -p gate --manifest-path gate/Cargo.toml -- "$@"; }
if gate codemap --check >/dev/null 2>&1; then echo "merge_main: code map still current after the merge"; exit 0; fi
gate --fix-codemap
gate codemap --fix-drift || { echo "merge_main: code map still failing after regeneration; see above" >&2; exit 1; }
git add docs/codemap
git diff --cached --quiet || git commit -q -m "Regenerate code map after merging $REF" -m "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
echo "merge_main: merged $REF and regenerated the code map"
