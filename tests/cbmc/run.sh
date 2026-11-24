#!/bin/sh
# task 201 D7 verifier trial: CBMC on hal/scis + hal/rt (tests/cbmc/scis_harness.c). cbmc 5.95 in WSL (PM install 11-20).
# usage: sh tests/cbmc/run.sh [extra cbmc flags]   exit 0 = every property VERIFIED within the unwind bound
cd "$(dirname "$0")/../.." || exit 2
command -v cbmc >/dev/null || { echo 'cbmc not installed (WSL only, D7)'; exit 2; }
rc=0
for d in "" "-DTELEM"; do
    echo "== cbmc ${d:-release}"
    # (host LP64 model: --i386-linux needs 32-bit libc headers WSL does not have; the hal code uses fixed-width types only)
    /usr/bin/time -f "   wall %es  max RSS %MkB" cbmc -DSTOCK_MODEL $d -I src \
        tests/cbmc/scis_harness.c src/hal/scis.c src/hal/rt.c \
        --unwind 10 --unwinding-assertions --bounds-check --pointer-check --signed-overflow-check --conversion-check \
        --div-by-zero-check --undefined-shift-check "$@" > /tmp/cbmc_scis.$$ 2>&1
    r=$?
    grep -E 'VERIFICATION|\*\* [0-9]+ of [0-9]+ failed|FAILURE$' /tmp/cbmc_scis.$$ | head -40
    tail -1 /tmp/cbmc_scis.$$
    [ $r -eq 0 ] || rc=1
done
rm -f /tmp/cbmc_scis.$$
exit $rc
