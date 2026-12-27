package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const texFilterDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t   u8;
typedef int32_t   s32;
typedef uint32_t  u32;
typedef uintptr_t tfl_ptr_t;

s32 g_res_H = 720;

static volatile u32 fake_tss[4][32];
static u32 fake_tex_buf[4][8];
static u32 fake_dirty;
static u32 fake_bound[4];
static volatile u32 fake_dev_lodbias;

#define H7_TFL_HOSTTEST 1
#define TFL_TSS(s)      (fake_tss[(s)])
#define TFL_DEVTEX(s)   ((tfl_ptr_t)(fake_bound[(s)] ? fake_tex_buf[(s)] : NULL))
#define TFL_DIRTY       (fake_dirty)
#define TFL_DEV_LODBIAS (fake_dev_lodbias)

/* Compile REAL production src/gpu_rs.c directly — zero copy-pasted stubs (#1374 adversarial Q3)! */
#include "gpu_rs.c"

static int fails;
static void eq(const char *n, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

int main(void)
{
    u32 s, r;
    u32 mip4[8] = {0, 0, 0, (2u << 4) | (4u << 16), 0};
    u32 mip1[8] = {0, 0, 0, (2u << 4) | (1u << 16), 0};
    u32 cube[8] = {0, 0, 0, (2u << 4) | (4u << 16) | 4u, 0};
    u32 lin[8]  = {0, 0, 0, (2u << 4) | (4u << 16), 128u};

    /* 1. Real tfl_eligible: 2D swizzled non-cube >1 mip only */
    eq("elig_mip4", tfl_eligible((tfl_ptr_t)mip4), 1u);
    eq("elig_mip1", tfl_eligible((tfl_ptr_t)mip1), 0u);
    eq("elig_cube", tfl_eligible((tfl_ptr_t)cube), 0u);
    eq("elig_lin",  tfl_eligible((tfl_ptr_t)lin),  0u);
    eq("elig_null", tfl_eligible(0u),              0u);

    /* 1b. All 6 rungs obey 1-based d[18] in 1..4, Stage 1 stock 1X, tri==1 (no global BIL seams), TFL_RUNG_STOCK==3, g_tfl_need_settex==0 for rungs 3..5 */
    eq("rung_count", TFL_RUNG_COUNT, 6u);
    eq("rung_stock", TFL_RUNG_STOCK, 3u);
    for (r = 0u; r < TFL_RUNG_COUNT; r++) {
        eq("rung_s0_lo", g_tfl_rungs[r].s0 >= 1u, 1u);
        eq("rung_s0_hi", g_tfl_rungs[r].s0 <= 4u, 1u);
        eq("rung_s1_stock", g_tfl_rungs[r].s1, 1u);
        eq("rung_tri_always", g_tfl_rungs[r].tri, 1u);
        if (r > 0u) eq("cost_monotonic", g_tfl_cost_q8[r] < g_tfl_cost_q8[r - 1u], 1u);
        tfl_sync_rung((u8)r);
        eq("need_settex_af_only", g_tfl_need_settex, (r < 3u) ? 1u : 0u);
    }

    /* 2. Real tfl_sync_manual(4X): Stage 0 AF 4X + Trilinear preserved, Stage 1-3 untouched */
    for (s = 0u; s < 4u; s++) {
        memcpy(fake_tex_buf[s], mip4, sizeof mip4);
        fake_bound[s] = 1u;
        fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 2u; fake_tss[s][16] = 0u; fake_tss[s][18] = 1u;
    }
    tfl_sync_manual(2u);
    eq("man4_eff", g_tfl_eff, 1u);
    eq("man4_need_settex", g_tfl_need_settex, 1u);
    tfl_flush(g_tfl_eff);
    eq("s0_mag", fake_tss[0][13], 2u); eq("s0_min", fake_tss[0][14], 3u); eq("s0_mip_tri", fake_tss[0][15], 2u); eq("s0_an", fake_tss[0][18], 3u);
    eq("s1_min", fake_tss[1][14], 2u); eq("s1_an", fake_tss[1][18], 1u); eq("s1_mip", fake_tss[1][15], 2u);
    tfl_flush(0u);
    eq("s0_rest_min", fake_tss[0][14], 2u); eq("s0_rest_an", fake_tss[0][18], 1u); eq("s0_rest_mip", fake_tss[0][15], 2u);
    eq("mod_mask_clr", tfl_mod_mask, 0u);

    /* 2b. Manual 1X (OFF): complete bypass, g_tfl_eff == 0, g_tfl_need_settex == 0 */
    tfl_sync_manual(0u);
    eq("man0_eff", g_tfl_eff, 0u);
    eq("man0_no_settex", g_tfl_need_settex, 0u);

    /* 3. Manual 8X: upgrades d[15] 1->2, leaves d[15]==0 untouched */
    fake_tss[0][15] = 1u; fake_tss[1][15] = 0u;
    tfl_sync_manual(3u);
    tfl_flush(g_tfl_eff);
    eq("tri8_s0_an", fake_tss[0][18], 4u); eq("tri8_s0_mip_up", fake_tss[0][15], 2u);
    eq("tri8_s1_mip0", fake_tss[1][15], 0u);
    tfl_flush(0u);
    eq("tri8_s0_rest", fake_tss[0][15], 1u);

    fake_tss[0][15] = 0u;
    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("r5_mip0_untouched", fake_tss[0][15], 0u);
    tfl_flush(0u);

    /* 3c. Adaptive rungs: rung 3 stock bypass, rung 4 (+0.5f) & rung 5 (+1.0f) via GC_DEV+0x50C, d[15]==2 untouched, g_tfl_need_settex==0 */
    tfl_sync_rung(TFL_RUNG_STOCK);
    eq("r3_bypass", g_tfl_eff, 0u);
    eq("r3_no_settex", g_tfl_need_settex, 0u);

    fake_tss[0][15] = 2u; fake_dev_lodbias = 0u;
    tfl_sync_rung(4u);
    eq("r4_no_settex", g_tfl_need_settex, 0u);
    tfl_flush(g_tfl_eff);
    eq("r4_s0_min_unchanged", fake_tss[0][14], 2u); eq("r4_mip_tri", fake_tss[0][15], 2u); eq("r4_dev_bias", fake_dev_lodbias, 0x3F000000u);
    eq("r4_mask_bias_only", tfl_mod_mask, 2u);
    tfl_flush(0u);
    eq("r4_rest_bias", fake_dev_lodbias, 0u);

    tfl_sync_rung(5u);
    eq("r5_no_settex", g_tfl_need_settex, 0u);
    tfl_flush(g_tfl_eff);
    eq("r5_s0_min_unchanged", fake_tss[0][14], 2u); eq("r5_s0_mip_tri", fake_tss[0][15], 2u);
    eq("r5_dev_bias", fake_dev_lodbias, 0x3F800000u);
    eq("r5_mask_bias_only", tfl_mod_mask, 2u);
    tfl_flush(0u);
    eq("r5_rest_mip", fake_tss[0][15], 2u); eq("r5_rest_bias", fake_dev_lodbias, 0u);

    /* 4. Real tfl_settex: Stage 0 only with dedup; stages 1-3 ignored */
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 1u);
    tfl_settex((tfl_ptr_t)mip1, 2u);
    tfl_settex((tfl_ptr_t)mip1, 3u);
    eq("dirty_s123_ignored", fake_dirty, 0u);
    tfl_settex((tfl_ptr_t)mip1, 0u);
    eq("dirty_s0_flagged", fake_dirty, 0x10u);
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 0u);
    eq("dirty_s0_dedup", fake_dirty, 0u);

    /* 5. #1189 1080I FIELD (g_res_H == 540): static -1.0f LOD bias across all manual & adaptive rungs */
    g_res_H = 540;
    fake_tss[0][14] = 2u; fake_tss[0][15] = 2u; fake_tss[0][18] = 1u;
    fake_dev_lodbias = 0u;
    tfl_sync_manual(0u);
    eq("f540_man0_eff", g_tfl_eff, 1u);
    eq("f540_man0_no_settex", g_tfl_need_settex, 0u);
    tfl_flush(g_tfl_eff);
    eq("f540_man0_bias", fake_dev_lodbias, 0xBF800000u);
    tfl_flush(0u);
    eq("f540_man0_rest", fake_dev_lodbias, 0u);

    tfl_sync_rung(TFL_RUNG_STOCK);
    eq("f540_r3_eff", g_tfl_eff, 1u);
    tfl_flush(g_tfl_eff);
    eq("f540_r3_bias", fake_dev_lodbias, 0xBF800000u);
    tfl_flush(0u);

    tfl_sync_rung(4u);
    tfl_flush(g_tfl_eff);
    eq("f540_r4_bias", fake_dev_lodbias, 0xBF000000u);
    tfl_flush(0u);

    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("f540_r5_bias", fake_dev_lodbias, 0u);
    tfl_flush(0u);
    g_res_H = 720;

    if (fails) return 1;
    printf("OK tex_filter_hosttest\n");
    return 0;
}
`

func TestTexFilterContract(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "tex_filter_driver.c")
	if err := os.WriteFile(src, []byte(texFilterDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "tex_filter_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-I"+filepath.Join("..", "..", "src"), src, "-o", exe)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Fatalf("failed to compile real src/gpu_rs.c driver:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK tex_filter_hosttest" {
		t.Fatalf("output = %q, want %q", got, "OK tex_filter_hosttest")
	}
}
