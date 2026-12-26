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

typedef uint8_t  u8;
typedef uint32_t u32;

static u32 fake_tss[4][32];
static u32 fake_tex_buf[4][8];
static u32 fake_dirty;
static u32 fake_bound[4];

static u32 tfl_save[4];
static u32 tfl_s1_bias;
static u8  tfl_elig[2];
static u8  tfl_mod_mask;

#include "texfilter_modes.h"

static tfl_rung_t g_tfl_cur = { 1u, 1u, 0u, 0u };
static u8 g_tfl_eff = 0u;

static void tfl_sync_manual_host(u8 aniso_idx, u8 tfilt_idx)
{
    u8 a = (aniso_idx <= 3u) ? (u8)(aniso_idx + 1u) : 1u;
    u8 tri = (tfilt_idx == 2u) ? 1u : 0u;
    g_tfl_cur.s0 = a; g_tfl_cur.s1 = 1u; g_tfl_cur.tri = tri; g_tfl_cur.bias_idx = 0u;
    g_tfl_eff = (u8)((a > 1u || tri) ? 1u : 0u);
}

static void tfl_sync_rung_host(u8 rung)
{
    if (rung >= TFL_RUNG_COUNT) rung = TFL_RUNG_STOCK;
    g_tfl_cur = g_tfl_rungs[rung];
    g_tfl_eff = (u8)((rung == TFL_RUNG_STOCK) ? 0u : 1u);
}

static u32 tfl_eligible_host(const u32 *t)
{
    u32 f;
    if (!t || t[4]) return 0u;
    f = t[3];
    return !(f & 4u) && ((f >> 4) & 0xFu) == 2u && ((f >> 16) & 0xFu) > 1u;
}

static void tfl_flush_host(u32 mode)
{
    u32 *d, a;
    if (!mode) {
        u32 m = tfl_mod_mask;
        tfl_mod_mask = 0u;
        if (m & 1u) {
            d = fake_tss[0];
            d[14] = tfl_save[0];
            d[18] = tfl_save[1];
            d[15] = tfl_save[2];
            d[16] = tfl_save[3];
        }
        if (m & 2u) fake_tss[1][16] = tfl_s1_bias;
        return;
    }
    tfl_mod_mask = 0u;
    tfl_elig[0] = (u8)tfl_eligible_host(fake_bound[0] ? fake_tex_buf[0] : NULL);
    if (tfl_elig[0] && fake_tss[0][14] == 2u) {
        d = fake_tss[0];
        tfl_save[0] = d[14];
        tfl_save[1] = d[18];
        tfl_save[2] = d[15];
        tfl_save[3] = d[16];
        a = (u32)g_tfl_cur.s0;
        d[14] = (a > 1u) ? 3u : 2u;
        d[18] = a;
        d[15] = d[15] + (g_tfl_cur.tri & (u32)(d[15] == 1u));
        if (g_tfl_cur.bias_idx) d[16] = g_tfl_bias_bits[g_tfl_cur.bias_idx];
        tfl_mod_mask = 1u;
    }
    if (g_tfl_cur.bias_idx) {
        tfl_elig[1] = (u8)tfl_eligible_host(fake_bound[1] ? fake_tex_buf[1] : NULL);
        if (tfl_elig[1] && fake_tss[1][14] == 2u) {
            tfl_s1_bias = fake_tss[1][16];
            fake_tss[1][16] = g_tfl_bias_bits[g_tfl_cur.bias_idx];
            tfl_mod_mask |= 2u;
        }
    }
}

static void tfl_settex_host(const u32 *t, u32 stage)
{
    u32 s = stage & 3u;
    if (s == 0u) {
        if (tfl_eligible_host(t) != tfl_elig[0]) fake_dirty |= 0x10u;
    } else if (s == 1u && g_tfl_cur.bias_idx) {
        if (tfl_eligible_host(t) != tfl_elig[1]) fake_dirty |= 0x10u;
    }
}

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

    /* 1. Eligibility rules: 2D swizzled non-cube >1 mip only */
    eq("elig_mip4", tfl_eligible_host(mip4), 1u);
    eq("elig_mip1", tfl_eligible_host(mip1), 0u);
    eq("elig_cube", tfl_eligible_host(cube), 0u);
    eq("elig_lin",  tfl_eligible_host(lin),  0u);
    eq("elig_null", tfl_eligible_host(NULL), 0u);

    /* 1b. All 7 rungs obey 1-based d[18] in 1..4 (never 8!) and Stage 1 always stock 1X (#1353) */
    eq("rung_count", TFL_RUNG_COUNT, 7u);
    eq("rung_stock", TFL_RUNG_STOCK, 4u);
    for (r = 0u; r < TFL_RUNG_COUNT; r++) {
        eq("rung_s0_lo", g_tfl_rungs[r].s0 >= 1u, 1u);
        eq("rung_s0_hi", g_tfl_rungs[r].s0 <= 4u, 1u);
        eq("rung_s1_stock", g_tfl_rungs[r].s1, 1u);
        if (r > 0u) eq("cost_monotonic", g_tfl_cost_q8[r] < g_tfl_cost_q8[r - 1u], 1u);
    }

    /* 2. Manual 4X + BILINEAR: Stage 0 d[18]=3 (4X), Stage 1-3 untouched (#1353) */
    for (s = 0u; s < 4u; s++) {
        memcpy(fake_tex_buf[s], mip4, sizeof mip4);
        fake_bound[s] = 1u;
        fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 1u; fake_tss[s][16] = 0u; fake_tss[s][18] = 1u;
    }
    tfl_sync_manual_host(2u, 1u);
    eq("man4_eff", g_tfl_eff, 1u);
    eq("man4_s1_stock", g_tfl_cur.s1, 1u);
    tfl_flush_host(g_tfl_eff);
    eq("s0_mag", fake_tss[0][13], 2u); eq("s0_min", fake_tss[0][14], 3u); eq("s0_mip", fake_tss[0][15], 1u); eq("s0_an", fake_tss[0][18], 3u);
    eq("s1_mag", fake_tss[1][13], 2u); eq("s1_min", fake_tss[1][14], 2u); eq("s1_mip", fake_tss[1][15], 1u); eq("s1_an", fake_tss[1][18], 1u);
    eq("s2_min", fake_tss[2][14], 2u); eq("s2_an",  fake_tss[2][18], 1u);
    eq("s3_min", fake_tss[3][14], 2u); eq("s3_an",  fake_tss[3][18], 1u);

    /* 3. Exact restore */
    tfl_flush_host(0u);
    eq("s0_rest_min", fake_tss[0][14], 2u); eq("s0_rest_an", fake_tss[0][18], 1u); eq("s0_rest_mip", fake_tss[0][15], 1u);
    eq("s1_rest_min", fake_tss[1][14], 2u); eq("s1_rest_an", fake_tss[1][18], 1u); eq("s1_rest_mip", fake_tss[1][15], 1u);
    eq("mod_mask_clr", tfl_mod_mask, 0u);

    /* 3b. Manual 8X + TRILINEAR: Stage 0 d[18]=4 (8X), MIPFILTER 1->2; Stage 1 untouched */
    fake_tss[0][15] = 1u; fake_tss[1][15] = 0u;
    tfl_sync_manual_host(3u, 2u);
    tfl_flush_host(g_tfl_eff);
    eq("tri8_s0_an", fake_tss[0][18], 4u); eq("tri8_s0_mip", fake_tss[0][15], 2u);
    eq("tri8_s1_an", fake_tss[1][18], 1u); eq("tri8_s1_mip0_untouched", fake_tss[1][15], 0u);
    tfl_flush_host(0u);
    eq("tri8_s0_rest_mip", fake_tss[0][15], 1u); eq("tri8_s1_rest_mip", fake_tss[1][15], 0u);

    /* 3c. Adaptive rungs (#1353): rung 1 (AF 4X TRI Stage 0 only), rung 4 (stock bypass), rung 6 (1X BIL +1.0 d[16]) */
    tfl_sync_rung_host(1u);
    eq("r1_eff", g_tfl_eff, 1u);
    tfl_flush_host(g_tfl_eff);
    eq("r1_s0_an", fake_tss[0][18], 3u); eq("r1_s1_an", fake_tss[1][18], 1u); eq("r1_s0_mip", fake_tss[0][15], 2u);
    tfl_flush_host(0u);

    tfl_sync_rung_host(TFL_RUNG_STOCK);
    eq("r4_bypass", g_tfl_eff, 0u);

    tfl_sync_rung_host(6u);
    eq("r6_eff", g_tfl_eff, 1u);
    tfl_flush_host(g_tfl_eff);
    eq("r6_s0_min", fake_tss[0][14], 2u); eq("r6_s0_bias", fake_tss[0][16], 0x3F800000u);
    eq("r6_s1_min", fake_tss[1][14], 2u); eq("r6_s1_an", fake_tss[1][18], 1u);
    eq("r6_s1_mip", fake_tss[1][15], 0u); eq("r6_s1_bias", fake_tss[1][16], 0x3F800000u);
    tfl_flush_host(0u);
    eq("r6_rest_s0_bias", fake_tss[0][16], 0u); eq("r6_rest_s1_bias", fake_tss[1][16], 0u);

    /* 4. settex: stage 1 flagged ONLY when bias_idx != 0; stages 2-3 always ignored */
    fake_dirty = 0u;
    tfl_settex_host(mip1, 1u);
    eq("dirty_s1_bias_flagged", fake_dirty, 0x10u);
    fake_dirty = 0u;
    tfl_sync_manual_host(2u, 1u);
    tfl_settex_host(mip1, 1u);
    tfl_settex_host(mip1, 2u);
    tfl_settex_host(mip1, 3u);
    eq("dirty_s123_ignored", fake_dirty, 0u);
    tfl_settex_host(mip1, 0u);
    eq("dirty_s0_flagged", fake_dirty, 0x10u);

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
		t.Skipf("no host C compiler available:\n%s", tried.String())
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
