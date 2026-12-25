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

static u32 host_dev_valid = 1u;
static u32 host_dev_vp[6];
static u32 host_set_vp_calls;
static u32 host_last_vp[6];
static u32 host_vp_history[8][6];

static void host_set_viewport(const u32 *vp)
{
    u32 i;
    if (host_set_vp_calls < 8u) {
        for (i = 0u; i < 6u; i++) host_vp_history[host_set_vp_calls][i] = vp[i];
    }
    for (i = 0u; i < 6u; i++) {
        host_last_vp[i] = vp[i];
        host_dev_vp[i]  = vp[i];
    }
    host_set_vp_calls++;
}

#define LSKY_SKY_ON               host_sky_on
#define LSKY_IS_MIRROR            host_is_mirror
#define LSKY_BINK_HANDLE          host_bink_handle
#define LSKY_RENDER_DT_U32        host_render_dt
#define LSKY_LIGHT_COUNT          host_light_count
#define LSKY_FLAG_1F99CF          host_flag_1f99cf
#define LSKY_FLAG_2E352A          host_flag_2e352a
#define LSKY_D3D_DEV_PTR          host_dev_valid
#define LSKY_SET_VIEWPORT(vp)     host_set_viewport(vp)
#define LSKY_DEV_VP_READ(dev, i)  ((void)(dev), host_dev_vp[(i)])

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
    gp_gate.active = 1u;
    gp_gate.in_preempt = 0u;
    host_sky_on = 1u;
    host_is_mirror = 0u;
    host_bink_handle = 0u;
    host_render_dt = 0x3D088889u; /* ~0.033333f */
    host_light_count = 2;
    host_flag_1f99cf = 0u;
    host_flag_2e352a = 0u;
    host_dev_valid = 1u;
    host_dev_vp[0] = 0u;
    host_dev_vp[1] = 0u;
    host_dev_vp[2] = 1280u;
    host_dev_vp[3] = 720u;
    host_dev_vp[4] = 0x00000000u; /* MinZ = 0.0f */
    host_dev_vp[5] = 0x3F800000u; /* MaxZ = 1.0f */
    host_set_vp_calls = 0u;
    memset(host_last_vp, 0, sizeof host_last_vp);
    memset(host_vp_history, 0, sizeof host_vp_history);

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

    /* 6. Full two-phase outdoor/ui.map flow + viewport clamp + state save/restore + gp_gate guard */
    reset_host();
    /* Split-screen quadrant test: non-zero X/Y/W/H and custom MinZ/MaxZ */
    host_dev_vp[0] = 640u; host_dev_vp[1] = 360u;
    host_dev_vp[2] = 640u; host_dev_vp[3] = 360u;
    host_dev_vp[4] = 0x3DCCCCCDu; /* 0.1f */
    host_dev_vp[5] = 0x3F666666u; /* 0.9f */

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
    eq("vp_push_calls", host_set_vp_calls, 1u);
    eq("vp_push_x", host_vp_history[0][0], 640u);
    eq("vp_push_y", host_vp_history[0][1], 360u);
    eq("vp_push_w", host_vp_history[0][2], 640u);
    eq("vp_push_h", host_vp_history[0][3], 360u);
    eq("vp_push_minz", host_vp_history[0][4], 0x3F800000u);
    eq("vp_push_maxz", host_vp_history[0][5], 0x3F800000u);
    eq("vp_push_preempt", gp_gate.in_preempt, 1u);

    /* Double push is a no-op */
    late_sky_vp_push();
    eq("vp_push_idem_calls", host_set_vp_calls, 1u);
    eq("vp_push_idem_preempt", gp_gate.in_preempt, 1u);

    late_sky_vp_pop();
    eq("vp_pop_calls", host_set_vp_calls, 2u);
    eq("vp_pop_x", host_vp_history[1][0], 640u);
    eq("vp_pop_y", host_vp_history[1][1], 360u);
    eq("vp_pop_w", host_vp_history[1][2], 640u);
    eq("vp_pop_h", host_vp_history[1][3], 360u);
    eq("vp_pop_minz", host_vp_history[1][4], 0x3DCCCCCDu);
    eq("vp_pop_maxz", host_vp_history[1][5], 0x3F666666u);
    eq("vp_pop_preempt", gp_gate.in_preempt, 0u);

    /* Double pop is a safe no-op */
    late_sky_vp_pop();
    eq("vp_pop_idem_calls", host_set_vp_calls, 2u);
    eq("vp_pop_idem_preempt", gp_gate.in_preempt, 0u);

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

    /* 8. Fail-closed if toggle flipped OFF between Phase 1 and Phase 2 */
    reset_host();
    late_sky_begin_early();
    late_sky_end_early();
    g_late_sky = 0u;
    eq("mid_toggle_fail_closed", late_sky_begin_late(), 0u);
    eq("mid_toggle_mode", g_late_sky_mode, LSKY_STOCK);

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
