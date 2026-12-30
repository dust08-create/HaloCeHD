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

const lateSkyDriver = `
#define H7_LATE_SKY_HOSTTEST 1
#define OCC_HYB 1
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int16_t  s16;
typedef int32_t  s32;

struct gp_gate_s { u8 active; u8 in_preempt; u16 rsv; };
static volatile struct gp_gate_s gp_gate;

static u8  host_sky_on;
static u16 host_is_mirror;
static u32 host_bink_handle;
static u32 host_render_dt;
static s16 host_light_count;
static u8  host_flag_1f99cf;
static u8  host_flag_2e352a;

static u32 host_vsm[32];
static u32 host_set_vsc_calls;
static u32 host_vsc_history[8][32];
static u32 host_trace_n;
static u32 host_trace[16]; /* 1=clrfix, 2=stock_sky, 3=mark_late */
static u8  host_sim_draw_in_stock;

static void host_clrfix(void)
{
    if (host_trace_n < 16u) host_trace[host_trace_n++] = 1u;
}

extern u8 g_late_sky_mode, g_late_sky_drawn;

static void host_stock_sky(void)
{
    if (host_trace_n < 16u) host_trace[host_trace_n++] = 2u;
    if (host_sim_draw_in_stock && g_late_sky_mode == 1u) g_late_sky_drawn = 1u;
}

static void host_mark_late(void)
{
    if (host_trace_n < 16u) host_trace[host_trace_n++] = 3u;
}

static void host_set_vsc(const u32 *rows)
{
    u32 i;
    if (host_set_vsc_calls < 8u) {
        for (i = 0u; i < 32u; i++) host_vsc_history[host_set_vsc_calls][i] = rows[i];
    }
    host_set_vsc_calls++;
}

#define LSKY_SKY_ON               host_sky_on
#define LSKY_IS_MIRROR            host_is_mirror
#define LSKY_BINK_HANDLE          host_bink_handle
#define LSKY_RENDER_DT_U32        host_render_dt
#define LSKY_LIGHT_COUNT          host_light_count
#define LSKY_FLAG_1F99CF          host_flag_1f99cf
#define LSKY_FLAG_2E352A          host_flag_2e352a
#define LSKY_VSM_DST              host_vsm
#define LSKY_SET_VSC(rows)        host_set_vsc(rows)
#define LSKY_CALL_STOCK_SKY()     host_stock_sky()
#define LSKY_CLRFIX()             host_clrfix()
#define LSKY_MARK_LATE()          host_mark_late()

#include "late_sky.c"

static int fails;
static void eq(const char *name, u32 got, u32 want)
{
    if (got != want) {
        printf("FAIL %s got=0x%X want=0x%X\n", name, got, want);
        fails++;
    }
}

static void reset_host(void)
{
    u32 i;
    host_sky_on = 1u;
    host_is_mirror = 0u;
    host_bink_handle = 0u;
    host_render_dt = 0x3D088889u; /* ~0.033333f */
    host_light_count = 2;
    host_flag_1f99cf = 0u;
    host_flag_2e352a = 0u;
    for (i = 0u; i < 32u; i++) host_vsm[i] = 0x3F000000u + i;
    host_vsm[8]  = 0x3D6910DAu; host_vsm[9]  = 0x3F7E62C4u;
    host_vsm[10] = 0x3DC72568u; host_vsm[11] = 0x42B29F3Eu;
    host_vsm[12] = 0x3D690D36u; host_vsm[13] = 0x3F7E5ECBu;
    host_vsm[14] = 0x3DC7224Bu; host_vsm[15] = 0x42B2BC74u;
    host_set_vsc_calls = 0u;
    host_trace_n = 0u;
    host_sim_draw_in_stock = 0u;
    memset(host_trace, 0, sizeof host_trace);
    memset(host_vsc_history, 0, sizeof host_vsc_history);

    g_late_sky = 1u;
    g_lsky_deferred = 0u;
    g_lsky_drawn = 0u;
    g_lsky_bypassed = 0u;
    late_sky_on_wb();
}

int main(void)
{
    /* 1. Default runtime A/B toggle is ON */
    eq("default_on", g_late_sky, 1u);

    /* 2. Runtime A/B toggle OFF bypasses cleanly */
    reset_host();
    g_late_sky = 0u;
    late_sky_begin_early();
    eq("ab_off_mode", g_late_sky_mode, LSKY_STOCK);
    eq("ab_off_pend", g_late_sky_pend, 0u);
    eq("ab_off_bypass_cnt", g_lsky_bypassed, 1u);
    eq("ab_off_begin_late", late_sky_begin_late(), 0u);

    /* 3. Indoor / no-sky cluster ([0x2FEDC9] == 0) bypasses cleanly */
    reset_host();
    host_sky_on = 0u;
    late_sky_begin_early();
    eq("indoor_mode", g_late_sky_mode, LSKY_STOCK);
    eq("indoor_pend", g_late_sky_pend, 0u);
    eq("indoor_begin_late", late_sky_begin_late(), 0u);

    /* 4. Planar mirror pass ([0x2FC6C0] != 0, e.g. c40_planar) bypasses cleanly */
    reset_host();
    host_is_mirror = 1u;
    late_sky_begin_early();
    eq("mirror_mode", g_late_sky_mode, LSKY_STOCK);
    eq("mirror_pend", g_late_sky_pend, 0u);
    eq("mirror_begin_late", late_sky_begin_late(), 0u);

    /* 5. Bink video ([0x2E3198] != 0) bypasses cleanly */
    reset_host();
    host_bink_handle = 0x12345678u;
    late_sky_begin_early();
    eq("bink_mode", g_late_sky_mode, LSKY_STOCK);
    eq("bink_pend", g_late_sky_pend, 0u);
    eq("bink_begin_late", late_sky_begin_late(), 0u);

    /* 6. Full two-phase outdoor/ui.map flow + Z_clip==W_clip VSC clamp + state save/restore */
    reset_host();

    late_sky_begin_early();
    eq("p1_mode", g_late_sky_mode, LSKY_DEFER);
    eq("p1_pend", g_late_sky_pend, 1u);
    eq("p1_def_cnt", g_lsky_deferred, 1u);
    late_sky_end_early();
    eq("p1_end_mode", g_late_sky_mode, LSKY_STOCK);
    eq("p1_end_pend", g_late_sky_pend, 1u);

    /* Simulate state left by render_objects / environment_first_pass before gm_bsp1e */
    host_flag_1f99cf = 0u;
    host_flag_2e352a = 0u;
    host_light_count = 3;

    eq("p2_begin", late_sky_begin_late(), 1u);
    eq("p2_pend_cleared", g_late_sky_pend, 0u);
    eq("p2_mode", g_late_sky_mode, LSKY_DRAW);
    eq("p2_dt_zeroed", host_render_dt, 0u);
    eq("p2_lcnt_capped", (u32)host_light_count, 8u);

    /* Simulate 0x17FCC0 mutating 0x1F99CF/0x2E352A and calling sky_draw_hook -> vp_push/vp_pop */
    host_flag_1f99cf = 1u;
    host_flag_2e352a = 1u;

    late_sky_vp_push();
    eq("vsc_push_calls", host_set_vsc_calls, 1u);
    eq("vsc_push_r0", host_vsc_history[0][0], host_vsm[0]);
    eq("vsc_push_r2_0", host_vsc_history[0][8], 0x3D690D36u);
    eq("vsc_push_r2_1", host_vsc_history[0][9], 0x3F7E5ECBu);
    eq("vsc_push_r2_2", host_vsc_history[0][10], 0x3DC7224Bu);
    eq("vsc_push_r2_3", host_vsc_history[0][11], 0x42B2BC74u);
    eq("vsc_push_r3_3", host_vsc_history[0][15], 0x42B2BC74u);
    /* #1381: g_vsm CPU shadow itself must mirror the clamped sky matrix so gpu_preempt restores Z==W */
    eq("vsm_shadow_clamped_0", host_vsm[8], 0x3D690D36u);
    eq("vsm_shadow_clamped_1", host_vsm[9], 0x3F7E5ECBu);
    eq("vsm_shadow_clamped_2", host_vsm[10], 0x3DC7224Bu);
    eq("vsm_shadow_clamped_3", host_vsm[11], 0x42B2BC74u);

    /* Double push is a no-op */
    late_sky_vp_push();
    eq("vsc_push_idem_calls", host_set_vsc_calls, 1u);

    late_sky_vp_pop();
    eq("vsc_pop_calls", host_set_vsc_calls, 2u);
    eq("vsc_pop_r2_0", host_vsc_history[1][8], 0x3D6910DAu);
    eq("vsc_pop_r2_1", host_vsc_history[1][9], 0x3F7E62C4u);
    eq("vsc_pop_r2_2", host_vsc_history[1][10], 0x3DC72568u);
    eq("vsc_pop_r2_3", host_vsc_history[1][11], 0x42B29F3Eu);
    eq("vsm_shadow_restored_0", host_vsm[8], 0x3D6910DAu);
    eq("vsm_shadow_restored_1", host_vsm[9], 0x3F7E62C4u);
    eq("vsm_shadow_restored_2", host_vsm[10], 0x3DC72568u);
    eq("vsm_shadow_restored_3", host_vsm[11], 0x42B29F3Eu);

    /* Double pop is a safe no-op */
    late_sky_vp_pop();
    eq("vsc_pop_idem_calls", host_set_vsc_calls, 2u);

    late_sky_end_late();
    eq("p2_end_mode", g_late_sky_mode, LSKY_STOCK);
    eq("p2_dt_restored", host_render_dt, 0x3D088889u);
    eq("p2_lcnt_restored", (u32)host_light_count, 3u);
    eq("p2_1f99cf_restored", host_flag_1f99cf, 0u);
    eq("p2_2e352a_restored", host_flag_2e352a, 0u);
    eq("p2_drawn_cnt", g_lsky_drawn, 1u);

    /* Second begin_late in the same window is rejected */
    eq("p2_double_begin", late_sky_begin_late(), 0u);

    /* 7. late_sky_on_wb clears stale pending state across aborted windows */
    reset_host();
    late_sky_begin_early();
    eq("stale_pend_set", g_late_sky_pend, 1u);
    late_sky_on_wb();
    eq("wb_clears_pend", g_late_sky_pend, 0u);
    eq("wb_clears_mode", g_late_sky_mode, LSKY_STOCK);
    eq("wb_blocks_late", late_sky_begin_late(), 0u);

    /* 8. Mid-frame toggle OFF cleanly finishes the already-deferred frame, then bypasses next frame */
    reset_host();
    late_sky_begin_early();
    late_sky_end_early();
    g_late_sky = 0u;
    eq("mid_toggle_finishes_frame", late_sky_begin_late(), 1u);
    eq("mid_toggle_mode_draw", g_late_sky_mode, LSKY_DRAW);
    late_sky_end_late();
    late_sky_begin_early();
    eq("next_frame_bypassed", g_late_sky_pend, 0u);
    eq("next_frame_mode_stock", g_late_sky_mode, LSKY_STOCK);

    /* 9. #1455 C-migrated late_sky_early_pass + late_sky_draw orchestration */
    reset_host();
    host_sim_draw_in_stock = 1u;
    late_sky_early_pass(); /* deferred: 0x17FCC0 first (2), then clrfix (1) */
    eq("c_early_def_n", host_trace_n, 2u);
    eq("c_early_def_0", host_trace[0], 2u);
    eq("c_early_def_1", host_trace[1], 1u);
    eq("c_early_def_drawn", g_late_sky_drawn, 1u);
    late_sky_draw(); /* stamps lsky_gmark_now (3) BEFORE 0x17FCC0 (2) */
    eq("c_late_draw_n", host_trace_n, 4u);
    eq("c_late_draw_mark", host_trace[2], 3u);
    eq("c_late_draw_sky", host_trace[3], 2u);
    /* Second late_sky_draw in same window is a strict no-op (never double-stamps) */
    late_sky_draw();
    eq("c_late_draw_idem", host_trace_n, 4u);

    /* Stock early mode: clrfix (1) BEFORE 0x17FCC0 (2), and late_sky_draw is a no-op */
    reset_host();
    g_late_sky = 0u;
    late_sky_early_pass();
    eq("c_early_stk_n", host_trace_n, 2u);
    eq("c_early_stk_0", host_trace[0], 1u);
    eq("c_early_stk_1", host_trace[1], 2u);
    late_sky_draw();
    eq("c_late_stk_noop", host_trace_n, 2u);

    /* 9. #1406: single oversized far-Z triangle vertex geometry covers full rect for 720p & 1080i field */
    {
        float tv[6];
        late_sky_farz_tri_verts(0, 0, 1280, 720, tv);
        eq("tri720_x0", (u32)(s32)tv[0], 0u);
        eq("tri720_y0", (u32)(s32)tv[1], 0u);
        eq("tri720_x1", (u32)(s32)tv[2], 2560u);
        eq("tri720_y2", (u32)(s32)tv[5], 1440u);
        late_sky_farz_tri_verts(16, 8, 1920, 540, tv);
        eq("tri1080f_x0", (u32)(s32)tv[0], 16u);
        eq("tri1080f_y0", (u32)(s32)tv[1], 8u);
        eq("tri1080f_x1", (u32)(s32)tv[2], 3824u);
        eq("tri1080f_y2", (u32)(s32)tv[5], 1072u);
    }

    /* 10. #1406: analytical 6x16x16 cubemap solid-angle enclosure proves closed sky vs gap */
    {
        static const float octa_v[6][3] = {
            { 1.0f, 0.0f, 0.0f }, { -1.0f, 0.0f, 0.0f },
            { 0.0f, 1.0f, 0.0f }, {  0.0f,-1.0f, 0.0f },
            { 0.0f, 0.0f, 1.0f }, {  0.0f, 0.0f,-1.0f }
        };
        static const u8 octa_t[8][3] = {
            {0,2,4}, {2,1,4}, {1,3,4}, {3,0,4},
            {2,0,5}, {1,2,5}, {3,1,5}, {0,3,5}
        };
        u32 cube[6][8], cov = 0u, ti;
        memset(cube, 0, sizeof cube);
        /* 7 of 8 faces -> open octant gap must NEVER be classified enclosed */
        for (ti = 0u; ti < 7u; ti++) {
            late_sky_cube_mark_tri(cube, &cov, octa_v[octa_t[ti][0]], octa_v[octa_t[ti][1]], octa_v[octa_t[ti][2]]);
        }
        eq("sky_gap_not_enclosed", cov < LSKY_CUBE_RAYS ? 1u : 0u, 1u);
        /* Adding the 8th face closes the 4-pi sphere completely (1536/1536) */
        late_sky_cube_mark_tri(cube, &cov, octa_v[octa_t[7][0]], octa_v[octa_t[7][1]], octa_v[octa_t[7][2]]);
        eq("sky_closed_1536", cov, LSKY_CUBE_RAYS);
        eq("sky_closed_cap_m2", late_sky_cube_gap_max_z(cube, cov) < -1.5f ? 1u : 0u, 1u);

        /* 11. #1406: open-bottom upper-hemisphere dome (like Halo a30/b30/a50) prunes sky rects, keeps floor-hole rects */
        memset(cube, 0, sizeof cube);
        cov = 0u;
        for (ti = 0u; ti < 4u; ti++) { /* upper 4 octants only (z >= 0) */
            late_sky_cube_mark_tri(cube, &cov, octa_v[octa_t[ti][0]], octa_v[octa_t[ti][1]], octa_v[octa_t[ti][2]]);
        }
        {
            float cap_z = late_sky_cube_gap_max_z(cube, cov);
            static const float cf[3] = { 1.0f, 0.0f, 0.0f };
            static const float cr[3] = { 0.0f,-1.0f, 0.0f };
            static const float cu[3] = { 0.0f, 0.0f, 1.0f };
            eq("hemi_not_4pi", cov < LSKY_CUBE_RAYS ? 1u : 0u, 1u);
            eq("hemi_cap_near_horizon", (cap_z > -0.1f && cap_z < 0.25f) ? 1u : 0u, 1u);
            /* Upper sky tile (y=0..200 of 720p) points strictly above cap_z -> pruned (1) */
            eq("sky_tile_pruned", late_sky_rect_in_dome(0, 0, 1280, 200, 0.0f, 0.0f, 1.0f/1280.0f, 1.0f/720.0f,
                                                        cf, cr, cu, -0.8f, 0.45f, 1.6f, 0.9f, cap_z), 1u);
            /* Lower terrain-gap tile (y=400..720 of 720p) dips below horizon -> KEPT (0) */
            eq("floor_tile_kept", late_sky_rect_in_dome(0, 400, 1280, 720, 0.0f, 0.0f, 1.0f/1280.0f, 1.0f/720.0f,
                                                        cf, cr, cu, -0.8f, 0.45f, 1.6f, 0.9f, cap_z), 0u);
        }
    }

    if (fails) return 1;
    printf("OK late_sky_hosttest\n");
    return 0;
}
`

func TestLateSkyContract(t *testing.T) {
	incDir := filepath.Join("..", "..", "src")
	dir := t.TempDir()
	src := filepath.Join(dir, "late_sky_driver.c")
	if err := os.WriteFile(src, []byte(lateSkyDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "late_sky_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", "-I", incDir, src, "-o", exe}
		cmd := exec.Command(cc, args...)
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
		t.Skipf("no host C compiler available (set H7_HOST_CC):\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK late_sky_hosttest" {
		t.Fatalf("output = %q, want %q", got, "OK late_sky_hosttest")
	}
}
