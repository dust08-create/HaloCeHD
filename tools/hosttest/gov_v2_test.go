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
		uint8_t tm3 = gov2_intra_eval(&g, GOV2_CP_BSP1, 15000u, 4000u, 500, 16667u, ALL_KNOBS);
		check("cp_bsp1_trims_wldn", (tm3 & GOV2_TRIM_WLDN) != 0u && g.intra_lv[GK2_WLDN] == 1u);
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
