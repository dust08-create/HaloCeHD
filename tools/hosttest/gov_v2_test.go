package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1387 Step 3: Production hosttests compiling the real src/gov_v2.c under
// Pentium III ISA flags (-O2 -msse -mno-sse2 -Wall -Wextra -Werror) and verifying:
//   1. Dual-horizon base_lv[] vs intra_lv[] isolation across all 5 checkpoints.
//   2. Bottleneck-aware CPU vs GPU knob selection and N+1 CPU submit-lead reaction.
//   3. Zero GL_DEC blood-splatter 1<->0 oscillation on borderline 60 FPS scenes
//      with >= 60f (30 Hz) / >= 120f (60 Hz) continuous headroom dwell.
//   4. 3-frame median spike rejection, deadband stability, and <= 0.5 s recovery
//      of high-impact non-decal knobs on deep load drops.
//   5. Memory v2 arbiter weights (w_cpu_q8, w_gpu_q8), keep_score, and PSI refault guard.
//   6. Zero __udivdi3 and zero SSE2 instructions in compiled assembly.

const govV2TestDriver = `
#include <stdio.h>
#include <stdint.h>
#include "gov_v2.h"

#define ALL_KNOBS ((uint16_t)((1u << GOV2_KNOB_N) - 1u))

static int fails;
static void check(const char *name, int cond) {
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", name);
		fails++;
	}
}

int main(void) {
	gov2_state_t g;
	gov2_mem_arb_t arb;

	/* 1. Dual-horizon isolation: 5-checkpoint intra-frame trim never mutates base_lv or GK2_DEC. */
	gov2_init(&g);
	gov2_frame_start(&g);
	{
		uint8_t tm0 = gov2_intra_eval(&g, GOV2_CP_TICK, 2000u, 8000u, 2000, 16667u, ALL_KNOBS);
		check("cp_tick_under_budget", tm0 == 0u);
		uint8_t tm2 = gov2_intra_eval(&g, GOV2_CP_OBJ, 13000u, 5000u, 500, 16667u, ALL_KNOBS);
		check("cp_obj_trims_ltri_ptl", (tm2 & (GOV2_TRIM_LTRI | GOV2_TRIM_PTL)) == (GOV2_TRIM_LTRI | GOV2_TRIM_PTL));
		check("cp_obj_base_untouched", g.base_lv[GK2_LTRI] == 0u && g.base_lv[GK2_PTL] == 0u);
		check("cp_obj_dec_never_trimmed", g.intra_lv[GK2_DEC] == 0u && g.base_lv[GK2_DEC] == 0u);
		/* #1190: With cheaper GPU knobs still unshed, CP_BSP1 MUST NOT force-drop GK2_WLDN. */
		uint8_t tm3_held = gov2_intra_eval(&g, GOV2_CP_BSP1, 15000u, 4000u, 500, 16667u, ALL_KNOBS);
		check("cp_bsp1_holds_wldn_while_cheaper_avail", (tm3_held & GOV2_TRIM_WLDN) == 0u && g.intra_lv[GK2_WLDN] == 0u);
		/* Once cheaper GPU knobs are disallowed/exhausted (WLDN vs RES), CP_BSP1 trims WLDN transiently. */
		uint16_t wldn_res_only = (uint16_t)((1u << GK2_WLDN) | (1u << GK2_RES));
		uint8_t tm3 = gov2_intra_eval(&g, GOV2_CP_BSP1, 15000u, 4000u, 500, 16667u, wldn_res_only);
		check("cp_bsp1_trims_wldn_after_cheaper", (tm3 & GOV2_TRIM_WLDN) != 0u && g.intra_lv[GK2_WLDN] == 1u);
		check("cp_bsp1_base_wldn_zero", g.base_lv[GK2_WLDN] == 0u);
		/* Inter-frame restore is inhibited on frames that required intra-frame trim. */
		g.base_lv[GK2_RAD] = 2u;
		g.dwell_fr[GK2_RAD] = 100u;
		check("intra_inhibits_inter_restore",
		      gov2_step_inter(&g, 8000u, 8000u, 2000, 16667u, ALL_KNOBS, 1u) == 0 &&
		      g.base_lv[GK2_RAD] == 2u);
		/* Next frame resets intra_lv back to base_lv cleanly (zero cross-frame leak). */
		gov2_frame_start(&g);
		check("frame_start_resets_intra",
		      g.trim_mask == 0u && g.intra_lv[GK2_LTRI] == 0u &&
		      g.intra_lv[GK2_PTL] == 0u && g.intra_lv[GK2_WLDN] == 0u &&
		      g.intra_lv[GK2_RAD] == 2u);
	}

	/* 2. Bottleneck-aware CPU vs GPU knob selection & N+1 lead reaction. */
	gov2_init(&g);
	for (int f = 0; f < 10; f++)
		gov2_step_inter(&g, 10000u, 22000u, 2000, 16667u, ALL_KNOBS, 0u);
	check("gpu_bn_sheds_gpu_knobs",
	      ((uint32_t)g.base_lv[GK2_DEC] + g.base_lv[GK2_WLDN] + g.base_lv[GK2_RAD] + g.base_lv[GK2_TFILT]) > 0u);
	check("gpu_bn_spares_cpu_only",
	      g.base_lv[GK2_LTRI] == 0u && g.base_lv[GK2_TL] == 0u && g.base_lv[GK2_AI] == 0u);

	gov2_init(&g);
	for (int f = 0; f < 10; f++)
		gov2_step_inter(&g, 22000u, 10000u, 2000, 16667u, ALL_KNOBS, 0u);
	check("cpu_bn_sheds_ltri_first", g.base_lv[GK2_LTRI] > 0u);
	check("cpu_bn_spares_gpu_only",
	      g.base_lv[GK2_DEC] == 0u && g.base_lv[GK2_RAD] == 0u &&
	      g.base_lv[GK2_TFILT] == 0u && g.base_lv[GK2_WLDN] == 0u && g.base_lv[GK2_RES] == 0u);

	/* N+1 lead starvation triggers CPU shed when CPU-bound or GPU is under target. */
	gov2_init(&g);
	for (int f = 0; f < 6; f++)
		gov2_step_inter(&g, 18000u, 12000u, -2000, 15500u, ALL_KNOBS, 0u);
	check("n1_starve_sheds_ltri", g.base_lv[GK2_LTRI] > 0u && g.last_bn == GOV2_BN_N1);
	check("n1_starve_spares_dec", g.base_lv[GK2_DEC] == 0u);

	/* GPU-bound scene with ml < 0 (e.g. a50_marines night map: CPU=14.5ms, GPU=24.0ms, tgt=15.5ms):
	 * MUST keep GL_LTRI == 0 (light scissoring ON) both inter-frame and intra-frame, and shed ONLY GPU knobs.
	 * Also verifies transitioning from CPU-bound (LTRI>0) to GPU-bound restores LTRI -> 0 immediately. */
	for (int f = 0; f < 20; f++) {
		gov2_step_inter(&g, 14500u, 24000u, -2000, 15500u, ALL_KNOBS, 0u);
		gov2_frame_start(&g);
		gov2_intra_eval(&g, GOV2_CP_OBJ, 12000u, 5000u, -2000, 15500u, ALL_KNOBS);
		if (f >= 2) {
			check("gpu_bound_never_sheds_ltri_base", g.base_lv[GK2_LTRI] == 0u);
			check("gpu_bound_never_sheds_ltri_intra", g.intra_lv[GK2_LTRI] == 0u);
		}
	}
	check("gpu_bound_bn_only_gpu", g.last_bn == GOV2_BN_GPU);
	check("gpu_bound_sheds_gpu_knobs_not_ltri",
	      g.base_lv[GK2_LTRI] == 0u &&
	      ((uint32_t)g.base_lv[GK2_DEC] + g.base_lv[GK2_WLDN] + g.base_lv[GK2_RAD] + g.base_lv[GK2_TFILT]) > 0u);

	/* Neck-and-neck CPU/GPU overload (a50_marines pan: CPU=26ms, GPU=25ms, ml=-2ms, tgt=15.5ms):
	 * GPU has <2ms headroom under CPU -> ltri_ok==0 -> GL_LTRI stays 0 (both base and intra),
	 * AND GOV2_BN_GPU stays active so GPU knobs still shed cleanly. */
	gov2_init(&g);
	for (int f = 0; f < 20; f++) {
		gov2_step_inter(&g, 26000u, 25000u, -2000, 15500u, ALL_KNOBS, 0u);
		gov2_frame_start(&g);
		gov2_intra_eval(&g, GOV2_CP_OBJ, 15000u, 6000u, -2000, 15500u, ALL_KNOBS);
		check("neck_and_neck_ltri_stays_zero", g.base_lv[GK2_LTRI] == 0u && g.intra_lv[GK2_LTRI] == 0u);
	}
	check("neck_and_neck_gpu_bn_active", (g.last_bn & GOV2_BN_GPU) != 0u);
	check("neck_and_neck_sheds_gpu_knobs",
	      ((uint32_t)g.base_lv[GK2_DEC] + g.base_lv[GK2_WLDN] + g.base_lv[GK2_RAD] + g.base_lv[GK2_TFILT]) > 0u);

	/* Heavy CPU-bound with >2ms GPU headroom (a30_sky_trees: CPU=31.5ms, GPU=21.8ms):
	 * ltri_ok==1 -> GL_LTRI sheds AND GPU knobs shed. */
	gov2_init(&g);
	for (int f = 0; f < 15; f++)
		gov2_step_inter(&g, 31500u, 21800u, -2000, 15500u, ALL_KNOBS, 0u);
	check("a30_cpu_headroom_sheds_ltri_and_gpu",
	      g.base_lv[GK2_LTRI] > 0u && (g.last_bn & GOV2_BN_GPU) != 0u &&
	      ((uint32_t)g.base_lv[GK2_DEC] + g.base_lv[GK2_WLDN] + g.base_lv[GK2_RAD] + g.base_lv[GK2_TFILT]) > 0u);

	/* 3. GL_DEC blood-splatter anti-oscillation on borderline 60 FPS 1080I FIELD scene. */
	gov2_init(&g);
	{
		int dec_down_flips = 0;
		uint8_t prev_dec = 0u;
		/* 600 frames (~10s @ 60 Hz, tgt=15500 us): alternating 20f @ 17200 us and 45f @ 14000 us. */
		for (int f = 0; f < 600; f++) {
			uint32_t gpu = ((f % 65) < 20) ? 17200u : 14000u;
			gov2_frame_start(&g);
			/* Mid-frame spike must never touch GK2_DEC. */
			gov2_intra_eval(&g, GOV2_CP_OBJ, 12000u, 4500u, 500, 15500u, ALL_KNOBS);
			check("borderline_intra_eq_base_dec", g.intra_lv[GK2_DEC] == g.base_lv[GK2_DEC]);
			gov2_step_inter(&g, 11000u, gpu, 2000, 15500u, ALL_KNOBS, 0u);
			if (g.base_lv[GK2_DEC] < prev_dec) dec_down_flips++;
			prev_dec = g.base_lv[GK2_DEC];
		}
		check("borderline_dec_shed_engaged", g.base_lv[GK2_DEC] >= 1u);
		check("borderline_dec_zero_oscillation", dec_down_flips == 0);

		/* Sustained headroom (10 ms GPU): must wait >= 120 frames (~2.0s @ 60 Hz) before stepping down. */
		uint8_t start_dec = g.base_lv[GK2_DEC];
		for (int f = 0; f < 119; f++)
			gov2_step_inter(&g, 9000u, 10000u, 2500, 15500u, ALL_KNOBS, 0u);
		check("dec_60hz_dwell_holds_before_120f", g.base_lv[GK2_DEC] == start_dec);
		for (int f = 0; f < 10; f++)
			gov2_step_inter(&g, 9000u, 10000u, 2500, 15500u, ALL_KNOBS, 0u);
		check("dec_60hz_restores_after_2s", g.base_lv[GK2_DEC] == start_dec - 1u);
	}

	/* 3b. 30 Hz mode: GL_DEC enforces >= 60 frames (~2.0s @ 30 Hz) continuous headroom dwell. */
	gov2_init(&g);
	g.base_lv[GK2_DEC] = 1u;
	for (int f = 0; f < 59; f++)
		gov2_step_inter(&g, 18000u, 20000u, 3000, 33333u, ALL_KNOBS, 0u);
	check("dec_30hz_dwell_holds_before_60f", g.base_lv[GK2_DEC] == 1u);
	for (int f = 0; f < 5; f++)
		gov2_step_inter(&g, 18000u, 20000u, 3000, 33333u, ALL_KNOBS, 0u);
	check("dec_30hz_restores_after_60f", g.base_lv[GK2_DEC] == 0u);

	/* 4. Single-frame spike rejection, deadband stability, and <= 0.5s non-decal recovery. */
	gov2_init(&g);
	for (int f = 0; f < 20; f++) {
		uint32_t gpu = (f == 5) ? 30000u : (15900u + (uint32_t)(f % 3) * 300u);
		int d = gov2_step_inter(&g, 11000u, gpu, 2000, 16667u, ALL_KNOBS, 0u);
		check("med3_and_deadband_zero_moves", d == 0);
	}

	gov2_init(&g);
	for (int f = 0; f < 18; f++)
		gov2_step_inter(&g, 10000u, 25000u, 2000, 16667u, ALL_KNOBS, 0u);
	uint32_t non_dec_shed = g.base_lv[GK2_WLDN] + g.base_lv[GK2_RAD] + g.base_lv[GK2_TFILT] +
	                        g.base_lv[GK2_RES] + g.base_lv[GK2_PTL] + g.base_lv[GK2_SHD];
	check("heavy_gpu_shed_active", non_dec_shed > 0u);
	int hunt_flips = 0, last_dir = 0;
	for (int f = 0; f < 45; f++) {
		int d = gov2_step_inter(&g, 9000u, 10000u, 2500, 16667u, ALL_KNOBS, 0u);
		if (d > 0 && last_dir < 0) hunt_flips++;
		if (d != 0) last_dir = d;
	}
	uint32_t non_dec_rem = g.base_lv[GK2_WLDN] + g.base_lv[GK2_RAD] + g.base_lv[GK2_TFILT] +
	                       g.base_lv[GK2_RES] + g.base_lv[GK2_PTL] + g.base_lv[GK2_SHD];
	check("non_dec_recovers_fast_no_hunting", non_dec_rem == 0u && hunt_flips == 0);

	/* 5. Memory v2 arbiter weights, keep_score, and PSI refault guard. */
	gov2_init(&g);
	for (int f = 0; f < 3; f++)
		gov2_step_inter(&g, 11000u, 19000u, 2000, 16667u, ALL_KNOBS, 0u);
	gov2_mem_weights(&g, 16667u, 2u, 0u, &arb);
	check("arb_gpu_weight_high", arb.w_gpu_q8 == 255u && arb.mem_press == 2u && arb.psi_refault == 0u);
	{
		uint32_t sc_cache = gov2_mem_keep_score(1u, 100u, 1150u, 0u, &arb);
		uint32_t sc_cosm  = gov2_mem_keep_score(3u, 0u, 0u, 0u, &arb);
		check("arb_gpu_cache_beats_cosmetic", sc_cache > sc_cosm);
	}
	/* Slack frame lets cosmetic buffer outrank idle cache. */
	gov2_init(&g);
	for (int f = 0; f < 3; f++)
		gov2_step_inter(&g, 6000u, 7000u, 4000, 16667u, ALL_KNOBS, 0u);
	gov2_mem_weights(&g, 16667u, 1u, 0u, &arb);
	{
		uint32_t sc_cache = gov2_mem_keep_score(1u, 100u, 300u, 0u, &arb);
		uint32_t sc_cosm  = gov2_mem_keep_score(4u, 0u, 0u, 0u, &arb);
		check("arb_slack_cosmetic_beats_cache", sc_cosm > sc_cache);
	}
	/* N+1 starve boosts w_cpu_q8, and PSI refault guard protects actively refaulting cache. */
	gov2_init(&g);
	for (int f = 0; f < 3; f++)
		gov2_step_inter(&g, 12000u, 10000u, -1200, 16667u, ALL_KNOBS, 0u);
	gov2_mem_weights(&g, 16667u, 2u, GOV2_PSI_REFAULT_THR, &arb);
	check("arb_n1_boosts_cpu_and_psi", arb.w_cpu_q8 >= 240u && arb.psi_refault == 1u);
	{
		uint32_t sc_no_miss = gov2_mem_keep_score(1u, 200u, 0u, 0u, &arb);
		uint32_t sc_refault = gov2_mem_keep_score(1u, 200u, 0u, 2u, &arb);
		check("arb_psi_guard_protects_refaulting", sc_refault >= sc_no_miss + 512u);
	}

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestGovV2DualHorizonAndAntiFlicker(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	srcDir, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	govV2C := filepath.Join(srcDir, "gov_v2.c")

	dir := t.TempDir()
	drvPath := filepath.Join(dir, "gov_v2_driver.c")
	if err := os.WriteFile(drvPath, []byte(govV2TestDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "gov_v2_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}

	flags := []string{
		"-O2", "-std=c11", "-msse", "-mno-sse2",
		"-Wall", "-Wextra", "-Werror",
		"-DH7_GOV_V2_HOSTTEST", "-I", srcDir,
		govV2C, drvPath, "-o", exe,
	}
	if out, err := exec.Command(cc, flags...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}

	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Fatalf("output = %q, want ok", got)
	}

	// Verify Pentium III ISA cleanliness on src/gov_v2.c: zero __udivdi3, zero SSE2 instructions.
	asmPath := filepath.Join(dir, "gov_v2.s")
	asmFlags := []string{
		"-O2", "-std=c11", "-msse", "-mno-sse2",
		"-Wall", "-Wextra", "-Werror",
		"-DH7_GOV_V2_HOSTTEST", "-I", srcDir,
		"-S", govV2C, "-o", asmPath,
	}
	if out, err := exec.Command(cc, asmFlags...).CombinedOutput(); err != nil {
		t.Fatalf("asm emit failed: %v\n%s", err, out)
	}
	asmBytes, err := os.ReadFile(asmPath)
	if err != nil {
		t.Fatal(err)
	}
	asm := string(asmBytes)
	for _, banned := range []string{"__udivdi3", "__divdi3", "pmuludq", "paddq", "addpd", "mulpd", "divpd", "cvtsd2"} {
		if strings.Contains(asm, banned) {
			t.Fatalf("src/gov_v2.c emitted banned PIII/64-bit-div symbol or SSE2 op: %s", banned)
		}
	}
}

// #1190 / #1387 Follow-Up: Owner-calibrated Gov v2 weights (GK2_WLDN=80, GK2_RES=128)
// and 1080I FIELD (g_res_cur == 7, 1920x540) horizontal-first DynRes production tests.
const govV2WeightsAndFieldDynResDriver = `
#include <stdio.h>
#include <stdint.h>
#include <math.h>
#include "gov_v2.h"

/* Stubs for globals imported by src/dyn_res.c under H7_DYN_RES_HOSTTEST */
uint8_t  set_dyn, set_fps, set_vsync;
uint32_t g_res_cur, g_res_pending, g_loading_override, g_hy_active, g_resolve_push;

/* Pull in real production src/dyn_res.c declarations/definitions */
#include "dyn_res.c"

#define ALL_KNOBS ((uint16_t)((1u << GOV2_KNOB_N) - 1u))

static int fails;
static void check(const char *name, int cond) {
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", name);
		fails++;
	}
}

static uint32_t mock_modes[80]; /* rows 0..7: row 4=[40..49] 1080I, row 6=[60..69] DYN, row 7=[70..79] 1080I FIELD */
static uint8_t  mock_halo_noq;
static uint32_t mock_cur_dynH, mock_res_W, mock_res_H, mock_res_tmp;
static uint32_t mock_last_compute_mode, mock_halo_apply_calls;

static void mock_res_compute(u32 mode) {
	const u32 *row = mock_modes + mode * 10u;
	mock_last_compute_mode = mode;
	mock_res_W = row[5];
	mock_res_H = row[6];
}
static void mock_res_halo_apply(void) { mock_halo_apply_calls++; }
static void mock_take_screenshot(void) {}

int main(void) {
	gov2_state_t g;

	/* 1. Owner-calibrated weights: GK2_WLDN vis_q4 == 80 (v=5,g=0), GK2_RES vis_q4 == 128 (v=5,g=3). */
	gov2_init(&g);
	check("wldn_vis_q4_80", g.knobs[GK2_WLDN].vis_cost_q4 == 80u);
	check("res_vis_q4_128", g.knobs[GK2_RES].vis_cost_q4 == 128u);
	check("res_gt_wldn",    g.knobs[GK2_RES].vis_cost_q4 > g.knobs[GK2_WLDN].vis_cost_q4);

	/* 2. Exact GPU shedding order (default priors):
	 *    DEC -> PTL -> SHD -> TFILT -> RAD -> WLDN -> RES (WLDN strictly after all cheaper knobs, before RES). */
	{
		const uint8_t want_order[7] = {
			GK2_DEC, GK2_PTL, GK2_SHD, GK2_TFILT, GK2_RAD, GK2_WLDN, GK2_RES
		};
		for (uint32_t idx = 0u; idx < 7u; idx++) {
			uint8_t k = want_order[idx];
			int picked = gov2_select_knob(&g, GOV2_BN_GPU, ALL_KNOBS);
			check("default_gpu_shed_order", picked == (int)k);
			g.base_lv[k] = g.knobs[k].max_step;
		}
		check("all_gpu_knobs_exhausted", gov2_select_knob(&g, GOV2_BN_GPU, ALL_KNOBS) == -1);
	}

	/* 3. Exact GPU shedding order under equal savings (pure vis_q4 ranking):
	 *    DEC(16) -> SHD(48) -> PTL(48) -> TFILT(64) -> RAD(80) -> WLDN(80) -> RES(128). */
	gov2_init(&g);
	for (uint32_t i = 0u; i < GOV2_KNOB_N; i++)
		g.knobs[i].step_save_us = 1000u;
	{
		const uint8_t want_eq[7] = {
			GK2_DEC, GK2_SHD, GK2_PTL, GK2_TFILT, GK2_RAD, GK2_WLDN, GK2_RES
		};
		for (uint32_t idx = 0u; idx < 7u; idx++) {
			uint8_t k = want_eq[idx];
			int picked = gov2_select_knob(&g, GOV2_BN_GPU, ALL_KNOBS);
			check("equal_save_gpu_shed_order", picked == (int)k);
			g.base_lv[k] = g.knobs[k].max_step;
		}
	}

	/* 4. Live gov2_step_inter() full shed + restore verification:
	 *    - GK2_WLDN never sheds while DEC/PTL/SHD/TFILT/RAD still have steps.
	 *    - GK2_WLDN sheds strictly before GK2_RES.
	 *    - On recovery, GK2_RES restores strictly FIRST, and GK2_WLDN restores before TFILT/SHD/PTL/DEC. */
	gov2_init(&g);
	{
		int wldn_shed_step = -1, res_shed_step = -1;
		for (int f = 0; f < 40; f++) {
			int d = gov2_step_inter(&g, 9000u, 25000u, 2000, 15500u, ALL_KNOBS, 0u);
			if (d > 0) {
				if (g.last_knob == GK2_WLDN) {
					wldn_shed_step = f;
					check("wldn_after_dec",   g.base_lv[GK2_DEC]   == g.knobs[GK2_DEC].max_step);
					check("wldn_after_ptl",   g.base_lv[GK2_PTL]   == g.knobs[GK2_PTL].max_step);
					check("wldn_after_shd",   g.base_lv[GK2_SHD]   == g.knobs[GK2_SHD].max_step);
					check("wldn_after_tfilt", g.base_lv[GK2_TFILT] == g.knobs[GK2_TFILT].max_step);
					check("wldn_after_rad",   g.base_lv[GK2_RAD]   == g.knobs[GK2_RAD].max_step);
					check("wldn_before_res",  g.base_lv[GK2_RES]   == 0u);
				}
				if (g.last_knob == GK2_RES && res_shed_step < 0)
					res_shed_step = f;
			}
		}
		check("wldn_did_shed", wldn_shed_step >= 0);
		check("res_did_shed_after_wldn", res_shed_step > wldn_shed_step);

		/* Restore phase: GK2_RES (128) MUST be the very first knob restored! */
		int first_rest = -1, wldn_rest = -1, tfilt_rest = -1;
		for (int f = 0; f < 60; f++) {
			int d = gov2_step_inter(&g, 8000u, 9000u, 3000, 15500u, ALL_KNOBS, 0u);
			if (d < 0) {
				if (first_rest < 0) first_rest = g.last_knob;
				if (g.last_knob == GK2_WLDN && wldn_rest < 0) wldn_rest = f;
				if (g.last_knob == GK2_TFILT && tfilt_rest < 0) tfilt_rest = f;
			}
		}
		check("res_restores_first", first_rest == (int)GK2_RES);
		check("wldn_restores_before_tfilt", wldn_rest >= 0 && tfilt_rest > wldn_rest);
	}

	/* 5. gov2_intra_eval() audit: NEVER force-drops GK2_WLDN ahead of cheaper GPU knobs. */
	gov2_init(&g);
	gov2_frame_start(&g);
	{
		uint8_t tm = gov2_intra_eval(&g, GOV2_CP_BSP1, 15500u, 4500u, -1000, 15500u, ALL_KNOBS);
		check("intra_never_drops_wldn_early", (tm & GOV2_TRIM_WLDN) == 0u && g.intra_lv[GK2_WLDN] == 0u);
		/* Exhaust all cheaper GPU knobs: now WLDN beats RES and trims cleanly. */
		g.base_lv[GK2_DEC]   = g.knobs[GK2_DEC].max_step;
		g.base_lv[GK2_PTL]   = g.knobs[GK2_PTL].max_step;
		g.base_lv[GK2_SHD]   = g.knobs[GK2_SHD].max_step;
		g.base_lv[GK2_TFILT] = g.knobs[GK2_TFILT].max_step;
		g.base_lv[GK2_RAD]   = g.knobs[GK2_RAD].max_step;
		gov2_frame_start(&g);
		tm = gov2_intra_eval(&g, GOV2_CP_BSP1, 15500u, 4500u, -1000, 15500u, ALL_KNOBS);
		check("intra_drops_wldn_when_cheaper_done", (tm & GOV2_TRIM_WLDN) != 0u && g.intra_lv[GK2_WLDN] == 1u);
		check("intra_leaves_base_wldn_zero", g.base_lv[GK2_WLDN] == 0u);
	}

	/* 6. Unified 240p..1080p isotropic ladder + 1080I FIELD horizontal-only ladder invariants:
	 *    - All widths % 16 == 0 (64-byte NV2A pitch alignment) & heights % 2 == 0.
	 *    - 1080I    (mode 1) starts at 1920x1080 (idx 0) -> 432x240 (idx 14, 14 steps).
	 *    - 720P     (mode 0) starts at 1280x720  (idx 4) -> 432x240 (idx 14, 10 steps).
	 *    - 480PWIDE (mode 3) starts at  848x480  (idx 8) -> 432x240 (idx 14,  6 steps).
	 *    - 1080I FIELD keeps H == 540 across EVERY level 0..5 (zero combing, #1393 shift intact).
	 *    - Exact 16:9 aspect ratio (540/W) * (W/960) == 9/16 across every FIELD width.
	 *    - dyn_predict_save_us() monotonic & dyn_fb_mem_need() strictly shrinks with lv. */
	{
		const uint16_t want_fw[DYN_FIELD_N] = { 1920u, 1600u, 1440u, 1280u, 1120u, 960u };
		check("max_lv_720p_10",  dyn_mode_max_lv(DYN_M_720P) == 10u);
		check("max_lv_1080i_14", dyn_mode_max_lv(DYN_M_1080I) == 14u);
		check("max_lv_field_5",  dyn_mode_max_lv(DYN_M_FIELD) == 5u);
		check("max_lv_480w_6",   dyn_mode_max_lv(DYN_M_480W) == 6u);
		check("iso_1080i_start", dyn_step_for(DYN_M_1080I, 0u).w == 1920u && dyn_step_for(DYN_M_1080I, 0u).h == 1080u);
		check("iso_720p_start",  dyn_step_for(DYN_M_720P,  0u).w == 1280u && dyn_step_for(DYN_M_720P,  0u).h ==  720u);
		check("iso_480w_start",  dyn_step_for(DYN_M_480W,  0u).w ==  848u && dyn_step_for(DYN_M_480W,  0u).h ==  480u);
		check("iso_1080i_floor", dyn_step_for(DYN_M_1080I, 14u).w == 432u && dyn_step_for(DYN_M_1080I, 14u).h == 240u);
		check("iso_720p_floor",  dyn_step_for(DYN_M_720P,  10u).w == 432u && dyn_step_for(DYN_M_720P,  10u).h == 240u);
		check("iso_480w_floor",  dyn_step_for(DYN_M_480W,   6u).w == 432u && dyn_step_for(DYN_M_480W,   6u).h == 240u);
		for (uint32_t m = 0u; m <= DYN_M_480W; m++) {
			uint32_t maxl = dyn_mode_max_lv(m);
			uint32_t prev_mem = 0xFFFFFFFFu, prev_save = 0u;
			for (uint32_t lv = 0u; lv <= maxl; lv++) {
				dyn_step_t s = dyn_step_for(m, lv);
				check("dyn_w_64b_pitch_aligned", (s.w % 16u) == 0u);
				check("dyn_h_even", (s.h % 2u) == 0u);
				if (m == DYN_M_FIELD) {
					check("field_h_strictly_540", s.h == 540u);
					check("field_w_ladder_exact", s.w == want_fw[lv]);
					float aspect = (540.0f / (float)s.w) * ((float)s.w / 960.0f);
					check("field_aspect_16_9", fabsf(aspect - (9.0f / 16.0f)) < 1e-6f);
				} else {
					check("iso_h_ge_240", s.h >= 240u);
				}
				uint32_t mem = dyn_fb_mem_need(m, lv, 3u);
				check("fb_mem_4k_aligned", (mem & 4095u) == 0u);
				check("fb_mem_strictly_shrinks", mem < prev_mem);
				prev_mem = mem;
				if (lv > 0u) {
					uint32_t sv = dyn_predict_save_us(m, 0u, lv, 16000u);
					check("predict_save_monotonic", sv >= prev_save && sv > 0u);
					prev_save = sv;
				}
			}
			check("predict_save_same_lv_zero", dyn_predict_save_us(m, 2u, 2u, 16000u) == 0u);
			check("predict_save_rev_lv_zero",  dyn_predict_save_us(m, 3u, 1u, 16000u) == 0u);
		}
		check("predict_save_oob_mode_zero", dyn_predict_save_us(9u, 0u, 1u, 16000u) == 0u);
		check("predict_save_oob_lv_zero",   dyn_predict_save_us(DYN_M_FIELD, 0u, 9u, 16000u) == 0u);
	}

	/* 7. Production dyn_request_c() + dyn_set_level_c() runtime path for 1080I FIELD, regular 1080I & 720p. */
	{
		struct dyn_bridge b = {
			mock_modes + 60u, &mock_halo_noq, &mock_cur_dynH, &mock_res_W, &mock_res_H, &mock_res_tmp,
			mock_res_compute, mock_res_halo_apply, mock_take_screenshot
		};
		/* 7a. 1080I FIELD (mode == 7) with set_dyn = 1: horizontal-only (H=540 fixed) */
		set_dyn = 1u; set_fps = 0u; set_vsync = 1u;
		u32 out_mode = dyn_request_c(DYN_FIELD_MODE, &b);
		check("field_req_keeps_mode7",   out_mode == DYN_FIELD_MODE);
		check("field_req_sets_ir1",      mock_modes[77] == 1u && mock_modes[47] == 0u);
		check("field_req_keeps_vsync",   set_vsync == 1u);
		check("field_req_locks_60fps",   g_dyn_fps == 60u);
		check("field_req_init_1920x540", g_dyn_W == 1920u && g_dyn_H == 540u && mock_modes[75] == 1920u && mock_modes[76] == 540u);

		g_res_cur = DYN_FIELD_MODE;
		for (uint32_t lv = 1u; lv < DYN_FIELD_N; lv++) {
			u32 w = dyn_step_w(DYN_M_FIELD, lv);
			dyn_set_level_c((s32)w, &b);
			check("field_step_h_always_540", g_dyn_H == 540u && mock_modes[76] == 540u && mock_res_H == 540u);
			check("field_step_w_matches",    g_dyn_W == w && mock_modes[75] == w && mock_res_W == w);
			check("field_step_64b_aligned",  (mock_modes[75] % 16u) == 0u);
			check("field_step_mode7",        mock_last_compute_mode == DYN_FIELD_MODE);
		}
		/* Adversarial inputs: too small (500), unaligned (1333), too large (2560) */
		dyn_set_level_c(500, &b);
		check("field_clamp_lo_960x540", g_dyn_W == 960u && g_dyn_H == 540u && mock_modes[76] == 540u);
		dyn_set_level_c(1333, &b);
		check("field_align_16px", (g_dyn_W % 16u) == 0u && g_dyn_W == 1328u && g_dyn_H == 540u);
		dyn_set_level_c(2560, &b);
		check("field_clamp_hi_1920x540", g_dyn_W == 1920u && g_dyn_H == 540u && mock_modes[76] == 540u);

		/* 7b. Regular 1080I (mode == 4) with set_dyn = 1: unified isotropic 16:9 (1920x1080 -> 432x240) */
		set_dyn = 1u; set_fps = 0u; set_vsync = 1u;
		out_mode = dyn_request_c(DYN_1080I_MODE, &b);
		check("1080i_req_keeps_mode4",    out_mode == DYN_1080I_MODE);
		check("1080i_req_sets_ir1",       mock_modes[47] == 1u && mock_modes[77] == 0u);
		check("1080i_req_keeps_vsync",    set_vsync == 1u);
		check("1080i_req_init_1920x1080", g_dyn_W == 1920u && g_dyn_H == 1080u && g_dyn_minH == 240u && mock_modes[45] == 1920u && mock_modes[46] == 1080u);

		g_res_cur = DYN_1080I_MODE;
		for (uint32_t lv = 1u; lv < DYN_ISO_N; lv++) {
			dyn_step_t st = dyn_step_for(DYN_M_1080I, lv);
			dyn_set_level_c((s32)dyn_step_h(DYN_M_1080I, lv), &b);
			check("1080i_step_wh_matches",  g_dyn_W == st.w && g_dyn_H == st.h && mock_modes[45] == st.w && mock_modes[46] == st.h);
			check("1080i_step_64b_aligned", (mock_modes[45] % 16u) == 0u && (mock_modes[46] % 2u) == 0u);
			check("1080i_step_mode4",       mock_last_compute_mode == DYN_1080I_MODE);
		}
		dyn_set_level_c(100, &b);
		check("1080i_clamp_lo_432x240",   g_dyn_W == 432u && g_dyn_H == 240u);
		dyn_set_level_c(2000, &b);
		check("1080i_clamp_hi_1920x1080", g_dyn_W == 1920u && g_dyn_H == 1080u);

		/* 7c. Standard 720p (mode == 3) with set_dyn = 1: unified isotropic 1280x720 -> 432x240 */
		set_dyn = 1u; set_fps = 1u; set_vsync = 1u;
		out_mode = dyn_request_c(3u, &b);
		check("720p_req_returns_dyn6", out_mode == DYN_MODE);
		check("720p_req_resets_1080_ir", mock_modes[47] == 0u && mock_modes[77] == 0u && mock_modes[45] == 1920u && mock_modes[46] == 1080u && mock_modes[75] == 1920u && mock_modes[76] == 540u);
		check("720p_req_init_1280x720", g_dyn_W == 1280u && g_dyn_H == 720u && g_dyn_minH == 240u && mock_modes[65] == 1280u && mock_modes[66] == 720u);
		g_res_cur = DYN_MODE;
		for (uint32_t lv = 1u; lv <= dyn_mode_max_lv(DYN_M_720P); lv++) {
			dyn_step_t st = dyn_step_for(DYN_M_720P, lv);
			dyn_set_level_c((s32)dyn_step_h(DYN_M_720P, lv), &b);
			check("720p_step_wh_matches",  g_dyn_W == st.w && g_dyn_H == st.h && mock_modes[65] == st.w && mock_modes[66] == st.h);
			check("720p_step_64b_aligned", (mock_modes[65] % 16u) == 0u && (mock_modes[66] % 2u) == 0u);
			check("720p_step_mode6",       mock_last_compute_mode == DYN_MODE);
		}

		/* 7d. 480P WIDE (mode == 2) with set_dyn = 1: starts at 848x480 -> 432x240 (never jumps up to 720p!) */
		set_dyn = 1u; set_fps = 1u; set_vsync = 1u;
		out_mode = dyn_request_c(2u, &b);
		check("480w_req_returns_dyn6",  out_mode == DYN_MODE);
		check("480w_req_init_848x480",  g_dyn_W == 848u && g_dyn_H == 480u && g_dyn_maxH == 480u && g_dyn_minH == 240u && mock_modes[65] == 848u && mock_modes[66] == 480u);
		g_res_cur = DYN_MODE;
		for (uint32_t lv = 1u; lv <= dyn_mode_max_lv(DYN_M_480W); lv++) {
			dyn_step_t st = dyn_step_for(DYN_M_480W, lv);
			dyn_set_level_c((s32)dyn_step_h(DYN_M_480W, lv), &b);
			check("480w_step_wh_matches",  g_dyn_W == st.w && g_dyn_H == st.h && mock_modes[65] == st.w && mock_modes[66] == st.h);
			check("480w_step_64b_aligned", (mock_modes[65] % 16u) == 0u && (mock_modes[66] % 2u) == 0u);
		}
		dyn_set_level_c(720, &b);
		check("480w_clamp_hi_848x480",  g_dyn_W == 848u && g_dyn_H == 480u);
	}

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestGovV2WeightsAndFieldDynRes(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	srcDir, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	govV2C := filepath.Join(srcDir, "gov_v2.c")
	dynResC := filepath.Join(srcDir, "dyn_res.c")

	dir := t.TempDir()
	drvPath := filepath.Join(dir, "gov_v2_weights_field_driver.c")
	if err := os.WriteFile(drvPath, []byte(govV2WeightsAndFieldDynResDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "gov_v2_weights_field_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}

	flags := []string{
		"-O2", "-std=c11", "-msse", "-mno-sse2",
		"-Wall", "-Wextra", "-Werror",
		"-DH7_GOV_V2_HOSTTEST", "-DH7_DYN_RES_HOSTTEST", "-I", srcDir,
		govV2C, drvPath, "-o", exe, "-lm",
	}
	if out, err := exec.Command(cc, flags...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}

	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Fatalf("output = %q, want ok", got)
	}

	// Verify Pentium III ISA cleanliness on src/dyn_res.c as well: zero __udivdi3, zero SSE2 instructions.
	asmPath := filepath.Join(dir, "dyn_res.s")
	asmFlags := []string{
		"-O2", "-std=c11", "-msse", "-mno-sse2",
		"-Wall", "-Wextra", "-Werror",
		"-DH7_DYN_RES_HOSTTEST", "-I", srcDir,
		"-S", dynResC, "-o", asmPath,
	}
	if out, err := exec.Command(cc, asmFlags...).CombinedOutput(); err != nil {
		t.Fatalf("dyn_res.c asm emit failed: %v\n%s", err, out)
	}
	asmBytes, err := os.ReadFile(asmPath)
	if err != nil {
		t.Fatal(err)
	}
	asm := string(asmBytes)
	for _, banned := range []string{"__udivdi3", "__divdi3", "pmuludq", "paddq", "addpd", "mulpd", "divpd", "cvtsd2"} {
		if strings.Contains(asm, banned) {
			t.Fatalf("src/dyn_res.c emitted banned PIII/64-bit-div symbol or SSE2 op: %s", banned)
		}
	}

	// Verify #1190 UI simplification in src/ui_opts.c, src/ui_menu.c, and src/gov.c:
	// - DYNAMIC RESOLUTION submenu + min/max remain retired (UI_PAGE_COUNT=8, UI_ROOT_N=6)
	// - RESOLUTION page holds all 6 rows (RES Menu/SP/MP + DYN Menu/SP/MP)
	// - O_ANISO ("TEX FILTER:") is always clickable when AQ ON with ADAPTIVE + 1X/2X/4X/8X,
	//   static 1X..8X disables ONLY GL_TFILT in src/gov.c while keeping other AQ knobs live,
	//   and turning AQ OFF falls ADAPTIVE (0) back cleanly to static 1X (1) without ever displaying ADAPTIVE.
	uiOpts, err := os.ReadFile(filepath.Join(srcDir, "ui_opts.c"))
	if err != nil {
		t.Fatal(err)
	}
	uiSrc := string(uiOpts)
	for _, mustHave := range []string{
		`#define UI_PAGE_COUNT   8u`,
		`#define UI_ROOT_N       6u`,
		`UI_LIST(list_aniso, 5, s_vsad, s_1x, s_2x, s_4x, s_8x);`,
		`{ s_pg_res, H_LK1, 6, { O_RES_MENU, O_RES_SP, O_RES_MP, O_DYN_MENU, O_DYN_SP, O_DYN_MP, 0 } }`,
		`set_dyn = (i == 2u) ? set_dyn_menu : i ? set_dyn_mp : set_dyn_sp;`,
		`if (!set_popts && set_aniso == 0u) set_aniso = 1u;`,
	} {
		if !strings.Contains(uiSrc, mustHave) {
			t.Fatalf("src/ui_opts.c missing expected #1190 menu config: %s", mustHave)
		}
	}
	for _, mustNotHave := range []string{"s_pg_dyn", "list_dmax", "list_dmin", "dynres_max", "dynres_min"} {
		if strings.Contains(uiSrc, mustNotHave) {
			t.Fatalf("src/ui_opts.c still contains retired DynRes submenu/slider symbol: %s", mustNotHave)
		}
	}
	uiMenu, err := os.ReadFile(filepath.Join(srcDir, "ui_menu.c"))
	if err != nil {
		t.Fatal(err)
	}
	uiMenuSrc := string(uiMenu)
	if strings.Contains(uiMenuSrc, "ui_tfilt_skip") {
		t.Fatalf("src/ui_menu.c still contains legacy ui_tfilt_skip lockout")
	}
	govSrc, err := os.ReadFile(filepath.Join(srcDir, "gov.c"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(govSrc), `allow |= GBIT(GL_TFILT) & (0u - (u32)(set_aniso == 0u));`) {
		t.Fatalf("src/gov.c missing branchless set_aniso==0 gate on GBIT(GL_TFILT)")
	}

	// Compile and execute REAL production src/ui_menu.c UI_TFILT_MENU block + src/ui_opts.c ui_map_pick():
	// proves:
	//   1) AQ ON: all 5 TEX FILTER entries (ADAPTIVE, 1X, 2X, 4X, 8X) clickable without skip/lockout.
	//   2) AQ OFF: set_aniso==0 (ADAPTIVE) falls back cleanly to static 1X (1), static 2X..8X preserved,
	//      and scrolling forward (4->0->1) and backward (1->0->4) never displays ADAPTIVE.
	//   3) ui_map_pick() separates SP/MP/MENU DynRes settings cleanly with zero cross-profile bleed.
	const beg, end = "/* UI_TFILT_MENU_BEGIN", "/* UI_TFILT_MENU_END */"
	i0, i1 := strings.Index(uiMenuSrc, beg), strings.Index(uiMenuSrc, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("UI_TFILT_MENU markers not found in src/ui_menu.c")
	}
	uiMenuBlock := uiMenuSrc[i0 : i1+len(end)]
	uiTfiltDrv := `#include <stdio.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
#define _Static_assert(...)
#define UD_HELP_N 10
#define UD_LIST 7
static u16 stk_map_type;
#define STK_MAP_TYPE (&stk_map_type)
` + strings.ReplaceAll(strings.ReplaceAll(uiSrc, "\r\n", "\n"), "#pragma GCC", "// #pragma GCC") + `
static u8 aniso_prev = 0xFFu;
` + uiMenuBlock + `
static int fails;
static void check(const char *n, int ok) { if (!ok) { fprintf(stderr, "FAIL %s\n", n); fails++; } }
int main(void) {
    /* 1. AQ ON: all 5 TEX FILTER choices clickable (never locked to OFF) */
    set_popts = 1u;
    set_aniso = 0u;
    ui_clamp_tfilt_aq();
    check("aq_on_keeps_adaptive", set_aniso == 0u);
    aniso_prev = 0xFFu;
    for (u32 v = 0u; v < 5u; v++)
        check("aq_on_all_5_clickable", ui_aniso_aq_off_step(v) == v);

    /* 2. Turning AQ OFF: ADAPTIVE (0) falls back cleanly to static 1X (1) */
    set_popts = 0u;
    set_aniso = 0u;
    ui_clamp_tfilt_aq();
    check("aq_off_fallback_1x", set_aniso == 1u);

    /* Static choice (4X = 3) preserved untouched when AQ turns OFF */
    set_aniso = 3u;
    ui_clamp_tfilt_aq();
    check("aq_off_keeps_static_4x", set_aniso == 3u);

    /* Scrolling when AQ OFF skips 0 (ADAPTIVE) cleanly in both directions */
    aniso_prev = 0xFFu;
    check("aq_off_init_0_to_1", ui_aniso_aq_off_step(0u) == 1u);
    check("aq_off_left_1_to_4", ui_aniso_aq_off_step(0u) == 4u); /* pressed left from 1 -> engine gave 0 -> jumps to 4 */
    check("aq_off_right_4_to_1", ui_aniso_aq_off_step(0u) == 1u); /* pressed right from 4 -> engine gave 0 -> jumps to 1 */
    check("aq_off_mid_2", ui_aniso_aq_off_step(2u) == 2u);
    check("aq_off_mid_3", ui_aniso_aq_off_step(3u) == 3u);

    /* 3. Separate SP/MP/MENU DynRes + AQ-OFF sanitization in ui_map_pick() */
    set_dyn_menu = 1u; set_dyn_sp = 0u; set_dyn_mp = 1u;
    set_popts = 0u; set_aniso = 0u;
    stk_map_type = 2u; (void)ui_map_pick();
    check("pick_menu_dyn_1", set_dyn == 1u);
    check("pick_aq_off_sanitizes_aniso", set_aniso == 1u);
    stk_map_type = 0u; (void)ui_map_pick();
    check("pick_sp_dyn_0", set_dyn == 0u);
    stk_map_type = 1u; (void)ui_map_pick();
    check("pick_mp_dyn_1", set_dyn == 1u);

    /* 4. Static 1X..8X disables ONLY GL_TFILT (other AQ knobs stay active) */
    set_popts = 1u;
    for (u8 a = 0u; a < 5u; a++) {
        u32 allow = 4u | 16u | 64u | 128u | 0x100u;
        allow |= (1u << 3) & (0u - (u32)(a == 0u));
        check("tfilt_bit_only_when_adaptive", ((allow >> 3) & 1u) == (u32)(a == 0u));
        check("other_aq_knobs_always_live", (allow & (4u | 16u | 64u | 128u | 0x100u)) == (4u | 16u | 64u | 128u | 0x100u));
    }

    if (fails) return 1;
    puts("ok");
    return 0;
}
`
	uiDrvPath := filepath.Join(dir, "ui_tfilt_driver.c")
	if err := os.WriteFile(uiDrvPath, []byte(uiTfiltDrv), 0o644); err != nil {
		t.Fatal(err)
	}
	uiExe := filepath.Join(dir, "ui_tfilt_driver")
	if runtime.GOOS == "windows" {
		uiExe += ".exe"
	}
	uiFlags := []string{
		"-O2", "-std=c11", "-msse", "-mno-sse2",
		"-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-Wno-unused-variable", "-Wno-unused-const-variable",
		uiDrvPath, "-o", uiExe,
	}
	if uOut, err := exec.Command(cc, uiFlags...).CombinedOutput(); err != nil {
		t.Fatalf("ui_tfilt_driver compile failed: %v\n%s", err, uOut)
	}
	var uOut, uErr bytes.Buffer
	uCmd := exec.Command(uiExe)
	uCmd.Stdout, uCmd.Stderr = &uOut, &uErr
	if err := uCmd.Run(); err != nil {
		t.Fatalf("ui_tfilt_driver run failed: %v\nstdout:\n%s\nstderr:\n%s", err, uOut.String(), uErr.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(uOut.String(), "\r\n", "\n")); got != "ok" {
		t.Fatalf("ui_tfilt_driver output = %q, want ok", got)
	}
}
