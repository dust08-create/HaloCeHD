package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestOccCullHizMMXBitExact(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	blk := extractMarkedBlock(t, filepath.Join("src", "occ_cull.c"), "/* HIZ_MMX_BEGIN", "/* HIZ_MMX_END */")
	harness := `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef uint64_t u64;
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define TW 32u
#define TH 19u

` + blk + `

static int ref_all_gt(const u16 *hz, u32 ty0, u32 ty1, u32 tx0, u32 tx1, u32 need) {
    u32 ty, tx;
    for (ty = ty0; ty <= ty1; ty++)
        for (tx = tx0; tx <= tx1; tx++)
            if (hz[ty * TW + tx] <= need) return 0;
    return 1;
}

int main(void) {
    static u16 hz[TH * TW];
    const u16 vals[6] = { 0x0000u, 0x0001u, 0x7FFFu, 0x8000u, 0xFFFEu, 0xFFFFu };
    const u32 widths[9] = { 1u, 2u, 3u, 4u, 5u, 7u, 8u, 15u, 30u };
    u32 seed = 0x12345678u, i, wi, tx0, ty0, ty1, ni, pos;
    for (i = 0; i < TH * TW; i++) {
        seed = seed * 1664525u + 1013904223u;
        hz[i] = (u16)(seed >> 16);
    }
    /* Exhaustive width, unaligned tx0, multi-row, and boundary-value checks */
    for (wi = 0; wi < 9u; wi++) {
        u32 w = widths[wi];
        for (tx0 = 0; tx0 < 4u && tx0 + w <= TW; tx0++) {
            u32 tx1 = tx0 + w - 1u;
            for (ty0 = 0; ty0 < 3u; ty0++) {
                ty1 = ty0 + (wi % 3u);
                for (ni = 0; ni < 6u; ni++) {
                    u32 need = vals[ni];
                    int got = hiz_rect_all_gt(hz, ty0, ty1, tx0, tx1, need);
                    int want = ref_all_gt(hz, ty0, ty1, tx0, tx1, need);
                    if (got != want) {
                        fprintf(stderr, "MISMATCH w=%u tx0=%u ty=%u..%u need=0x%04x got=%d want=%d\n",
                            w, tx0, ty0, ty1, need, got, want);
                        return 1;
                    }
                }
            }
        }
    }
    /* Single-element boundary trip in every lane (0..3) and scalar tail */
    for (wi = 0; wi < 9u; wi++) {
        u32 w = widths[wi];
        for (pos = 0; pos < w; pos++) {
            for (ni = 0; ni < 5u; ni++) {
                u32 need = vals[ni];
                for (i = 0; i < TH * TW; i++) hz[i] = 0xFFFFu;
                hz[2u * TW + 1u + pos] = (u16)need;
                if (hiz_rect_all_gt(hz, 1u, 3u, 1u, 1u + w - 1u, need) != 0) {
                    fprintf(stderr, "MISSED EQUAL w=%u pos=%u need=0x%04x\n", w, pos, need);
                    return 2;
                }
                hz[2u * TW + 1u + pos] = (u16)(need + 1u);
                if (hiz_rect_all_gt(hz, 1u, 3u, 1u, 1u + w - 1u, need) != 1) {
                    fprintf(stderr, "FALSE FAIL w=%u pos=%u need=0x%04x\n", w, pos, need);
                    return 3;
                }
            }
        }
    }
    return 0;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "hiz_mmx_test.c")
	epath := filepath.Join(tmp, "hiz_mmx_test.exe")
	if err := os.WriteFile(cpath, []byte(harness), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-msse", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(epath).CombinedOutput(); err != nil {
		t.Fatalf("hiz_mmx_test failed: %v\n%s", err, out)
	}
}
