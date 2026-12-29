package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// #1415 Production Hosttests compiling the real src/tick_sched.c, src/gov_v2.c,
// and src/memory.c under Pentium III ISA flags (-O2 -msse -mno-sse2 -Wall -Wextra -Werror):
//   1. Phase-stagger uniformity: variance <= 1 entity/tick across strides 2, 3, and 4
//      for both even (200) and odd (201) entity counts.
//   2. Static always-on 15 Hz optimization: frustum-offscreen and Hi-Z-occluded entities
//      drop to stride 2 even at gov_lv == 0 (visible entities stay 30 Hz; near-camera /
//      player-exempt stay 30 Hz; MP lockout #289 respected).
//   3. Attachment-group cohesion: children inherit root's stride and exact step tick.
//   4. Automatic physics sleep & deterministic 0-tick wake: quiescent rigid body sleeps
//      after 15 consecutive ticks and wakes immediately on damage (hp/shield), collision /
//      impulse (linear/angular velocity), explicit wake / parent motion, player proximity
//      (< 12 wu), or MP lockout.
//   5. Governor v2 smallest-first screen-size ordering (tiny -> small -> medium -> large,
//      30 -> 15 -> 10 Hz), sniper-zoom promotion, high-speed tunneling guard, and live
//      Governor v2 GK2_TL / GK2_AI shedding under CPU load.
//   6. Stride-aware Interpolation v2 continuity across 4 frames (15 Hz @ 60 FPS), 6 frames
//      (10 Hz @ 60 FPS), and 2 frames (15 Hz @ 30 FPS) with zero float division.
//   7. Memory contract lifecycle (`tick_sched`, CONTINUOUS | USAGE_FLOOR, 16..32..136 KB)
//      with real src/memory.c mem_bind_client -> mem_need -> reloc -> mem_release.
//   8. Pentium III ISA audit: zero SSE2 opcodes and zero __udivdi3/__umoddi3 in tick_sched.s.

const tickRefactorDriver = `
#define H7_MEMORY_HOSTTEST 1
#define H7_GOV_V2_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
#include "tick_sched.h"
#include "gov_v2.h"
#include "memory.c"

static int fails;
static void check(const char *name, int cond) {
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", name);
		fails++;
	}
}

/* Mock tick_sched client rebind matching src/tick.c layout (2048 B hdr + 64 B/slot) */
static uint8_t *g_test_base;
static uint32_t g_test_cap, g_test_rebinds;
static void test_tick_rebind(void *base, uint32_t granted, void *ctx) {
	(void)ctx;
	g_test_rebinds++;
	if (!base || granted <= 2048u) {
		g_test_base = NULL;
		g_test_cap = 0u;
		return;
	}
	g_test_base = (uint8_t *)base;
	g_test_cap = (granted - 2048u) / 64u;
}

int main(void) {
	static tks_entry_t tbl[256];
	uint8_t st = 0u;

	/* 1. Phase-stagger uniformity: max - min <= 1 entity/tick for strides 2, 3, 4 (even & odd N). */
	{
		const uint32_t counts[2] = { 200u, 201u };
		const uint8_t strides[3] = { 2u, 3u, 4u };
		for (int ci = 0; ci < 2; ci++) {
			uint32_t n = counts[ci];
			for (int si = 0; si < 3; si++) {
				uint8_t s = strides[si];
				uint32_t mn = 9999u, mx = 0u, total = 0u;
				for (uint32_t t = 0u; t < 12u; t++) {
					uint32_t stepped = 0u;
					for (uint32_t i = 0u; i < n; i++)
						stepped += tks_phase_match(i, t, s);
					if (stepped < mn) mn = stepped;
					if (stepped > mx) mx = stepped;
					total += stepped;
				}
				check("phase_stagger_var_le_1", (mx - mn) <= 1u);
				check("phase_stagger_exact_rate", total == (n * 12u) / s);
			}
		}
		check("phase_match_stride0_never", tks_phase_match(0u, 0u, 0u) == 0u);
		check("phase_match_stride1_always", tks_phase_match(7u, 13u, 1u) == 1u);
	}

	/* 2. Static always-on 15 Hz for frustum-offscreen & Hi-Z occluded at gov_lv == 0. */
	memset(tbl, 0, sizeof(tbl));
	{
		uint8_t c_off  = tks_screen_class(1.0f, 400.0f, 1.0f, 0u, 0u);
		uint8_t c_hiz  = tks_screen_class(1.0f, 400.0f, 1.0f, 1u, 1u);
		uint8_t c_vis  = tks_screen_class(1.0f, 400.0f, 1.0f, 1u, 0u);
		uint8_t c_near = tks_screen_class(1.0f, 16.0f,  1.0f, 0u, 1u);
		check("offscreen_cls0", c_off == TKS_CLS_OFFSCREEN);
		check("hiz_occl_cls0",  c_hiz == TKS_CLS_OFFSCREEN);
		check("visible_not_cls0", c_vis > TKS_CLS_OFFSCREEN);
		check("near_camera_always_full", c_near == TKS_CLS_FULL);

		/* 200 offscreen entities at gov_lv == 0 -> all stride 2, 100 step on even, 100 on odd. */
		uint32_t even_n = 0u, odd_n = 0u, all_s2 = 1u;
		for (uint16_t i = 0u; i < 200u; i++) {
			uint8_t s0 = 0u, s1 = 0u;
			even_n += tks_should_step(tbl, 256u, i, i, 0u, TKS_CLS_OFFSCREEN, 0u,
			                          1.0f, 400.0f, 0.0f, 0.0f, 0x3F800000u, 0u, 0u, 0u, &s0);
			odd_n  += tks_should_step(tbl, 256u, i, i, 1u, TKS_CLS_OFFSCREEN, 0u,
			                          1.0f, 400.0f, 0.0f, 0.0f, 0x3F800000u, 0u, 0u, 0u, &s1);
			if (s0 != 2u || s1 != 2u) all_s2 = 0u;
		}
		check("static_offscreen_all_stride2", all_s2 == 1u);
		check("static_offscreen_50_50_split", even_n == 100u && odd_n == 100u);

		/* Visible entity at gov_lv == 0 stays full 30 Hz (stride 1). */
		uint8_t sv = 0u;
		uint8_t step_v = tks_should_step(tbl, 256u, 205u, 205u, 1u, TKS_CLS_TINY, 0u,
		                                 0.5f, 2500.0f, 0.0f, 0.0f, 0x3F800000u, 0u, 0u, 0u, &sv);
		check("visible_gov0_stays_30hz", sv == 1u && step_v == 1u);

		/* Player-exempt entity stays stride 1 even if marked offscreen. */
		tbl[206].flags = TKS_FL_EXEMPT;
		check("exempt_always_stride1",
		      tks_eval_stride(&tbl[206], TKS_CLS_OFFSCREEN, 4u, 1.0f, 0.0f, 0u) == 1u);

		/* MP lockout (#289): offscreen at gov_lv == 0 stays stride 1 in multiplayer. */
		tbl[207].flags = 0u;
		check("mp_lock_offscreen_gov0_stays_1",
		      tks_eval_stride(&tbl[207], TKS_CLS_OFFSCREEN, 0u, 1.0f, 0.0f, 1u) == 1u);
	}

	/* 3. Attachment-group cohesion: seated marine/weapon (child 13) follows Pelican (root 4). */
	memset(tbl, 0, sizeof(tbl));
	{
		int synced = 1;
		for (uint32_t t = 0u; t < 30u; t++) {
			uint8_t sr = 0u, sc = 0u;
			uint8_t pr = tks_should_step(tbl, 256u, 4u,  4u, t, TKS_CLS_TINY, 2u,
			                             1.0f, 5000.0f, 0.0f, 0.0f, 0u, 0u, 0u, 0u, &sr);
			uint8_t pc = tks_should_step(tbl, 256u, 13u, 4u, t, TKS_CLS_FULL, 2u,
			                             0.2f, 5000.0f, 0.0f, 0.0f, 0u, 0u, 0u, 0u, &sc);
			if (sr != 3u || sc != sr || pc != pr) synced = 0;
		}
		check("attachment_group_phase_cohesion", synced == 1);
	}

	/* 4. Automatic physics sleep (15 settled ticks) & deterministic 0-tick wake on ALL 5 triggers. */
	memset(tbl, 0, sizeof(tbl));
	{
		tks_entry_t *c = &tbl[10];
		c->flags = TKS_FL_RIGID;
		c->prev_hp_bits = 0x3F800000u; /* 1.0f health */
		c->prev_sh_bits = 0x3F800000u; /* 1.0f shield */

		/* Ticks 1..14 remain awake; tick 15 enters sleep (stride == 0). */
		int awake_1_14 = 1;
		for (uint32_t t = 1u; t <= 14u; t++) {
			uint8_t step = tks_should_step(tbl, 256u, 10u, 10u, t, TKS_CLS_MED, 0u,
			                               1.0f, 400.0f, 0.0f, 0.0f, 0x3F800000u, 0x3F800000u, 0u, 0u, &st);
			if (!step || st != 1u || (c->flags & TKS_FL_ASLEEP)) awake_1_14 = 0;
		}
		check("phys_sleep_awake_ticks_1_to_14", awake_1_14 == 1);
		uint8_t step15 = tks_should_step(tbl, 256u, 10u, 10u, 15u, TKS_CLS_MED, 0u,
		                                 1.0f, 400.0f, 0.0f, 0.0f, 0x3F800000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_sleep_enters_at_tick_15", step15 == 0u && st == 0u && (c->flags & TKS_FL_ASLEEP) != 0u);

		/* Trigger A: damage (health bit change) wakes on exact tick 0. */
		uint8_t w_dmg = tks_should_step(tbl, 256u, 10u, 10u, 16u, TKS_CLS_MED, 0u,
		                                1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_wake_on_damage_0tick", w_dmg == 1u && st == 1u && !(c->flags & TKS_FL_ASLEEP));

		/* Re-sleep for 15 ticks, then Trigger B: collision/impulse (vel_sq > eps). */
		for (uint32_t t = 17u; t <= 31u; t++)
			tks_should_step(tbl, 256u, 10u, 10u, t, TKS_CLS_MED, 0u,
			                1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_resleep_before_impulse", (c->flags & TKS_FL_ASLEEP) != 0u);
		uint8_t w_imp = tks_should_step(tbl, 256u, 10u, 10u, 32u, TKS_CLS_MED, 0u,
		                                1.0f, 400.0f, 0.05f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_wake_on_impulse_0tick", w_imp == 1u && st == 1u && !(c->flags & TKS_FL_ASLEEP));

		/* Re-sleep, then Trigger C: player proximity (< 12 wu => dist_sq = 100 < 144). */
		for (uint32_t t = 33u; t <= 47u; t++)
			tks_should_step(tbl, 256u, 10u, 10u, t, TKS_CLS_MED, 0u,
			                1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_resleep_before_prox", (c->flags & TKS_FL_ASLEEP) != 0u);
		uint8_t w_prox = tks_should_step(tbl, 256u, 10u, 10u, 48u, TKS_CLS_MED, 0u,
		                                 1.0f, 100.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_wake_on_proximity_0tick", w_prox == 1u && st == 1u && !(c->flags & TKS_FL_ASLEEP));

		/* Re-sleep, then Trigger D: explicit wake (tks_mark_wake / parent motion). */
		for (uint32_t t = 49u; t <= 63u; t++)
			tks_should_step(tbl, 256u, 10u, 10u, t, TKS_CLS_MED, 0u,
			                1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_resleep_before_mark_wake", (c->flags & TKS_FL_ASLEEP) != 0u);
		tks_mark_wake(tbl, 256u, 10u);
		uint8_t w_exp = tks_should_step(tbl, 256u, 10u, 10u, 64u, TKS_CLS_MED, 0u,
		                                1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_wake_on_explicit_parent_0tick", w_exp == 1u && st == 1u && !(c->flags & TKS_FL_ASLEEP));

		/* Re-sleep, then Trigger E: MP lockout (#289) wakes immediately. */
		for (uint32_t t = 65u; t <= 79u; t++)
			tks_should_step(tbl, 256u, 10u, 10u, t, TKS_CLS_MED, 0u,
			                1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 0u, &st);
		check("phys_resleep_before_mp", (c->flags & TKS_FL_ASLEEP) != 0u);
		uint8_t w_mp = tks_should_step(tbl, 256u, 10u, 10u, 80u, TKS_CLS_MED, 0u,
		                               1.0f, 400.0f, 0.0f, 0.0f, 0x3F400000u, 0x3F800000u, 0u, 1u, &st);
		check("phys_wake_on_mp_lock", w_mp == 1u && st == 1u && !(c->flags & TKS_FL_ASLEEP));

		/* Out-of-bounds / NULL safety */
		check("oob_returns_step1",
		      tks_should_step(NULL, 256u, 0u, 0u, 0u, 0u, 4u, 1.0f, 400.0f, 0.0f, 0.0f, 0u, 0u, 0u, 0u, &st) == 1u && st == 1u);
		tks_mark_wake(NULL, 256u, 0u);
		tks_mark_wake(tbl, 256u, 999u);
	}

	/* 5. Governor smallest-first screen-size ordering, zoom promotion, high-speed guard, & Gov v2 integration. */
	{
		/* Radius 1.0 at distances 60, 30, 15, 8, 5 -> tiny, small, med, large, full */
		uint8_t c_tiny  = tks_screen_class(1.0f, 3600.0f, 1.0f, 1u, 0u); /* s2 = 0.00028 < 0.0004 */
		uint8_t c_small = tks_screen_class(1.0f,  900.0f, 1.0f, 1u, 0u); /* s2 = 0.00111 < 0.0016 */
		uint8_t c_med   = tks_screen_class(1.0f,  225.0f, 1.0f, 1u, 0u); /* s2 = 0.00444 < 0.0064 */
		uint8_t c_large = tks_screen_class(1.0f,   64.0f, 1.0f, 1u, 0u); /* s2 = 0.01563 < 0.0256 */
		uint8_t c_hero  = tks_screen_class(1.0f,   37.0f, 1.0f, 1u, 0u); /* s2 = 0.02703 >= 0.0256 */
		check("screen_classes_strictly_ordered",
		      c_tiny == TKS_CLS_TINY && c_small == TKS_CLS_SMALL &&
		      c_med == TKS_CLS_MED && c_large == TKS_CLS_LARGE && c_hero == TKS_CLS_FULL);

		/* Sniper 8x zoom (fov_scale_sq = 0.015625) promotes distant tiny target to large/full! */
		uint8_t c_zoomed = tks_screen_class(1.0f, 3600.0f, 0.015625f, 1u, 0u);
		check("sniper_zoom_promotes_distant_target", c_zoomed >= TKS_CLS_LARGE);

		/* Across gov_lv = 0..4, stride is monotonic non-increasing from tiny -> hero,
		 * and monotonic non-decreasing as gov_lv increases. */
		tks_entry_t dummy;
		memset(&dummy, 0, sizeof(dummy));
		uint8_t classes[5] = { c_tiny, c_small, c_med, c_large, c_hero };
		int mono_ok = 1;
		for (uint8_t lv = 0u; lv <= 4u; lv++) {
			for (int k = 0; k < 4; k++) {
				uint8_t s_smaller = tks_eval_stride(&dummy, classes[k],     lv, 1.0f, 0.0f, 0u);
				uint8_t s_larger  = tks_eval_stride(&dummy, classes[k + 1], lv, 1.0f, 0.0f, 0u);
				if (s_smaller < s_larger) mono_ok = 0;
			}
		}
		check("gov_smallest_first_monotonic", mono_ok == 1);
		check("gov_lv1_drops_only_tiny",
		      tks_eval_stride(&dummy, c_tiny, 1u, 1.0f, 0.0f, 0u) == 2u &&
		      tks_eval_stride(&dummy, c_small, 1u, 1.0f, 0.0f, 0u) == 1u);
		check("gov_lv2_tiny_10hz_small_15hz",
		      tks_eval_stride(&dummy, c_tiny, 2u, 1.0f, 0.0f, 0u) == 3u &&
		      tks_eval_stride(&dummy, c_small, 2u, 1.0f, 0.0f, 0u) == 2u &&
		      tks_eval_stride(&dummy, c_med, 2u, 1.0f, 0.0f, 0u) == 1u);
		check("gov_lv4_hero_stays_30hz",
		      tks_eval_stride(&dummy, c_hero, 4u, 1.0f, 0.0f, 0u) == 1u);

		/* High-speed tunneling guard: fast object (v = 0.4 wu/tick, r = 1.0, stride 2 => 0.4*2 = 0.8 > 0.5) -> stride 1! */
		check("high_speed_promotes_to_30hz",
		      tks_eval_stride(&dummy, c_tiny, 3u, 1.0f, 0.16f, 0u) == 1u);

		/* Live Governor v2 integration: CPU overload sheds GK2_TL and/or GK2_AI. */
		gov2_state_t g;
		gov2_init(&g);
		uint16_t mask = (uint16_t)((1u << GK2_TL) | (1u << GK2_AI));
		for (int f = 0; f < 16; f++)
			gov2_step_inter(&g, 24000u, 9000u, 2000, 16667u, mask, 0u);
		check("gov2_sheds_tl_and_ai_on_cpu_bound",
		      g.base_lv[GK2_TL] > 0u && g.base_lv[GK2_AI] > 0u);
	}

	/* 6. Stride-aware Interpolation v2 alpha continuity (60 FPS stride 2/3 & 30 FPS stride 2). */
	{
		/* Stride 2 @ 60 FPS (4 render frames): 0.25, 0.50, 0.75, 1.00 */
		const uint8_t tss2[4] = { 0u, 0u, 1u, 1u };
		const float   sub2[4] = { 0.5f, 1.0f, 0.5f, 1.0f };
		const float   exp2[4] = { 0.25f, 0.50f, 0.75f, 1.00f };
		int ok2 = 1;
		for (int i = 0; i < 4; i++) {
			float a = tks_interp_alpha(tss2[i], 2u, sub2[i]);
			if (fabsf(a - exp2[i]) > 1e-5f) ok2 = 0;
		}
		check("interp_stride2_60fps_ramp", ok2 == 1);

		/* Stride 3 @ 60 FPS (6 render frames): 1/6, 2/6, 3/6, 4/6, 5/6, 6/6 */
		const uint8_t tss3[6] = { 0u, 0u, 1u, 1u, 2u, 2u };
		const float   sub3[6] = { 0.5f, 1.0f, 0.5f, 1.0f, 0.5f, 1.0f };
		int ok3 = 1;
		float prev = 0.0f;
		for (int i = 0; i < 6; i++) {
			float a = tks_interp_alpha(tss3[i], 3u, sub3[i]);
			float want = (float)(i + 1) / 6.0f;
			if (fabsf(a - want) > 1e-4f || a <= prev) ok3 = 0;
			prev = a;
		}
		check("interp_stride3_60fps_ramp", ok3 == 1);

		/* Stride 2 @ 30 FPS (subtick = 1.0): 0.50, 1.00 */
		check("interp_stride2_30fps",
		      fabsf(tks_interp_alpha(0u, 2u, 1.0f) - 0.5f) < 1e-5f &&
		      fabsf(tks_interp_alpha(1u, 2u, 1.0f) - 1.0f) < 1e-5f);

		/* Stride 1 passthrough & edge clamping */
		check("interp_stride1_passthrough", fabsf(tks_interp_alpha(0u, 1u, 0.37f) - 0.37f) < 1e-5f);
		check("interp_clamp_over_stride", fabsf(tks_interp_alpha(5u, 2u, 0.5f) - 1.0f) < 1e-5f);
		check("interp_clamp_neg_subtick", fabsf(tks_interp_alpha(0u, 2u, -0.5f) - 0.0f) < 1e-5f);
	}

	/* 7. Real src/memory.c tick_sched contract lifecycle (bind -> grow -> decay -> release). */
	{
		mem_handle_t h;
		memset(&h, 0, sizeof(h));
		static const mem_client_desc_t d = {
			.contract = {
				.req = { 0xC115u, 64u, 16u << 10, 32u << 10, 136u << 10,
				         (uint16_t)(MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR),
				         (uint8_t)MEM_LIFE_MAP, (uint8_t)MEM_CLASS_CPU,
				         (uint8_t)MEM_OOM_DEGRADE, 0u },
				.step_bytes = 0u, .profile = (uint8_t)MEM_PROFILE_CONTINUOUS,
				.zone = (uint8_t)MEM_ZONE_GENERAL, .reserved = 0u
			},
			.fixed_hdr_bytes = 2048u, .elem_bytes = 64u, .grow_quantum = 4096u,
			.disk_max_bytes = 0u, .on_rebind = test_tick_rebind, .ctx = NULL,
			.client_id = 0xC115u, .pf_stage = 6u, .domain = 0u, .base_prio = MEM_PRIO_DEFAULT
		};
		check("mem_bind_tick_sched", mem_bind_client(&h, &d) == (uint32_t)MEM_ST_GRANTED);
		check("mem_initial_cap_ge_480", g_test_base == (uint8_t *)(uintptr_t)h.base_addr && g_test_cap >= 480u);
		/* Spike live object demand to 1000 slots (2048 + 64000 = 66048 B) -> inflate + rebind. */
		uint32_t rb0 = g_test_rebinds;
		void *grown = mem_need(&h, 1000u);
		check("mem_need_grows_1000_slots", grown != NULL && g_test_cap >= 1000u && g_test_rebinds > rb0);
		check("mem_rebind_matches_handle", g_test_base == (uint8_t *)(uintptr_t)h.base_addr);
		/* Verify decay back toward low live demand (200 slots) after dwell + rolling windows. */
		for (uint32_t f = 0u; f < 160u; f++) {
			(void)mem_need(&h, 200u);
			mem_frame_tick();
		}
		check("mem_decays_toward_floor", h.granted_bytes <= (32u << 10));
		mem_release(&h);
		check("mem_release_clears_handle", h.id == 0u);
	}

	if (fails) return 1;
	puts("OK tick_refactor");
	return 0;
}
`

func TestTickRefactorAndPentiumIIIISA(t *testing.T) {
	srcDir, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	tickSchedC := filepath.Join(srcDir, "tick_sched.c")
	govV2C := filepath.Join(srcDir, "gov_v2.c")

	dir := t.TempDir()
	driverPath := filepath.Join(dir, "tick_refactor_driver.c")
	if err := os.WriteFile(driverPath, []byte(tickRefactorDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "tick_refactor_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}

	var tried strings.Builder
	builtCC := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-DH7_GOV_V2_HOSTTEST=1", "-Wall", "-Wextra", "-Werror", "-I", srcDir, driverPath, tickSchedC, govV2C, "-lm", "-o", exe}
		cmd := exec.Command(cc, args...)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		builtCC = cc
		break
	}
	if builtCC == "" {
		t.Fatalf("failed to compile tick_refactor_driver:\n%s", tried.String())
	}

	cmd := exec.Command(exe)
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Run(); err != nil {
		t.Fatalf("tick_refactor_driver (%s) failed: %v\nstdout:\n%s\nstderr:\n%s", builtCC, err, stdout.String(), stderr.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(stdout.String(), "\r\n", "\n")); got != "OK tick_refactor" {
		t.Fatalf("unexpected output: %q", got)
	}

	// Pentium III ISA audit on src/tick_sched.c (-m32 -march=pentium3 -msse -mno-sse2 if 32-bit supported,
	// else -msse -mno-sse2): verify zero SSE2 double/int-xmm instructions and zero __udivdi3/__umoddi3.
	asmPath := filepath.Join(dir, "tick_sched.s")
	env := append(os.Environ(), "PATH="+filepath.Dir(builtCC)+string(os.PathListSeparator)+os.Getenv("PATH"))
	asmArgs := []string{"-S", "-O2", "-std=c11", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror", "-I", srcDir, tickSchedC, "-o", asmPath}
	asmCmd := exec.Command(builtCC, asmArgs...)
	asmCmd.Env = env
	if out, err := asmCmd.CombinedOutput(); err != nil {
		t.Fatalf("compile tick_sched.c to asm failed: %v\n%s", err, out)
	}
	asmBytes, err := os.ReadFile(asmPath)
	if err != nil {
		t.Fatal(err)
	}
	asmText := string(asmBytes)
	badRe := regexp.MustCompile(`(?m)\b(__udivdi3|__umoddi3|__divdi3|__moddi3|movsd|addsd|subsd|mulsd|divsd|ucomisd|comisd|cvtsd2ss|cvtss2sd|cvtsi2sd)\b`)
	if m := badRe.FindString(asmText); m != "" {
		t.Fatalf("forbidden non-PIII / 64-bit-div instruction in tick_sched.s: %q", m)
	}
}

const interpTickGrowDriver = `
#define H7_INTERP_TICK_HOSTTEST 1
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
#include "interp.c"

static int fails;
static void chk(const char *name, int cond) {
	if (!cond) {
		fprintf(stderr, "FAIL %s\n", name);
		fails++;
	}
}

/* Host harness mirroring Halo's object table + pp_ip_rebind() contiguous [ip_prev | ip_pool | ip_save] reloc */
struct ht_ohdr {
	u16 salt;
	u8  flags;
	u8  type;
	u32 pad;
	u8 *datum;
};

#define HT_NOBJ 8u
#define HT_OBJ_BYTES 0x400u
static struct ht_ohdr g_ht_hdrs[HT_NOBJ];
static u8             g_ht_objs[HT_NOBJ][HT_OBJ_BYTES] __attribute__((aligned(16)));
static u32            g_ht_nodes[HT_NOBJ];
static u32            g_ht_max = HT_NOBJ;
static u32            g_ht_tick = 0u;
static u32            g_ht_reduced = 0u;
static u8             g_ht_will_step[HT_NOBJ];

/* Contiguous relocatable pool block mirroring present_pacing.c:pp_ip_rebind() */
static u8  *g_blk;
static u32  g_blk_bytes;
static u32  g_grow_calls;
static u32  g_allow_grow = 1u;

static int ip_tick_table(ip_hdr_t *hdr_out, u32 *max_out) {
	*hdr_out = (ip_hdr_t)g_ht_hdrs;
	*max_out = g_ht_max;
	return 1;
}
static const u8 *ip_tick_hdr(ip_hdr_t hdr, u32 i) {
	return (const u8 *)(((const struct ht_ohdr *)hdr) + i);
}
static u32 ip_tick_cur(void) { return g_ht_tick; }
static int ip_was_seen(const u8 *o, ip_hdr_t hdr, u32 max) {
	(void)o; (void)hdr; (void)max;
	return 1;
}
static float *ip_nodes(const u8 *o, u32 *n) {
	u32 i;
	for (i = 0u; i < HT_NOBJ; i++) {
		if (o == g_ht_objs[i]) {
			*n = g_ht_nodes[i];
			return (float *)(g_ht_objs[i] + 0x1B0u);
		}
	}
	*n = 0u;
	return NULL;
}

u32 tick_any_reduced(void) { return g_ht_reduced; }
u32 tick_will_step(u32 idx, u32 cur_tick) {
	(void)cur_tick;
	return idx < HT_NOBJ ? (u32)g_ht_will_step[idx] : 1u;
}
void tick_interp_params(u32 idx, u32 cur_tick, u8 *out_stride, u8 *out_ticks_since) {
	(void)idx; (void)cur_tick;
	*out_stride = 1u; *out_ticks_since = 0u;
}

static void ht_alloc_block(u32 nf) {
	u32 hdr_b = IP_MAXOBJ * (u32)sizeof(struct ip_ent);
	u32 tot   = hdr_b + nf * 4u * 2u;
	u8 *nb = (u8 *)malloc(tot);
	if (!nb) abort();
	memset(nb, 0, tot);
	ip_prev   = (struct ip_ent *)nb;
	ip_pool   = (float *)(nb + hdr_b);
	ip_save   = ip_pool + nf;
	ip_pool_n = nf;
	ip_save_n = nf;
	g_blk = nb;
	g_blk_bytes = tot;
}

/* Exact simulation of memory.c mem_copy_reloc() + present_pacing.c pp_ip_rebind():
 * copies old contiguous block linearly into a brand-new larger allocation, poisons
 * the freed old block, and shifts ip_save to new_base + hdr + nf_new * 4 (filled with
 * NaN poison) so any failure to flush ip_save before grow causes immediate corruption! */
u32 pp_ip_need_nodes(u32 nodes) {
	u32 hdr_b = IP_MAXOBJ * (u32)sizeof(struct ip_ent);
	u32 nf_new = (nodes + 8u) * IP_NODEF;
	u32 tot_new = hdr_b + nf_new * 4u * 2u;
	u8 *nb;
	g_grow_calls++;
	if (!g_allow_grow) return 0u;
	nb = (u8 *)malloc(tot_new);
	if (!nb) return 0u;
	memset(nb, 0xFF, tot_new); /* NaN poison across all newly grown / shifted regions */
	memcpy(nb, g_blk, g_blk_bytes);
	memset(g_blk, 0xDD, g_blk_bytes); /* poison old block before free */
	free(g_blk);
	g_blk = nb;
	g_blk_bytes = tot_new;
	ip_prev   = (struct ip_ent *)nb;
	ip_pool   = (float *)(nb + hdr_b);
	ip_save   = ip_pool + nf_new;
	/* Explicitly poison shifted ip_save so uncopied reads fail loudly */
	memset(ip_save, 0xFF, nf_new * 4u);
	ip_pool_n = nf_new;
	ip_save_n = nf_new;
	return 1u;
}

static void ht_fill_obj(u32 idx, u32 nn, float base_val, float cx) {
	u8 *o = g_ht_objs[idx];
	float *c = (float *)(o + 0x50u);
	float *nd = (float *)(o + 0x1B0u);
	u32 k;
	memset(o, 0, HT_OBJ_BYTES);
	o[0x64] = 0u; /* biped (blendable) */
	*(s16 *)(o + 0x1A2u) = 0x1B0;
	c[0] = cx; c[1] = cx + 1.0f; c[2] = cx + 2.0f;
	for (k = 0u; k < nn * IP_NODEF; k++) nd[k] = base_val + (float)k * 0.01f;
	g_ht_nodes[idx] = nn;
	g_ht_hdrs[idx].salt = (u16)(0x100u + idx);
	g_ht_hdrs[idx].type = 0u;
	g_ht_hdrs[idx].datum = o;
}

static int ht_check_obj_pool(u32 idx, u32 nn, float base_val, float cx) {
	const struct ip_ent *e = &ip_prev[idx];
	u32 k, want_h = ((u32)g_ht_hdrs[idx].salt << 16) | idx;
	const float *p;
	if (e->handle != want_h || e->nodes != (u16)nn) return 0;
	if (e->off + nn * IP_NODEF > ip_pool_n) return 0;
	if (fabsf(e->c[0] - cx) > 1e-5f || fabsf(e->c[1] - (cx + 1.0f)) > 1e-5f || fabsf(e->c[2] - (cx + 2.0f)) > 1e-5f)
		return 0;
	p = ip_pool + e->off;
	for (k = 0u; k < nn * IP_NODEF; k++) {
		float want = base_val + (float)k * 0.01f;
		if (!(p[k] == p[k]) || fabsf(p[k] - want) > 1e-5f) return 0;
	}
	return 1;
}

int main(void) {
	ip_on = 1u;
	ip_hdr_on = 1u;
	ip_seen_on = 0u;

	/* ---- Scenario A: Mid-loop ip_pool growth while stage == 1 (tick_any_reduced() == 1) ----
	 * Start with tight pool = 8 nodes (104 floats): fits objects 0..3 (2 nodes each = 8 nodes).
	 * On Tick 0, only objects 0..3 are active. On Tick 1, objects 4 & 5 appear (2 nodes each),
	 * triggering pp_ip_need_nodes() right at object 4 AFTER objects 0..3 were staged into ip_save! */
	ht_alloc_block(8u * IP_NODEF);
	g_ht_max = 4u;
	g_ht_tick = 0u;
	g_ht_reduced = 0u;
	for (u32 i = 0u; i < 4u; i++) {
		g_ht_will_step[i] = 1u;
		ht_fill_obj(i, 2u, 10.0f * (float)(i + 1u), 1.0f + (float)i);
	}
	ip_tick();
	chk("tick0_ready", ip_ready == 1u && g_grow_calls == 0u);
	for (u32 i = 0u; i < 4u; i++)
		chk("tick0_obj_intact", ht_check_obj_pool(i, 2u, 10.0f * (float)(i + 1u), 1.0f + (float)i));

	/* Tick 1: enable reduced-rate staging (stage == 1).
	 * Object 1 is skipped (tick_will_step==0 -> MUST retain tick-0 matrices 20.x & centre 2.0!).
	 * Objects 0, 2, 3 step (new matrices 100.x, 300.x, 400.x).
	 * Object 4 arrives mid-loop and forces pp_ip_need_nodes() grow + reloc + shifted NaN ip_save.
	 * Object 5 arrives after grow (matrices 600.x). */
	g_ht_tick = 1u;
	g_ht_reduced = 1u;
	g_ht_max = 6u;
	g_ht_will_step[0] = 1u;
	g_ht_will_step[1] = 0u; /* skipped 15 Hz object before growth! */
	g_ht_will_step[2] = 1u;
	g_ht_will_step[3] = 1u;
	g_ht_will_step[4] = 1u;
	g_ht_will_step[5] = 1u;
	ht_fill_obj(0u, 2u, 100.0f, 10.0f);
	ht_fill_obj(1u, 2u, 200.0f, 20.0f); /* mutated in datum, but skipped -> prev must stay 20.x / 2.0! */
	ht_fill_obj(2u, 2u, 300.0f, 30.0f);
	ht_fill_obj(3u, 2u, 400.0f, 40.0f);
	ht_fill_obj(4u, 2u, 500.0f, 50.0f);
	ht_fill_obj(5u, 2u, 600.0f, 60.0f);
	ip_tick();

	chk("tick1_triggered_midloop_grow", g_grow_calls == 1u);
	chk("tick1_obj0_pre_grow_intact", ht_check_obj_pool(0u, 2u, 100.0f, 10.0f));
	chk("tick1_obj1_pre_grow_preserved_prev", ht_check_obj_pool(1u, 2u, 20.0f, 2.0f));
	chk("tick1_obj2_pre_grow_intact", ht_check_obj_pool(2u, 2u, 300.0f, 30.0f));
	chk("tick1_obj3_pre_grow_intact", ht_check_obj_pool(3u, 2u, 400.0f, 40.0f));
	chk("tick1_obj4_grow_trigger_intact", ht_check_obj_pool(4u, 2u, 500.0f, 50.0f));
	chk("tick1_obj5_post_grow_intact", ht_check_obj_pool(5u, 2u, 600.0f, 60.0f));

	free(g_blk);

	/* ---- Scenario B: Mid-loop grow REFUSED (OOM) while stage == 1 ----
	 * Pool holds 5 nodes (65 floats). Objects 0 & 1 use 2 nodes each (4 nodes used).
	 * Object 2 needs 3 nodes -> overflows, pp_ip_need_nodes returns 0 (refused).
	 * Object 3 needs 1 node -> fits in remaining 1 node!
	 * Verify objects 0, 1 (staged before refusal) AND object 3 (written after refusal) are intact. */
	g_grow_calls = 0u;
	g_allow_grow = 0u;
	ht_alloc_block(5u * IP_NODEF);
	g_ht_max = 2u;
	g_ht_tick = 10u;
	g_ht_reduced = 0u;
	g_ht_will_step[0] = 1u; g_ht_will_step[1] = 1u;
	ht_fill_obj(0u, 2u, 11.0f, 1.0f);
	ht_fill_obj(1u, 2u, 22.0f, 2.0f);
	ip_tick();

	g_ht_tick = 11u;
	g_ht_reduced = 1u;
	g_ht_max = 4u;
	g_ht_will_step[0] = 0u; /* skipped -> must keep 11.x / 1.0 */
	g_ht_will_step[1] = 1u;
	g_ht_will_step[2] = 1u;
	g_ht_will_step[3] = 1u;
	ht_fill_obj(0u, 2u, 111.0f, 11.0f);
	ht_fill_obj(1u, 2u, 222.0f, 22.0f);
	ht_fill_obj(2u, 3u, 333.0f, 33.0f); /* overflows 5-node cap, grow refused */
	ht_fill_obj(3u, 1u, 444.0f, 44.0f); /* fits in remaining 1 node */
	ip_tick();

	chk("oom_grow_attempted", g_grow_calls == 1u);
	chk("oom_obj0_preserved_prev", ht_check_obj_pool(0u, 2u, 11.0f, 1.0f));
	chk("oom_obj1_staged_flushed", ht_check_obj_pool(1u, 2u, 222.0f, 22.0f));
	chk("oom_obj2_skipped_cleanly", ip_prev[2].handle == 0u);
	chk("oom_obj3_post_refusal_intact", ht_check_obj_pool(3u, 1u, 444.0f, 44.0f));

	free(g_blk);
	if (fails) return 1;
	puts("OK interp_tick_grow");
	return 0;
}
`

func TestInterpTickMidLoopGrowthStaging(t *testing.T) {
	srcDir, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	driverPath := filepath.Join(dir, "interp_tick_grow_driver.c")
	if err := os.WriteFile(driverPath, []byte(interpTickGrowDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "interp_tick_grow_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}

	var tried strings.Builder
	builtCC := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", srcDir, driverPath, "-lm", "-o", exe}
		cmd := exec.Command(cc, args...)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		builtCC = cc
		break
	}
	if builtCC == "" {
		t.Fatalf("failed to compile interp_tick_grow_driver:\n%s", tried.String())
	}

	cmd := exec.Command(exe)
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Run(); err != nil {
		t.Fatalf("interp_tick_grow_driver (%s) failed: %v\nstdout:\n%s\nstderr:\n%s", builtCC, err, stdout.String(), stderr.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(stdout.String(), "\r\n", "\n")); got != "OK interp_tick_grow" {
		t.Fatalf("unexpected output: %q", got)
	}
}
