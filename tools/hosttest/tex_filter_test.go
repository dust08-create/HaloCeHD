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
#include <math.h>

typedef uint8_t   u8;
typedef int32_t   s32;
typedef uint32_t  u32;
typedef uintptr_t tfl_ptr_t;

u32 g_res_cur = 3u; /* 720P */
s32 g_res_W = 1280;

static volatile u32 fake_tss[4][32];
static u32 fake_tex_buf[4][8];
static u32 fake_dirty;
static u32 fake_bound[4];
static volatile u32 fake_dev_lodbias;
static u32 fake_atest;

#define H7_TFL_HOSTTEST 1
#define TFL_TSS(s)      (fake_tss[(s)])
#define TFL_DEVTEX(s)   ((tfl_ptr_t)(fake_bound[(s)] ? fake_tex_buf[(s)] : NULL))
#define TFL_DIRTY       (fake_dirty)
#define TFL_DEV_LODBIAS (fake_dev_lodbias)
#define TFL_ATEST_ON()  (fake_atest)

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
        eq("need_settex_720p", g_tfl_need_settex, (r == 3u) ? 0u : 1u);
    }

    /* 2. Real tfl_sync_manual(4X, set_aniso=3): Stage 0 AF 4X + Trilinear preserved, Stage 1-3 untouched */
    for (s = 0u; s < 4u; s++) {
        memcpy(fake_tex_buf[s], mip4, sizeof mip4);
        fake_bound[s] = 1u;
        fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 2u; fake_tss[s][16] = 0u; fake_tss[s][18] = 1u;
    }
    eq("aniso_0_adapt_1x", tfl_aniso_to_rung(0u), TFL_RUNG_STOCK);
    eq("aniso_1_1x",       tfl_aniso_to_rung(1u), TFL_RUNG_STOCK);
    eq("aniso_2_2x",       tfl_aniso_to_rung(2u), 2u);
    eq("aniso_3_4x",       tfl_aniso_to_rung(3u), 1u);
    eq("aniso_4_8x",       tfl_aniso_to_rung(4u), 0u);
    eq("aniso_oob_stock",  tfl_aniso_to_rung(9u), TFL_RUNG_STOCK);
    tfl_sync_manual(3u); /* static 4X */
    eq("man4_eff", g_tfl_eff, 1u);
    eq("man4_need_settex", g_tfl_need_settex, 1u);
    tfl_flush(g_tfl_eff);
    eq("s0_mag", fake_tss[0][13], 2u); eq("s0_min", fake_tss[0][14], 3u); eq("s0_mip_tri", fake_tss[0][15], 2u); eq("s0_an", fake_tss[0][18], 3u);
    eq("s1_min", fake_tss[1][14], 2u); eq("s1_an", fake_tss[1][18], 1u); eq("s1_mip", fake_tss[1][15], 2u);
    tfl_flush(0u);
    eq("s0_rest_min", fake_tss[0][14], 2u); eq("s0_rest_an", fake_tss[0][18], 1u); eq("s0_rest_mip", fake_tss[0][15], 2u);
    eq("mod_mask_clr", tfl_mod_mask, 0u);

    /* 2b. Static 1X (set_aniso=1) & ADAPTIVE fallback (set_aniso=0 when AQ off): stock 1X bypass on 720p */
    tfl_sync_manual(1u);
    eq("man1_eff", g_tfl_eff, 0u);
    eq("man1_no_settex", g_tfl_need_settex, 0u);
    tfl_sync_manual(0u);
    eq("man0_eff", g_tfl_eff, 0u);
    eq("man0_no_settex", g_tfl_need_settex, 0u);

    /* 3. Static 8X (set_aniso=4): upgrades d[15] 1->2, leaves d[15]==0 untouched */
    fake_tss[0][15] = 1u; fake_tss[1][15] = 0u;
    tfl_sync_manual(4u);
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

    fake_tss[0][15] = 2u; fake_dev_lodbias = 0u; fake_tss[1][16] = 0u;
    tfl_sync_rung(4u);
    tfl_flush(g_tfl_eff);
    eq("r4_s0_min_unchanged", fake_tss[0][14], 2u); eq("r4_mip_tri", fake_tss[0][15], 2u); eq("r4_dev_bias", fake_dev_lodbias, 0x3F000000u);
    eq("r4_s1_delta", fake_tss[1][16], 0xBF000000u); /* B1(0.0) - B0(+0.5) = -0.5 */
    eq("r4_mask_bias_s1", tfl_mod_mask, 6u);
    tfl_flush(0u);
    eq("r4_rest_bias", fake_dev_lodbias, 0u);
    eq("r4_rest_s1", fake_tss[1][16], 0u);

    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("r5_s0_min_unchanged", fake_tss[0][14], 2u); eq("r5_s0_mip_tri", fake_tss[0][15], 2u);
    eq("r5_dev_bias", fake_dev_lodbias, 0x3F800000u);
    eq("r5_s1_delta", fake_tss[1][16], 0xBF000000u); /* B1(+0.5) - B0(+1.0) = -0.5 */
    eq("r5_mask_bias_s1", tfl_mod_mask, 6u);
    tfl_flush(0u);
    eq("r5_rest_mip", fake_tss[0][15], 2u); eq("r5_rest_bias", fake_dev_lodbias, 0u);

    /* 4. Real tfl_settex: Stage 0 & 1 dirty with dedup; stages 2-3 ignored */
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 2u);
    tfl_settex((tfl_ptr_t)mip1, 3u);
    eq("dirty_s23_ignored", fake_dirty, 0u);
    tfl_settex((tfl_ptr_t)mip1, 1u);
    eq("dirty_s1_flagged", fake_dirty, 0x10u);
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 1u);
    eq("dirty_s1_dedup", fake_dirty, 0u);
    tfl_settex((tfl_ptr_t)mip1, 0u);
    eq("dirty_s0_flagged", fake_dirty, 0x10u);
    fake_dirty = 0u;
    tfl_settex((tfl_ptr_t)mip1, 0u);
    eq("dirty_s0_dedup", fake_dirty, 0u);

    /* 5. #1393 All-Mode Surgical Table & Zero Double-Add Verification (all 5 res buckets x 4 tiers) */
    {
        u32 rb, ti;
        eq("lut_dyn6_720p", tfl_res_bucket(6u), TFL_RB_720P_PROG);
        eq("lut_fld7",      tfl_res_bucket(7u), TFL_RB_1080I_FIELD);
        eq("lut_fld8_ui",   tfl_res_bucket(8u), TFL_RB_1080I_FIELD);
        for (rb = 0u; rb < TFL_RB_COUNT; rb++) {
            for (ti = 0u; ti < 4u; ti++) {
                float b0, b1, d1;
                memcpy(&b0, &g_tfl_bias[rb][TFL_CLS_BASE][ti], 4);
                memcpy(&b1, &g_tfl_detail_target[rb][ti], 4);
                memcpy(&d1, &g_tfl_s1_delta[rb][ti], 4);
                eq("no_double_add_exact", fabsf((b0 + d1) - b1) == 0.0f ? 1u : 0u, 1u);
            }
        }
    }

    /* 6. #1393 1080I FIELD (g_res_cur == 7u, W=1920): BASE -0.375 (AF) / -0.25 (1X), DETAIL delta -0.25, ATEST +0.25 */
    g_res_cur = 7u; g_res_W = 1920;
    fake_tss[0][14] = 2u; fake_tss[0][15] = 2u; fake_tss[0][18] = 1u;
    fake_dev_lodbias = 0u; fake_tss[1][16] = 0u; fake_atest = 0u;
    tfl_sync_manual(0u);
    eq("f540_man0_eff", g_tfl_eff, 1u);
    tfl_flush(g_tfl_eff);
    eq("f540_man0_base", fake_dev_lodbias, 0xBE800000u);   /* -0.25f */
    eq("f540_man0_s1d",  fake_tss[1][16],  0xBE800000u);   /* -0.25f -> effective -0.50f */
    tfl_flush(0u);
    eq("f540_man0_rest", fake_dev_lodbias, 0u);
    eq("f540_man0_s1r",  fake_tss[1][16],  0u);

    /* Alpha-tested grates/foliage in 1080I FIELD: +0.25f, Stage 1 untouched */
    fake_atest = 1u;
    tfl_sync_manual(4u); /* 8X AF */
    tfl_flush(g_tfl_eff);
    eq("f540_atest_bias", fake_dev_lodbias, 0x3E800000u);  /* +0.25f */
    eq("f540_atest_s1_0", fake_tss[1][16],  0u);
    tfl_flush(0u);
    fake_atest = 0u;

    /* Rung 4 (+0.125f BASE, -0.625f S1 delta -> -0.50f DETAIL) & Rung 5 (+0.5f BASE, -0.5f S1 delta -> 0.0f DETAIL) */
    tfl_sync_rung(4u);
    tfl_flush(g_tfl_eff);
    eq("f540_r4_bias", fake_dev_lodbias, 0x3E000000u);     /* +0.125f */
    eq("f540_r4_s1d",  fake_tss[1][16],  0xBF200000u);     /* -0.625f */
    tfl_flush(0u);

    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("f540_r5_bias", fake_dev_lodbias, 0x3F000000u);     /* +0.50f */
    eq("f540_r5_s1d",  fake_tss[1][16],  0xBF000000u);     /* -0.50f */
    tfl_flush(0u);

    /* 7. #1190 DynRes x Targeted TFL width-aware bucket transitions (tfl_res_bucket_w + tfl_res_sync) */
    eq("bw_fld_1920", tfl_res_bucket_w(7u, 1920u), TFL_RB_1080I_FIELD);
    eq("bw_fld_1600", tfl_res_bucket_w(7u, 1600u), TFL_RB_1080I_FIELD);
    eq("bw_fld_1440", tfl_res_bucket_w(7u, 1440u), TFL_RB_1080I_FIELD_MID);
    eq("bw_fld_1280", tfl_res_bucket_w(7u, 1280u), TFL_RB_1080I_FIELD_MID);
    eq("bw_fld_1120", tfl_res_bucket_w(7u, 1120u), TFL_RB_1080I_FIELD_MID);
    eq("bw_fld_960",  tfl_res_bucket_w(7u,  960u), TFL_RB_1080I_FULL);
    eq("bw_1080i_hi", tfl_res_bucket_w(4u, 1920u), TFL_RB_1080I_FULL);
    eq("bw_1080i_lo", tfl_res_bucket_w(4u,  960u), TFL_RB_1080I_FULL);
    eq("bw_720p_hi",  tfl_res_bucket_w(3u, 1280u), TFL_RB_720P_PROG);
    eq("bw_dyn6_lo",  tfl_res_bucket_w(6u,  640u), TFL_RB_720P_PROG);

    /* Mid-field (1440x540): BASE -0.25 (AF) / -0.125 (1X) / +0.25 (R4) / +0.625 (R5), ATEST +0.25 */
    g_res_cur = 7u; g_res_W = 1440; fake_atest = 0u;
    tfl_sync_manual(4u); /* 8X AF */
    tfl_flush(g_tfl_eff);
    eq("fmid_af_base", fake_dev_lodbias, 0xBE800000u);     /* -0.25f */
    eq("fmid_af_s1d",  fake_tss[1][16],  0xBE000000u);     /* -0.125f -> -0.375f DETAIL */
    tfl_flush(0u);
    tfl_sync_manual(1u); /* static 1X */
    tfl_flush(g_tfl_eff);
    eq("fmid_1x_base", fake_dev_lodbias, 0xBE000000u);     /* -0.125f */
    eq("fmid_1x_s1d",  fake_tss[1][16],  0xBE000000u);     /* -0.125f -> -0.25f DETAIL */
    tfl_flush(0u);
    tfl_sync_rung(4u);
    tfl_flush(g_tfl_eff);
    eq("fmid_r4_base", fake_dev_lodbias, 0x3E800000u);     /* +0.25f */
    eq("fmid_r4_s1d",  fake_tss[1][16],  0xBF000000u);     /* -0.50f -> -0.25f DETAIL */
    tfl_flush(0u);
    tfl_sync_rung(5u);
    tfl_flush(g_tfl_eff);
    eq("fmid_r5_base", fake_dev_lodbias, 0x3F200000u);     /* +0.625f */
    eq("fmid_r5_s1d",  fake_tss[1][16],  0xBF200000u);     /* -0.625f -> 0.0f DETAIL */
    tfl_flush(0u);

    /* Square-pixel field floor (960x540): tfl_res_sync() switches to 1080I_FULL -> BASE 0.0, DETAIL 0.0, ATEST +0.25 kept! */
    tfl_sync_manual(0u); /* cache stock 1X rung */
    g_res_W = 960;
    tfl_res_sync();
    eq("f960_eff_on_for_atest", g_tfl_eff, 1u);
    eq("f960_no_settex_1x",     g_tfl_need_settex, 0u);
    tfl_flush(g_tfl_eff);
    eq("f960_1x_base_zero", fake_dev_lodbias, 0x00000000u); /* 0.0f */
    eq("f960_1x_s1d_zero",  fake_tss[1][16],  0x00000000u); /* 0.0f */
    tfl_flush(0u);
    fake_atest = 1u;
    tfl_flush(g_tfl_eff);
    eq("f960_atest_kept",   fake_dev_lodbias, 0x3E800000u); /* +0.25f preserved! */
    tfl_flush(0u);
    fake_atest = 0u;
    g_res_cur = 3u; g_res_W = 1280;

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

	// Verify Pentium III ISA cleanliness on src/gpu_rs.c: zero __udivdi3, zero SSE2 instructions.
	asmPath := filepath.Join(dir, "tex_filter_driver.s")
	asmCmd := exec.Command(built, "-O2", "-std=c11", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror", "-I"+filepath.Join("..", "..", "src"), "-S", src, "-o", asmPath)
	asmCmd.Env = append(os.Environ(), "PATH="+filepath.Dir(built)+string(os.PathListSeparator)+os.Getenv("PATH"))
	if asmOut, err := asmCmd.CombinedOutput(); err != nil {
		t.Fatalf("asm emit failed: %v\n%s", err, asmOut)
	}
	asmBytes, err := os.ReadFile(asmPath)
	if err != nil {
		t.Fatal(err)
	}
	asm := string(asmBytes)
	for _, banned := range []string{"__udivdi3", "__divdi3", "pmuludq", "paddq", "addpd", "mulpd", "divpd", "cvtsd2"} {
		if strings.Contains(asm, banned) {
			t.Fatalf("src/gpu_rs.c emitted banned PIII/64-bit-div symbol or SSE2 op: %s", banned)
		}
	}
}
