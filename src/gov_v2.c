/* SPDX-License-Identifier: MIT
 * gov_v2.c -- Clean-Sheet Governor v2 Dual-Horizon Implementation (#1387).
 *
 * #included by src/gov.c (unity build) and compiled standalone by
 * tools/hosttest/gov_v2_test.go (-O2 -msse -mno-sse2 -Wall -Wextra -Werror).
 * Pure 32-bit integer arithmetic: zero SSE2, zero __udivdi3, zero dead branches.
 */
#ifndef H7_GOV_V2_HOSTTEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os", "no-tree-vectorize")
#else
#include <string.h>
#endif
#include "gov_v2.h"

static const gov2_knob_t gov2_knob_defaults[GOV2_KNOB_N] = {
	/* max_step, bn_mask,                       vis_q4, flags,                save_us, rsv */
	{ 4u, GOV2_BN_GPU,                          16u,  GOV2_KF_SMOOTH_DWELL,  450u, 0u }, /* GK2_DEC   (v=1,g=0) */
	{ 4u, GOV2_BN_GPU,                          80u,  0u,                    800u, 0u }, /* GK2_RAD   (v=3,g=2) */
	{ 5u, GOV2_BN_GPU,                          64u,  0u,                    700u, 0u }, /* GK2_TFILT (v=4,g=0) */
	{ 4u, GOV2_BN_GPU | GOV2_BN_CPU,            48u,  0u,                    600u, 0u }, /* GK2_SHD   (v=2,g=1) */
	{ 1u, GOV2_BN_GPU,                          80u,  0u,                    750u, 0u }, /* GK2_WLDN  (v=5,g=0; #1190) */
	{ 5u, GOV2_BN_GPU,                         128u,  0u,                   1100u, 0u }, /* GK2_RES   (v=5,g=3; #1190) */
	{ 2u, GOV2_BN_CPU | GOV2_BN_N1,              4u,  0u,                    500u, 0u }, /* GK2_LTRI  (v=0,g=0) */
	{ 4u, GOV2_BN_CPU | GOV2_BN_N1 | GOV2_BN_GPU, 48u, 0u,                   650u, 0u }, /* GK2_PTL   (v=2,g=1) */
	{ 4u, GOV2_BN_CPU | GOV2_BN_N1,             96u,  0u,                    700u, 0u }, /* GK2_TL    (v=4,g=2) */
	{ 4u, GOV2_BN_CPU | GOV2_BN_N1,             80u,  0u,                    800u, 0u }, /* GK2_AI    (v=0,g=5) */
};

void gov2_init(gov2_state_t *g)
{
	memset(g, 0, sizeof(*g));
	g->last_knob = 0xFFu;
	g->ltri_ok = 1u;
	memcpy(g->knobs, gov2_knob_defaults, sizeof(gov2_knob_defaults));
}

void gov2_frame_start(gov2_state_t *g)
{
	memcpy(g->intra_lv, g->base_lv, sizeof(g->intra_lv));
	g->trim_mask = 0u;
}

/* Branchless marginal-utility shed selector: ranks by (step_save_us << 8) / vis_cost_q4.
 * Shared by gov2_step_inter() (base_lv) and gov2_intra_eval() (intra_lv) so GK2_WLDN (80)
 * and GK2_RES (128) NEVER shed ahead of cheaper / higher-utility knobs (#1190/#1387). */
int gov2_select_knob_lv(const gov2_state_t *g, const uint8_t lv[GOV2_KNOB_N],
                        uint8_t bn, uint16_t allow_mask)
{
	int best = -1;
	uint32_t best_sc = 0u, i;

	for (i = 0u; i < GOV2_KNOB_N; i++) {
		const gov2_knob_t *k = &g->knobs[i];
		uint32_t ok  = (uint32_t)((allow_mask & (1u << i)) != 0u) &
		               (uint32_t)((k->bn_mask & bn) != 0u) &
		               (uint32_t)(lv[i] < k->max_step);
		uint32_t sc  = (((uint32_t)k->step_save_us << 8) / (uint32_t)k->vis_cost_q4) & (0u - ok);
		uint32_t win = (uint32_t)(sc > best_sc);
		best_sc = (sc & (0u - win)) | (best_sc & ~(0u - win));
		best    = (int)(((uint32_t)i & (0u - win)) | ((uint32_t)best & ~(0u - win)));
	}
	return best;
}

/* Intra-frame remaining-budget evaluation at checkpoints CP_TICK..CP_LGT (0..4).
 * Only mutates transient intra_lv[] on zero-flicker downstream knobs (LTRI, PTL,
 * WLDN). Never touches base_lv[] and never touches GK2_DEC (blood decals).
 * #1190: GK2_WLDN is strictly gated on gov2_select_knob_lv() == GK2_WLDN so no
 * hardcoded fast-path ever drops normal-perturbed reflections ahead of cheaper knobs. */
uint8_t gov2_intra_eval(gov2_state_t *g, uint32_t cp, uint32_t elapsed_us,
                        uint32_t rem_n1_us, int32_t lead_us, uint32_t tgt_us,
                        uint16_t allow_mask)
{
	uint32_t proj;

	g->tail_us[cp] = g->tail_us[cp] ? ((g->tail_us[cp] * 3u + rem_n1_us) >> 2) : rem_n1_us;
	proj = elapsed_us + rem_n1_us;
	if (proj > tgt_us || lead_us < 0) {
		uint32_t l_ok = (uint32_t)(g->ltri_ok != 0u) &
		                (uint32_t)((allow_mask & (1u << GK2_LTRI)) != 0u) &
		                (uint32_t)(g->intra_lv[GK2_LTRI] < g->knobs[GK2_LTRI].max_step);
		uint32_t p_ok = (uint32_t)(cp <= GOV2_CP_OBJ) &
		                (uint32_t)(proj > tgt_us + 800u) &
		                (uint32_t)((allow_mask & (1u << GK2_PTL)) != 0u) &
		                (uint32_t)(g->intra_lv[GK2_PTL] < g->knobs[GK2_PTL].max_step);
		uint32_t w_ok;
		g->intra_lv[GK2_LTRI] = (uint8_t)(g->intra_lv[GK2_LTRI] + l_ok);
		g->trim_mask |= (uint8_t)(l_ok * GOV2_TRIM_LTRI);
		g->intra_lv[GK2_PTL]  = (uint8_t)(g->intra_lv[GK2_PTL] + p_ok);
		g->trim_mask |= (uint8_t)(p_ok * GOV2_TRIM_PTL);
		w_ok = (uint32_t)(cp <= GOV2_CP_BSP1) &
		       (uint32_t)(proj > tgt_us + 1600u) &
		       (uint32_t)(gov2_select_knob_lv(g, g->intra_lv, GOV2_BN_GPU, allow_mask) == (int)GK2_WLDN);
		g->intra_lv[GK2_WLDN] = (uint8_t)(g->intra_lv[GK2_WLDN] | w_ok);
		g->trim_mask |= (uint8_t)(w_ok * GOV2_TRIM_WLDN);
	}
	return g->trim_mask;
}

/* Inter-frame steady-state controller:
 *   1. 3-frame rolling median on (cpu_us, gpu_us, lead_us) rejects single-frame spikes.
 *   2. Bottleneck priority: N+1 starve (lead < 0) > GPU > CPU > headroom.
 *   3. Asymmetric deadband [-900, +300] us + Q8 PI with anti-windup.
 *   4. Marginal-utility shed (step_save_us / vis_cost_q4) & highest-impact restore
 *      with per-knob continuous headroom dwell (GK2_DEC >= 60f @30Hz / 120f @60Hz).
 * Returns +1 on shed, -1 on restore, 0 on hold/deadband. */
int gov2_step_inter(gov2_state_t *g, uint32_t cpu_us, uint32_t gpu_us,
                    int32_t lead_us, uint32_t tgt_us, uint16_t allow_mask,
                    uint8_t intra_trimmed)
{
	uint32_t idx = g->r_idx % 3u;
	uint32_t mc, mg, i;
	int32_t ml, err, e_eff, kp, ki, u, next_i;
	uint8_t bn = GOV2_BN_NONE;
	uint16_t smooth_dwell = (tgt_us <= 20000u) ? GOV2_DWELL_SMOOTH_60HZ : GOV2_DWELL_SMOOTH_30HZ;

	g->r_idx++;
	if (g->r_idx == 1u) {
		for (i = 0u; i < 3u; i++) {
			g->r_cpu[i] = cpu_us;
			g->r_gpu[i] = gpu_us;
			g->r_lead[i] = lead_us;
		}
	} else {
		g->r_cpu[idx] = cpu_us;
		g->r_gpu[idx] = gpu_us;
		g->r_lead[idx] = lead_us;
	}

	mc = gov2_med3u(g->r_cpu[0], g->r_cpu[1], g->r_cpu[2]);
	mg = gov2_med3u(g->r_gpu[0], g->r_gpu[1], g->r_gpu[2]);
	ml = gov2_med3s(g->r_lead[0], g->r_lead[1], g->r_lead[2]);

	{
		uint32_t is_gpu  = (uint32_t)(mg > tgt_us);
		uint32_t is_n1   = (uint32_t)((ml < 0) & ((mc >= mg) | (!is_gpu)));
		uint32_t is_cpu  = (uint32_t)((!is_n1) & (mc > tgt_us));
		uint32_t ltri_ok = (uint32_t)((mg < tgt_us) | (mg + 2000u < mc));
		uint32_t mx      = mc > mg ? mc : mg;
		int32_t  e_fr    = (int32_t)mx - (int32_t)tgt_us;
		int32_t  e_n1    = -ml + 500;
		int32_t  use_n1  = -(int32_t)(is_n1 & (uint32_t)(e_n1 > e_fr));
		bn  = (uint8_t)((is_n1 * GOV2_BN_N1) | (is_gpu * GOV2_BN_GPU) | (is_cpu * GOV2_BN_CPU));
		err = (e_n1 & use_n1) | (e_fr & ~use_n1);
		g->ltri_ok = (uint8_t)ltri_ok;
		allow_mask &= (uint16_t)~((uint32_t)(!ltri_ok) << GK2_LTRI);
		g->base_lv[GK2_LTRI] &= (uint8_t)(0u - ltri_ok); /* light clip requires GPU headroom */
	}
	g->last_bn = bn;
	g->last_knob = 0xFFu;

	if (err < -GOV2_DEADBAND_REST_US && !intra_trimmed) {
		for (i = 0u; i < GOV2_KNOB_N; i++)
			g->dwell_fr[i] = (uint16_t)(g->dwell_fr[i] +
				(uint16_t)((g->base_lv[i] != 0u) & (g->dwell_fr[i] < 0xFFFFu)));
	} else {
		for (i = 0u; i < GOV2_KNOB_N; i++)
			g->dwell_fr[i] = 0u;
	}

	if (err > GOV2_DEADBAND_SHED_US) {
		e_eff = err - GOV2_DEADBAND_SHED_US;
		kp = 64;
		ki = 24;
		g->pi_i = g->pi_i < 0 ? 0 : g->pi_i;
	} else if (err < -GOV2_DEADBAND_REST_US && !intra_trimmed) {
		e_eff = err + GOV2_DEADBAND_REST_US;
		kp = 48;
		ki = 24;
		g->pi_i = g->pi_i > 0 ? 0 : g->pi_i;
	} else {
		g->pi_i = (g->pi_i * 240) >> 8;
		return 0;
	}

	next_i = g->pi_i + ((ki * e_eff) >> 8);
	next_i = next_i > 4096 ? 4096 : (next_i < -4096 ? -4096 : next_i);
	u = ((kp * e_eff) >> 8) + next_i;

	if (u >= 1024) {
		int best = gov2_select_knob_lv(g, g->base_lv, bn, allow_mask);
		if (best >= 0) {
			g->base_lv[best]++;
			g->dwell_fr[best] = 0u;
			g->pi_i = 0;
			g->last_knob = (uint8_t)best;
			return 1;
		}
		return 0; /* anti-windup: saturated */
	}

	if (u <= -1024) {
		uint32_t hr = ((uint32_t)(-err) * 85u) / 100u;
		int best = -1;
		uint32_t best_cost = 0u;
		for (i = 0u; i < GOV2_KNOB_N; i++) {
			const gov2_knob_t *k = &g->knobs[i];
			uint16_t need = (k->flags & GOV2_KF_SMOOTH_DWELL) ? smooth_dwell : GOV2_DWELL_FAST_FR;
			if (!(allow_mask & (1u << i)) || !g->base_lv[i]) continue;
			if (g->dwell_fr[i] < need || (uint32_t)k->step_save_us > hr) continue;
			if ((uint32_t)k->vis_cost_q4 > best_cost) {
				best_cost = k->vis_cost_q4;
				best = (int)i;
			}
		}
		if (best >= 0) {
			g->base_lv[best]--;
			g->dwell_fr[best] = 0u;
			g->pi_i = 0;
			g->last_knob = (uint8_t)best;
			return -1;
		}
		return 0; /* anti-windup: held by dwell/headroom or at 0 */
	}

	g->pi_i = next_i;
	return 0;
}

void gov2_mem_weights(const gov2_state_t *g, uint32_t tgt_us,
                      uint8_t mem_press, uint32_t refaults,
                      gov2_mem_arb_t *out)
{
	uint32_t mc = gov2_med3u(g->r_cpu[0], g->r_cpu[1], g->r_cpu[2]);
	uint32_t mg = gov2_med3u(g->r_gpu[0], g->r_gpu[1], g->r_gpu[2]);
	int32_t  ml = gov2_med3s(g->r_lead[0], g->r_lead[1], g->r_lead[2]);
	uint32_t cq = (mc * 255u) / tgt_us;
	uint32_t gq = (mg * 255u) / tgt_us;

	cq += (uint32_t)(-(int32_t)(ml < 0)) & 64u;
	cq = cq > 255u ? 255u : cq;
	gq = gq > 255u ? 255u : gq;
	out->w_cpu_q8    = (uint16_t)cq;
	out->w_gpu_q8    = (uint16_t)gq;
	out->mem_press   = mem_press;
	out->psi_refault = (uint8_t)(refaults >= GOV2_PSI_REFAULT_THR);
	out->rsv[0] = 0u;
	out->rsv[1] = 0u;
}

#ifndef H7_GOV_V2_HOSTTEST
#pragma GCC pop_options
#endif
