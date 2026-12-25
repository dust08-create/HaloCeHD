package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestVscDedupContract(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	harness := filepath.Join(dir, "vsc_test.c")
	bin := filepath.Join(dir, "vsc_test.exe")
	src := `#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t  u8;
typedef uint32_t u32;
typedef int32_t  s32;
#define TELEM 1
#include "vsc_dedup.h"

static int fail(const char *msg) { fprintf(stderr, "FAIL: %s\n", msg); return 1; }

int main(void) {
    u32 rows[32], sky[32], bones[32];
    u32 i;
    for (i = 0; i < 32; i++) { rows[i] = 0x3F800000u + i; sky[i] = rows[i]; bones[i] = 0x40000000u + i; }
    sky[8] = sky[12]; sky[9] = sky[13]; sky[10] = sky[14]; sky[11] = sky[15];

    vsc_dedup_invalidate();
    /* 1. Cold upload misses; identical repeat skips */
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("cold miss");
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("identical skip");
    if (g_vsc_skipped != 1) return fail("skip counter 1");

    /* 2. 1-bit diff invalidates & updates; repeat skips again */
    rows[31] ^= 1u;
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("1-bit diff miss");
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("post-diff skip");

    /* 3. late_sky push/pop coherence */
    if (vsc_dedup_check(-96, sky, 8) != 0) return fail("sky push miss");
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("sky pop must not falsely skip");
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("post-pop skip");

    /* 4. Bone-matrix bypass (StartReg -36 = hw 60 >= VSC_SLOTS) */
    if (vsc_dedup_check(-36, bones, 6) != 0) return fail("bone bypass 1");
    if (vsc_dedup_check(-36, bones, 6) != 0) return fail("bone bypass 2");
    /* Existing static shadow still valid after bone bypass */
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("static intact after bones");

    /* 5. Bulk >8 upload invalidates safely and misses */
    if (vsc_dedup_check(-96, rows, 9) != 0) return fail("bulk >8 miss");
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("post-bulk must miss");
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("post-bulk repeat skip");

    /* 6. Boundary overlap (idx 58 + count 4 > 60) invalidates safely */
    if (vsc_dedup_check(-38, rows, 4) != 0) return fail("overlap miss");
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("post-overlap must miss");

    /* 7. Frame/gpu_ctx invalidate */
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("pre-inv skip");
    vsc_dedup_invalidate();
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("post-inv miss");

    /* 8. Runtime TELEM A/B toggle */
    g_vsc_dedup = 0;
    if (vsc_dedup_check(-96, rows, 8) != 0) return fail("toggle off");
    g_vsc_dedup = 1;
    if (vsc_dedup_check(-96, rows, 8) != 1) return fail("toggle on");

    return 0;
}
`
	if err := os.WriteFile(harness, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I"+inc, harness, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("test failed: %v\n%s", err, out)
	}
}
