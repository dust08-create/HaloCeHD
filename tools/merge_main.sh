#!/usr/bin/env bash
# merge_main.sh [REF] - merge REF (default origin/main) into the checked-out branch and leave the generated code map
# green (#217). .gitattributes makes docs/codemap's generated files merge without conflict (merge=union); this then
# regenerates them from the merged tree (`gate --fix-codemap`: five builds, rewrites sizes.tsv, hooks, cards and
# reports; `codemap --fix-drift`: moved citations) and commits docs/codemap. The verdict is a final `codemap --check`:
# the two fix steps may exit 1 by themselves (citations moved) and are not the verdict. A conflict anywhere else stops
# here for a person (exit 1). Needs the worktree set up by tools/wt_setup.sh and ~/.cargo/bin on PATH.
# GATE_CMD overrides the gate command (default: cargo run of gate/Cargo.toml); the tests use it.
set -euo pipefail
REF=${1-origin/main}
[ -n "$REF" ] || { echo "merge_main: an empty REF (PowerShell / wsl drop empty strings); omit it for origin/main" >&2; exit 2; }
case $REF in -*) echo "merge_main: REF must not start with '-'" >&2; exit 2;; esac
cd "$(git rev-parse --show-toplevel)"
export PATH=$HOME/.cargo/bin:$PATH
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "merge_main: uncommitted changes; commit or stash first" >&2; exit 1; }
case $REF in origin/*) git fetch -q origin "${REF#origin/}";; esac
git merge --no-edit "$REF" || { echo "merge_main: conflicts outside the generated code map files; resolve and commit, then rerun" >&2; exit 1; }
gate() { if [ -n "${GATE_CMD:-}" ]; then $GATE_CMD "$@"; else cargo run --release -q -p gate --manifest-path gate/Cargo.toml -- "$@"; fi; }
if gate codemap --check >/dev/null 2>&1; then echo "merge_main: code map still current after the merge"; exit 0; fi
# sort descriptions.tsv and drop its exact duplicate rows first (#552): a union merge of an old-order branch leaves both
# copies, and --fix-codemap's regeneration cannot read a file with duplicate ids
gate codemap --fix-drift >/dev/null 2>&1 || true
gate --fix-codemap || echo "merge_main: gate --fix-codemap exited non-zero (normal when citations moved); the final check decides"
gate codemap --fix-drift || true
git add docs/codemap
if gate codemap --check; then
  git diff --cached --quiet || git commit -q -m "Regenerate code map after merging $REF"
  echo "merge_main: merged $REF and regenerated the code map"
  exit 0
fi
echo "merge_main: the code map still fails after regeneration (output above). The merge is committed; docs/codemap changes are staged." >&2
echo "merge_main: fix what the check names (descriptions.tsv, citations), then: gate codemap --fix-drift; git add docs/codemap; git commit" >&2
exit 1
