#!/bin/sh
# class: cpu
# PM template: invoke from a frozen merge snapshot; serialize all Ghidra project users.
set -eu
TASK_REPO=${TASK_REPO:-$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)}
TASK_RE_ROOT=${TASK_RE_ROOT:-/opt/h720/re}
TASK_HEADLESS=${TASK_HEADLESS:-/opt/ghidra/current/support/analyzeHeadless}
TASK_GHIDRA_PROJECT=${TASK_GHIDRA_PROJECT:-/opt/h720/ghidra}
TASK_GHIDRA_NAME=${TASK_GHIDRA_NAME:-halo}
TASK_PROGRAM=${TASK_PROGRAM:-defaultHaloCE.xbe}
# Reject invalid authored knowledge before acquiring the project lock.
python3 "$TASK_REPO/tools/re/re.py" --knowledge "$TASK_REPO/re" lint
mkdir -p "$TASK_RE_ROOT"
# mkdir is an atomic lock; a stale lock after a reboot needs PM inspection/removal.
TASK_LOCK="$TASK_RE_ROOT/apply.lock"
mkdir "$TASK_LOCK" || { echo 'RE apply/export already locked' >&2; exit 1; }
trap 'rmdir "$TASK_LOCK"' EXIT
trap 'exit 1' HUP INT TERM
TASK_NEW="$TASK_RE_ROOT/export_new"
TASK_LOG="$TASK_RE_ROOT/apply-export.log"
# Never overwrite an uninspected incomplete export or an arbitrary path/symlink.
if [ -e "$TASK_NEW" ] || [ -L "$TASK_NEW" ]; then
    echo "Inspect/remove stale $TASK_NEW before rerunning" >&2
    exit 1
fi
: > "$TASK_LOG"
run_stage() {
    TASK_STAGE=$1
    shift
    if ! "$TASK_HEADLESS" "$TASK_GHIDRA_PROJECT" "$TASK_GHIDRA_NAME" \
        -process "$TASK_PROGRAM" -noanalysis -scriptPath "$TASK_REPO/tools/re" \
        "$@" > "$TASK_RE_ROOT/stage.log" 2>&1; then
        cat "$TASK_RE_ROOT/stage.log" >> "$TASK_LOG"
        cat "$TASK_RE_ROOT/stage.log" >&2
        return 1
    fi
    cat "$TASK_RE_ROOT/stage.log" >> "$TASK_LOG"
    # Ghidra may return 0 even for a script exception. Require completion too.
    # OK already-applied and ROW_PROBLEM (that row rolled back) are nonfatal;
    # CONFLICT remains reserved for errors that must block names/publication.
    python3 - "$TASK_RE_ROOT/stage.log" "$TASK_STAGE" <<'PY'
from pathlib import Path
import sys
log = Path(sys.argv[1]).read_text(errors='replace')
if 'CONFLICT' in log or sys.argv[2] not in log:
    sys.exit('RE stage incomplete/conflicted; inspect apply-export.log')
PY
}
run_stage 'Knowledge saved:' -postScript GhidraApplyKnowledge.java "$TASK_REPO/re/types.h" "$TASK_REPO/re/jumptables.tsv"
run_stage 'Names saved:' -postScript GhidraApplyNames.java "$TASK_REPO/re/names.tsv"
# Export writes meta.json LAST. Its presence validates completion, not headless's exit code.
"$TASK_HEADLESS" "$TASK_GHIDRA_PROJECT" "$TASK_GHIDRA_NAME" \
    -process "$TASK_PROGRAM" -noanalysis -readOnly -scriptPath "$TASK_REPO/tools/re" \
    -postScript GhidraExport.java "$TASK_NEW" >> "$TASK_LOG" 2>&1
python3 "$TASK_REPO/tools/re/re.py" --export "$TASK_NEW" --knowledge "$TASK_REPO/re" stats >> "$TASK_LOG"
# Stamp the exact knowledge revision into the completed, unpublished generation.
git -C "$TASK_REPO" rev-parse HEAD > "$TASK_NEW/knowledge_commit.txt"
python3 - "$TASK_RE_ROOT" <<'PY'
import ctypes
import os
from pathlib import Path
import sys
root = Path(sys.argv[1])
new, live = root/'export_new', root/'export'
if live.is_symlink():
    raise SystemExit('export must be a directory, not a symlink')
if not live.exists():
    os.replace(new, live)
else:
    # Linux renameat2(RENAME_EXCHANGE): readers always see a complete directory.
    # A two-mv backup dance has a missing-path window and is not atomic.
    libc = ctypes.CDLL(None, use_errno=True)
    exchange = libc.renameat2
    exchange.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    exchange.restype = ctypes.c_int
    if exchange(-100, os.fsencode(new), -100, os.fsencode(live), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    # Old export is kept for PM inspection. Unique name avoids destructive cleanup.
    import time
    os.rename(new, root/('export_previous_'+str(time.time_ns())))
PY
echo "RE apply/export complete: $TASK_RE_ROOT/export (log: $TASK_LOG)"
