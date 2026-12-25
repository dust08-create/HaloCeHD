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

// #477 Backbone Phase B4a2: host test for src/gov_contract.h, the
// standalone `governor` lever & plan contract header (backbone.md §3.5).
// Compiles a small C harness against the real header with the strict
// layer flags and verifies pinned layout sizes/offsets (for Phase B4b
// ASM glue), enum exhaustiveness (switches with no default under
// -Wswitch-enum), and fail-closed validation edge cases.

const govContractDriver = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include "gov_contract.h"
static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
/* Exhaustiveness: no default arm, so -Wswitch-enum -Werror fails the
 * compile if an enumerator is ever added without updating here. */
static uint32_t lev_tag(gov_lever_id_t v) {
	switch (v) {
	case GOV_LEV_RAD: return 10;
	case GOV_LEV_DEC: return 11;
	case GOV_LEV_RES: return 12;
	case GOV_LEV_SHD: return 13;
	case GOV_LEV_GEAA: return 14;
	case GOV_LEV_PTL: return 16;
	case GOV_LEV_TL: return 17;
	case GOV_LEV_AI: return 18;
	}
	return 0;
}
static uint32_t shed_tag(gov_shed_reason_t v) {
	switch (v) {
	case GOV_SHED_NONE: return 30;
	case GOV_SHED_GPU_BOUND: return 31;
	case GOV_SHED_CPU_BOUND: return 32;
	case GOV_SHED_MEM_PRESSURE: return 33;
	}
	return 0;
}
static gov_lever_cfg_t good_cfg(uint8_t id) {
	gov_lever_cfg_t c;
	c.lever_id = id;
	c.max_step = 3;
	c.current_step = 0;
	c.shed_reason = (uint8_t)GOV_SHED_NONE;
	c.visual_weight = 1;
	c.gameplay_weight = 0;
	c.est_saving_us = 400;
	c.flags = 0;
	return c;
}
static gov_plan_t good_plan(void) {
	gov_plan_t p;
	uint8_t i;
	p.seq = 1;
	p.frame_id = 42;
	p.target_frame_us = 16666;
	p.res_target_w = 1280;
	p.res_target_h = 720;
	p.active_shed_reason = (uint8_t)GOV_SHED_NONE;
	p.mem_pressure = 0;
	p.lever_count = 2;
	p.reserved = 0;
	for (i = 0; i < (uint8_t)GOV_LEVER_COUNT; i++) {
		p.levers[i] = good_cfg(i);
	}
	return p;
}
int main(void) {
	gov_lever_cfg_t c;
	gov_plan_t p;

	/* layout: sizes, alignments, pinned ASM-readable offsets */
	eq("cfg_sz", (uint32_t)sizeof(gov_lever_cfg_t), 16);
	eq("plan_sz", (uint32_t)sizeof(gov_plan_t), 152);
	eq("cfg_align", (uint32_t)_Alignof(gov_lever_cfg_t), 4);
	eq("plan_align", (uint32_t)_Alignof(gov_plan_t), 4);
	eq("cfg_id_off", (uint32_t)offsetof(gov_lever_cfg_t, lever_id), 0);
	eq("cfg_max_off", (uint32_t)offsetof(gov_lever_cfg_t, max_step), 1);
	eq("cfg_cur_off", (uint32_t)offsetof(gov_lever_cfg_t, current_step), 2);
	eq("cfg_reason_off", (uint32_t)offsetof(gov_lever_cfg_t, shed_reason), 3);
	eq("cfg_vis_off", (uint32_t)offsetof(gov_lever_cfg_t, visual_weight), 4);
	eq("cfg_game_off", (uint32_t)offsetof(gov_lever_cfg_t, gameplay_weight), 6);
	eq("cfg_save_off", (uint32_t)offsetof(gov_lever_cfg_t, est_saving_us), 8);
	eq("cfg_flags_off", (uint32_t)offsetof(gov_lever_cfg_t, flags), 12);
	eq("plan_seq_off", (uint32_t)offsetof(gov_plan_t, seq), 0);
	eq("plan_frame_off", (uint32_t)offsetof(gov_plan_t, frame_id), 4);
	eq("plan_tgt_off", (uint32_t)offsetof(gov_plan_t, target_frame_us), 8);
	eq("plan_rw_off", (uint32_t)offsetof(gov_plan_t, res_target_w), 12);
	eq("plan_rh_off", (uint32_t)offsetof(gov_plan_t, res_target_h), 16);
	eq("plan_reason_off", (uint32_t)offsetof(gov_plan_t, active_shed_reason), 20);
	eq("plan_mem_off", (uint32_t)offsetof(gov_plan_t, mem_pressure), 21);
	eq("plan_lcnt_off", (uint32_t)offsetof(gov_plan_t, lever_count), 22);
	eq("plan_res_off", (uint32_t)offsetof(gov_plan_t, reserved), 23);
	eq("plan_levers_off", (uint32_t)offsetof(gov_plan_t, levers), 24);

	/* enum values are dense from 0 and switches cover every arm */
	eq("lev_count", (uint32_t)GOV_LEVER_COUNT, 8);
	eq("lev_rad", (uint32_t)GOV_LEV_RAD, 0);
	eq("lev_ptl", (uint32_t)GOV_LEV_PTL, 5);
	eq("lev_tl", (uint32_t)GOV_LEV_TL, 6);
	eq("lev_ai", (uint32_t)GOV_LEV_AI, 7);
	eq("shed_none", (uint32_t)GOV_SHED_NONE, 0);
	eq("shed_mem", (uint32_t)GOV_SHED_MEM_PRESSURE, 3);
	eq("lev_tag", lev_tag(GOV_LEV_SHD), 13);
	eq("shed_tag", shed_tag(GOV_SHED_MEM_PRESSURE), 33);

	/* valid lever cfg shapes */
	c = good_cfg((uint8_t)GOV_LEV_RES);
	eq("cfg_valid_full", (uint32_t)gov_lever_cfg_valid(&c), 1);
	c.current_step = c.max_step;
	c.shed_reason = (uint8_t)GOV_SHED_GPU_BOUND;
	eq("cfg_valid_at_max", (uint32_t)gov_lever_cfg_valid(&c), 1);
	c = good_cfg((uint8_t)GOV_LEV_AI);
	c.max_step = 0; c.current_step = 0;
	c.visual_weight = 0; c.gameplay_weight = 5;
	eq("cfg_valid_max_zero", (uint32_t)gov_lever_cfg_valid(&c), 1);

	/* fail-closed lever cfg shapes */
	eq("cfg_null", (uint32_t)gov_lever_cfg_valid(NULL), 0);
	c = good_cfg((uint8_t)(GOV_LEV_AI + 1));
	eq("cfg_id_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_DEC);
	c.shed_reason = (uint8_t)(GOV_SHED_MEM_PRESSURE + 1);
	eq("cfg_reason_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_PTL);
	c.current_step = c.max_step + 1;
	eq("cfg_step_gt_max", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_RES);
	c.visual_weight = 6;
	eq("cfg_visual_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);
	c = good_cfg((uint8_t)GOV_LEV_AI);
	c.gameplay_weight = 6;
	eq("cfg_gameplay_oob", (uint32_t)gov_lever_cfg_valid(&c), 0);

	/* valid plan shapes */
	p = good_plan();
	eq("plan_valid", (uint32_t)gov_plan_valid(&p), 1);
	eq("plan_not_shedding", (uint32_t)gov_plan_is_shedding(&p), 0);
	p.res_target_w = 0; p.res_target_h = 0;
	eq("plan_valid_res_zero", (uint32_t)gov_plan_valid(&p), 1);
	p = good_plan(); p.lever_count = 0;
	eq("plan_valid_no_levers", (uint32_t)gov_plan_valid(&p), 1);
	p = good_plan(); p.lever_count = (uint8_t)GOV_LEVER_COUNT;
	eq("plan_valid_all_levers", (uint32_t)gov_plan_valid(&p), 1);
	p = good_plan(); p.active_shed_reason = (uint8_t)GOV_SHED_MEM_PRESSURE;
	p.mem_pressure = 1;
	eq("plan_shedding_reason", (uint32_t)gov_plan_is_shedding(&p), 1);
	p = good_plan(); p.levers[1].current_step = 1;
	eq("plan_shedding_step", (uint32_t)gov_plan_is_shedding(&p), 1);

	/* fail-closed plan shapes */
	eq("plan_null", (uint32_t)gov_plan_valid(NULL), 0);
	eq("plan_null_shed", (uint32_t)gov_plan_is_shedding(NULL), 0);
	p = good_plan(); p.reserved = 1;
	eq("plan_reserved_nz", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.active_shed_reason = (uint8_t)(GOV_SHED_MEM_PRESSURE + 1);
	eq("plan_reason_oob", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.lever_count = (uint8_t)(GOV_LEVER_COUNT + 1);
	eq("plan_lcnt_oob", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.res_target_h = 0;
	eq("plan_half_res_h", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.res_target_w = 0;
	eq("plan_half_res_w", (uint32_t)gov_plan_valid(&p), 0);
	p = good_plan(); p.levers[1].current_step = p.levers[1].max_step + 1;
	eq("plan_bad_lever", (uint32_t)gov_plan_valid(&p), 0);
	eq("plan_bad_lever_not_shed", (uint32_t)gov_plan_is_shedding(&p), 0);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestGovContract(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	dir := t.TempDir()
	cpath := filepath.Join(dir, "gov_contract_driver.c")
	if err := os.WriteFile(cpath, []byte(govContractDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "gov_contract_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{
		"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
		"-Wconversion", "-Wswitch-enum", "-I", incDir,
		cpath, "-o", exe,
	}
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}

// #1252: host unit tests for 3-frame median spike rejection, algorithmic
// expected_bottleneck_us_saved / impact_weight ranking, deadlock-free highest-impact
// restore, and GL_RAD >= 50% radius floor with re-entry-safe restore (no compounding).
const govAlgorithmicDriver = `
#include <stdio.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include "gov_contract.h"

static int fails;
static void eq(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
static void check(const char *n, int cond) {
	if (!cond) { printf("FAIL %s\n", n); fails++; }
}

/* Re-entry-safe radius save/restore stack mirroring src/lights.c */
#define RSTK_N 4u
typedef struct {
	float radius;
	float tag_fov;
} mock_light_t;

static mock_light_t g_tab[4];
static uint32_t g_rstk_e[RSTK_N], g_rstk_r[RSTK_N], g_rsp;

static uint32_t f2u(float f) { uint32_t u; memcpy(&u, &f, 4); return u; }
static float u2f(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }

static void mock_restore(void) {
	if (g_rsp > 0u) {
		uint32_t idx = g_rstk_e[--g_rsp];
		uint32_t orig = g_rstk_r[g_rsp];
		if (idx != 0xFFFFFFFFu) g_tab[idx].radius = u2f(orig);
	}
}

static int mock_pre(uint32_t idx, float *arg_r, uint32_t gov_lv, int occluded) {
	int omni = g_tab[idx].tag_fov > 1.59f;
	uint32_t push_e = 0xFFFFFFFFu, push_r = 0u;
	if (gov_lv > 0u && omni) {
		float rs = (float)gov_rad_scale_pm(gov_lv) * 0.001f;
		if (rs < 0.5f) rs = 0.5f;
		if (rs > 1.0f) rs = 1.0f;
		*arg_r *= rs;
		if (g_rsp < RSTK_N) {
			uint32_t k, dup = 0u;
			for (k = 0u; k < g_rsp; k++)
				if (g_rstk_e[k] == idx) { dup = 1u; break; }
			if (!dup) {
				push_e = idx;
				push_r = f2u(g_tab[idx].radius);
				g_tab[idx].radius *= rs;
			}
		}
	}
	if (g_rsp < RSTK_N) {
		g_rstk_e[g_rsp] = push_e;
		g_rstk_r[g_rsp] = push_r;
		g_rsp++;
	}
	if (occluded) {
		mock_restore();
		return 1;
	}
	return 2;
}

/* Pick highest-score shed candidate (expected_bottleneck_us_saved / impact_weight). */
static int pick_shed(const uint32_t *sav, const uint32_t *imp, uint32_t n) {
	uint32_t i, best_sc = 0u;
	int best = -1;
	for (i = 0u; i < n; i++) {
		uint32_t sc = gov_shed_score(sav[i], imp[i]);
		if (sc > best_sc) { best_sc = sc; best = (int)i; }
	}
	return best;
}

/* Pick highest-impact eligible restore candidate (no deadlock behind non-fitting GL_RES). */
static int pick_restore(const uint32_t *lv, const uint32_t *imp, const int *fits, uint32_t n) {
	uint32_t i, best_imp = 0u;
	int best = -1;
	for (i = 0u; i < n; i++) {
		if (lv[i] == 0u || !fits[i]) continue;
		if (best < 0 || imp[i] > best_imp) { best_imp = imp[i]; best = (int)i; }
	}
	return best;
}

int main(void) {
	/* (a) 3-frame median rejects single-frame spikes across all permutations */
	eq("med_123", gov_med3_u32(100u, 200u, 300u), 200u);
	eq("med_132", gov_med3_u32(100u, 300u, 200u), 200u);
	eq("med_213", gov_med3_u32(200u, 100u, 300u), 200u);
	eq("med_231", gov_med3_u32(200u, 300u, 100u), 200u);
	eq("med_312", gov_med3_u32(300u, 100u, 200u), 200u);
	eq("med_321", gov_med3_u32(300u, 200u, 100u), 200u);
	eq("med_spike", gov_med3_u32(16000u, 95000u, 16500u), 16500u);
	eq("med_sustained", gov_med3_u32(16000u, 42000u, 41000u), 41000u);
	eq("med_bounds", gov_med3_u32(0u, 0xFFFFFFFFu, 12345u), 12345u);
	eq("med_dups", gov_med3_u32(33333u, 33333u, 99999u), 33333u);

	/* (b) Algorithmic us_saved / impact_weight ranking */
	{
		/* Owner-ratified weights: LTRI=0, DEC=1, PTL=3, SHD=3, RAD=5, AI=5, TL=6, RES=7 */
		const uint32_t w_ltri = gov_impact_weight(0u, 0u);
		const uint32_t w_dec  = gov_impact_weight(1u, 0u);
		const uint32_t w_ptl  = gov_impact_weight(2u, 1u);
		const uint32_t w_rad  = gov_impact_weight(3u, 2u);
		const uint32_t w_ai   = gov_impact_weight(0u, 5u);
		const uint32_t w_tl   = gov_impact_weight(4u, 2u);
		const uint32_t w_res  = gov_impact_weight(5u, 2u);
		eq("w_ltri", w_ltri, 0u);
		eq("w_dec", w_dec, 1u);
		eq("w_ptl", w_ptl, 3u);
		eq("w_rad", w_rad, 5u);
		eq("w_ai", w_ai, 5u);
		eq("w_tl", w_tl, 6u);
		eq("w_res", w_res, 7u);

		/* Zero-impact lever always beats lossy levers */
		{
			uint32_t sav[3] = { 400u, 1500u, 8000u };
			uint32_t imp[3] = { w_ltri, w_dec, w_res };
			eq("zero_impact_first", (uint32_t)pick_shed(sav, imp, 3u), 0u);
		}
		/* Low-cost GL_RAD (250 us / 5) loses to GL_RES (4000 us / 7) instead of being pegged */
		{
			uint32_t sav[3] = { 250u, 0u, 4000u };
			uint32_t imp[3] = { w_rad, w_dec, w_res };
			eq("res_beats_tiny_rad", (uint32_t)pick_shed(sav, imp, 3u), 2u);
		}
		/* Moderate GL_DEC (800 us / 1) beats both GL_RAD (700 us / 5) and GL_RES (4000 us / 7) */
		{
			uint32_t sav[3] = { 700u, 800u, 4000u };
			uint32_t imp[3] = { w_rad, w_dec, w_res };
			eq("dec_beats_rad_res", (uint32_t)pick_shed(sav, imp, 3u), 1u);
		}
		/* Heavy dynamic-light scene: GL_RAD (3500 us / 5 = 700/pt) beats GL_RES (4000 us / 7 = 571/pt) */
		{
			uint32_t sav[2] = { 3500u, 4000u };
			uint32_t imp[2] = { w_rad, w_res };
			eq("heavy_rad_beats_res", (uint32_t)pick_shed(sav, imp, 2u), 0u);
		}
		/* CPU-bound: CL_PTL (1200 / 3 = 400) beats CL_TL (2000 / 6 = 333) and CL_AI (1500 / 5 = 300) */
		{
			uint32_t sav[3] = { 1200u, 2000u, 1500u };
			uint32_t imp[3] = { w_ptl, w_tl, w_ai };
			eq("cpu_ptl_beats_tl_ai", (uint32_t)pick_shed(sav, imp, 3u), 0u);
		}
		/* Zero saving is never selected */
		eq("score_zero", gov_shed_score(0u, w_dec), 0u);
	}

	/* (c) Restore unwinds highest-impact lever first without deadlock behind GL_RES */
	{
		uint32_t imp[4] = { 7u, 5u, 3u, 1u }; /* RES, RAD, PTL, DEC */
		uint32_t lv[4]  = { 2u, 2u, 1u, 2u };
		int fits_no_res[4] = { 0, 1, 1, 1 };  /* RES cannot fit 36-line step yet */
		int fits_all[4]    = { 1, 1, 1, 1 };
		eq("restore_rad_not_deadlocked", (uint32_t)pick_restore(lv, imp, fits_no_res, 4u), 1u);
		eq("restore_res_first_when_fits", (uint32_t)pick_restore(lv, imp, fits_all, 4u), 0u);
	}

	/* (d) GL_RAD >= 50% floor, no double-scale, no cross-frame leak or re-entry compounding */
	{
		uint32_t st, f, orig_bits;
		eq("rad_pm_0", gov_rad_scale_pm(0u), 1000u);
		eq("rad_pm_1", gov_rad_scale_pm(1u), 875u);
		eq("rad_pm_2", gov_rad_scale_pm(2u), 750u);
		eq("rad_pm_3", gov_rad_scale_pm(3u), 625u);
		eq("rad_pm_4", gov_rad_scale_pm(4u), 500u);
		for (st = 5u; st <= 10u; st++)
			eq("rad_pm_clamped", gov_rad_scale_pm(st), 500u);

		g_tab[0].radius = 12.0f; g_tab[0].tag_fov = 3.14159f; /* omni */
		g_tab[1].radius = 8.0f;  g_tab[1].tag_fov = 0.75f;    /* spot */
		g_tab[2].radius = 6.0f;  g_tab[2].tag_fov = 3.14159f; /* omni */
		orig_bits = f2u(g_tab[0].radius);

		for (f = 0u; f < 100u; f++) {
			float r0 = g_tab[0].radius;
			float r1 = g_tab[1].radius;
			uint32_t lv = (f & 1u) ? 4u : 9u; /* exercise clamp at max and out-of-range */
			int rc0 = mock_pre(0u, &r0, lv, (f % 5u) == 0u);
			if (rc0 == 2) {
				/* Inside 0x544d0: arg_r and LIGHT_TAB[+0x34] are each 0.5x = 6.0f (never 0.25x = 3.0f) */
				check("arg_r_50pct", r0 >= 5.999f && r0 <= 6.001f);
				check("tab_r_50pct", g_tab[0].radius >= 5.999f && g_tab[0].radius <= 6.001f);
				/* Simulate re-entry on same light (mirror/portal) AND another light: must NOT compound */
				{
					float r_re = g_tab[0].radius;
					float r2 = g_tab[2].radius;
					int rc_re = mock_pre(0u, &r_re, lv, 0);
					int rc2 = mock_pre(2u, &r2, lv, 0);
					check("reentry_no_compound", g_tab[0].radius >= 5.999f && g_tab[0].radius <= 6.001f);
					check("reentry_other_50pct", g_tab[2].radius >= 2.999f && g_tab[2].radius <= 3.001f);
					if (rc2 == 2) mock_restore();
					if (rc_re == 2) mock_restore();
					/* Outer frame still sees 6.0f until outer restore runs */
					check("outer_still_50pct", g_tab[0].radius >= 5.999f && g_tab[0].radius <= 6.001f);
					check("other_restored", g_tab[2].radius >= 5.999f && g_tab[2].radius <= 6.001f);
				}
				mock_restore();
			}
			/* Spot light must never be scaled */
			if (mock_pre(1u, &r1, lv, 0) == 2) {
				check("spot_unscaled", r1 >= 7.999f && g_tab[1].radius >= 7.999f);
				mock_restore();
			}
			eq("no_leak_bits", f2u(g_tab[0].radius), orig_bits);
			eq("stack_balanced", g_rsp, 0u);
		}
	}

	/* (e) Fix 2: fixed-res 58.8ms GPU with 11.7ms GM_LGT still sheds GL_RAD & keeps it shed (no gov_unr sabotage) */
	{
		uint32_t lim = 0u, bn = 0u, over = 0u, under = 0u;
		uint32_t lv_rad = 0u, w;
		/* 58.8ms GPU, 15ms CPU, 33.3ms target, Dynamic Res disabled (fixed 720p) */
		gov_frame_eval(58800u, 15000u, 58800u, 43800u, 33333u, &lim, &bn, &over, &under);
		eq("unr_lim", lim, 58800u);
		eq("unr_bn_gpu", bn, 2u);
		eq("unr_over", over, 1u);
		eq("unr_under", under, 0u);
		/* 11.7ms GM_LGT step 0->1 saves ~2738us (11700 * (1 - 49/64)); stays shed across 6 windows */
		for (w = 0u; w < 6u; w++) {
			uint32_t sav = (lv_rad < 4u) ? (11700u * (15u - 2u * lv_rad) / 64u) : 0u;
			uint32_t sc = gov_shed_score(sav, gov_impact_weight(3u, 2u));
			if (over && lv_rad < 4u && sc > 0u) lv_rad++;
			/* Never falsely restored while still over target */
			check("unr_no_restore_while_over", !under);
		}
		eq("unr_rad_shed_to_max", lv_rad, 4u);
	}

	/* (f) Fix 3: serialized stall accounting (active_fr = cpu + gw) vs vsync idle sleep */
	{
		uint32_t lim = 0u, bn = 0u, over = 0u, under = 0u;
		/* Serialized stall: cpu=24ms, gpu=26ms, gw=12ms -> active_fr=36ms > 33.3ms -> over=1, bn=GPU, under=0 */
		gov_frame_eval(36000u, 24000u, 26000u, 12000u, 33333u, &lim, &bn, &over, &under);
		eq("stall_lim", lim, 36000u);
		eq("stall_bn_gpu", bn, 2u);
		eq("stall_over", over, 1u);
		eq("stall_not_under", under, 0u);

		/* Vsync idle sleep: fr=33.3ms, cpu=20ms, gpu=18ms, gw=0 -> active_fr=20ms -> over=0, under=1 */
		gov_frame_eval(33333u, 20000u, 18000u, 0u, 33333u, &lim, &bn, &over, &under);
		eq("vsync_lim", lim, 20000u);
		eq("vsync_bn_cpu", bn, 1u);
		eq("vsync_not_over", over, 0u);
		eq("vsync_under", under, 1u);

		/* CPU-bound with smaller GPU (gpu < 85% cpu): cpu=35ms, gpu=26ms, gw=5ms -> lim=40ms, bn=CPU, over=1 */
		gov_frame_eval(40000u, 35000u, 26000u, 5000u, 33333u, &lim, &bn, &over, &under);
		eq("cpub_lim", lim, 40000u);
		eq("cpub_bn_cpu", bn, 1u);
		eq("cpub_over", over, 1u);
		eq("cpub_not_under", under, 0u);
	}

	/* (g) Proportional velocity step sizing & bounded judge noise band (#1252) */
	{
		eq("vel_zero_rem", gov_vel_steps(10000u, 2000u, 0u), 0u);
		eq("vel_zero_def", gov_vel_steps(0u, 2000u, 4u), 0u);
		eq("vel_probe_1", gov_vel_steps(15000u, 0u, 4u), 1u);
		eq("vel_accel_3", gov_vel_steps(6000u, 2000u, 3u), 3u);
		eq("vel_clamp_rem", gov_vel_steps(20000u, 2000u, 2u), 2u);
		eq("vel_decel_1", gov_vel_steps(1200u, 2500u, 4u), 1u);
		/* 11.5ms LGT under heavy 4ms camera jitter: band capped at ~960us so a +1227us drop is KEPT */
		check("band_keeps_real_10pct_drop", gov_judge_band(11521u, 4000u) < 1227u);
		eq("band_abs_floor", gov_judge_band(2000u, 50u), 150u);
	}

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestGovAlgorithmic(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	dir := t.TempDir()
	cpath := filepath.Join(dir, "gov_algorithmic_driver.c")
	if err := os.WriteFile(cpath, []byte(govAlgorithmicDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "gov_algorithmic_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{
		"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
		"-Wconversion", "-Wswitch-enum", "-I", incDir,
		cpath, "-o", exe,
	}
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}
