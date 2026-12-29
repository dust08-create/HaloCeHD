/* SPDX-License-Identifier: MIT
 * tick_sched.c -- Adaptive Tick Scheduler, Physics Sleep & Stride Core (#1415).
 *
 * #included by src/tick.c (unity build) and compiled standalone by
 * tools/hosttest/tick_refactor_test.go (-O2 -msse -mno-sse2 -Wall -Wextra -Werror).
 * Zero SSE2, zero 64-bit div, zero static .bss, 100% branch-clean.
 */
#include "tick_sched.h"

/* [gov_lv 0..4][class 0..4]:
 *   class 0 = offscreen / Hi-Z occluded -> always-on 15 Hz (stride 2) at gov_lv 0..1, 10 Hz at 2..4
 *   classes 1..4 = visible tiny -> small -> medium -> large (smallest screen-size dropped first) */
const uint8_t tks_div[5][5] = {
	{ 2u, 1u, 1u, 1u, 1u }, /* lv 0: static offscreen/occluded 15 Hz; all visible 30 Hz */
	{ 2u, 2u, 1u, 1u, 1u }, /* lv 1: tiny visible -> 15 Hz */
	{ 3u, 3u, 2u, 1u, 1u }, /* lv 2: offscreen/tiny -> 10 Hz, small -> 15 Hz */
	{ 3u, 3u, 3u, 2u, 1u }, /* lv 3: small -> 10 Hz, medium -> 15 Hz */
	{ 3u, 3u, 3u, 3u, 2u }, /* lv 4: medium -> 10 Hz, large -> 15 Hz */
};

/* Screen-size class (0..5) from bounding radius, squared camera distance, and
 * normalized FOV tangent-squared (1.0 at standard FOV; smaller when sniper-zoomed).
 * Zero sqrtf, zero division. */
uint8_t tks_screen_class(float radius, float dist_sq, float fov_scale_sq,
                         uint8_t in_view, uint8_t hiz_occl)
{
	float r = radius, r5, r2, d2_eff;
	if (!(r >= 0.25f)) r = 0.25f;
	if (r > 64.0f) r = 64.0f;
	r5 = r + TKS_NEAR_PAD;
	if (!(dist_sq >= r5 * r5)) return TKS_CLS_FULL; /* near camera or NaN: always 30 Hz */
	if (!in_view || hiz_occl) return TKS_CLS_OFFSCREEN;

	r2 = r * r;
	d2_eff = dist_sq * ((fov_scale_sq > 0.01f && fov_scale_sq < 4.0f) ? fov_scale_sq : 1.0f);
	if (r2 < TKS_S2_TINY  * d2_eff) return TKS_CLS_TINY;
	if (r2 < TKS_S2_SMALL * d2_eff) return TKS_CLS_SMALL;
	if (r2 < TKS_S2_MED   * d2_eff) return TKS_CLS_MED;
	if (r2 < TKS_S2_LARGE * d2_eff) return TKS_CLS_LARGE;
	return TKS_CLS_FULL;
}

/* Automatic rigid-body physics sleep with 0-tick deterministic wake on damage
 * (hp/shield delta), collision/impulse (vel/ang), player proximity (< 12 wu),
 * explicit wake / parent motion, or multiplayer lockout (#289).
 * Returns 1 if sleeping (caller skips physics update), 0 if awake. */
uint8_t tks_sleep_step(tks_entry_t *e, float dist_sq, float vel_sq, float ang_sq,
                       uint32_t hp_bits, uint32_t sh_bits, uint8_t wake_ev,
                       uint8_t mp_lock)
{
	uint8_t dmg = (uint8_t)((hp_bits != e->prev_hp_bits) | (sh_bits != e->prev_sh_bits));
	uint8_t active;
	e->prev_hp_bits = hp_bits;
	e->prev_sh_bits = sh_bits;

	if (mp_lock || !(e->flags & TKS_FL_RIGID) || (e->flags & TKS_FL_EXEMPT)) {
		e->sleep_cnt = 0u;
		e->flags &= (uint8_t)~(TKS_FL_ASLEEP | TKS_FL_WAKE_REQ);
		return 0u;
	}
	active = (uint8_t)(wake_ev | dmg | ((e->flags & TKS_FL_WAKE_REQ) != 0u) |
	                   !(dist_sq >= TKS_WAKE_PROX_SQ) |
	                   !(vel_sq <= TKS_VEL_EPS_SQ) |
	                   !(ang_sq <= TKS_ANG_EPS_SQ));
	e->flags &= (uint8_t)~TKS_FL_WAKE_REQ;
	if (active) {
		e->sleep_cnt = 0u;
		e->flags &= (uint8_t)~TKS_FL_ASLEEP;
		return 0u;
	}
	if (e->sleep_cnt < TKS_SLEEP_TICKS) e->sleep_cnt++;
	if (e->sleep_cnt >= TKS_SLEEP_TICKS) {
		e->flags |= TKS_FL_ASLEEP;
		e->stride = 0u;
		return 1u;
	}
	return 0u;
}

/* Compute active tick stride (0=asleep, 1=30Hz, 2=15Hz, 3=10Hz) for an object root.
 * Includes high-speed tunneling guard (v * stride > 0.5 * r -> stride 1) and MP lock. */
uint8_t tks_eval_stride(const tks_entry_t *e, uint8_t cls, uint8_t gov_lv,
                        float radius, float vel_sq, uint8_t mp_lock)
{
	uint8_t lv, s;
	float r;
	if (e->flags & TKS_FL_EXEMPT) return 1u;
	if (e->flags & TKS_FL_ASLEEP) return 0u;
	if (cls >= TKS_CLS_FULL) return 1u;
	if (mp_lock && cls == TKS_CLS_OFFSCREEN && gov_lv == 0u) return 1u;

	lv = gov_lv > 4u ? 4u : gov_lv;
	s = tks_div[lv][cls];
	if (s > 1u && vel_sq > 0.0f) {
		r = (radius >= 0.25f) ? radius : 0.25f;
		if (vel_sq * (float)(s * s) > TKS_HIGH_SPEED_RATIO_SQ * r * r)
			return 1u;
	}
	return s;
}

/* Unified scheduler decision for object idx in attachment group root_idx.
 * Updates tbl[root_idx] when idx == root_idx, propagates root's stride & phase
 * to attached children so attachment groups never desync. */
uint8_t tks_should_step(tks_entry_t *tbl, uint32_t cap, uint16_t idx, uint16_t root_idx,
                        uint32_t tick_seq, uint8_t cls, uint8_t gov_lv,
                        float radius, float dist_sq, float vel_sq, float ang_sq,
                        uint32_t hp_bits, uint32_t sh_bits, uint8_t wake_ev,
                        uint8_t mp_lock, uint8_t *out_stride)
{
	tks_entry_t *e, *r;
	uint8_t s, step;
	if (!tbl || idx >= cap || root_idx >= cap) {
		*out_stride = 1u;
		return 1u;
	}
	e = &tbl[idx];
	r = &tbl[root_idx];
	e->root_idx = root_idx;
	if (idx == root_idx) {
		r->cls = cls;
		if (tks_sleep_step(r, dist_sq, vel_sq, ang_sq, hp_bits, sh_bits, wake_ev, mp_lock)) {
			*out_stride = 0u;
			return 0u;
		}
		r->stride = tks_eval_stride(r, cls, gov_lv, radius, vel_sq, mp_lock);
	} else {
		e->cls = r->cls;
		e->stride = r->stride;
	}
	s = r->stride;
	*out_stride = s;
	step = tks_phase_match((uint32_t)root_idx, tick_seq, s);
	if (step) e->last_step_tick = (uint16_t)tick_seq;
	return step;
}

void tks_mark_wake(tks_entry_t *tbl, uint32_t cap, uint16_t idx)
{
	if (!tbl || idx >= cap) return;
	tbl[idx].flags |= TKS_FL_WAKE_REQ;
	tbl[idx].flags &= (uint8_t)~TKS_FL_ASLEEP;
	tbl[idx].sleep_cnt = 0u;
}
