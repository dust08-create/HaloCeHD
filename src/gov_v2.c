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
	{ 4u, GOV2_BN_GPU,                          16u,  GOV2_KF_SMOOTH_DWELL,  450u, 0u }, /* GK2_DEC   */
	{ 4u, GOV2_BN_GPU,                          80u,  0u,                    500u, 0u }, /* GK2_RAD   */
	{ 5u, GOV2_BN_GPU,                          64u,  GOV2_KF_SMOOTH_DWELL,  350u, 0u }, /* GK2_TFILT */
	{ 4u, GOV2_BN_GPU | GOV2_BN_CPU,            48u,  0u,                    400u, 0u }, /* GK2_SHD   */
	{ 1u, GOV2_BN_GPU,                          64u,  0u,                   1100u, 0u }, /* GK2_WLDN  */
	{ 5u, GOV2_BN_GPU,                         112u,  0u,                   1200u, 0u }, /* GK2_RES   */
	{ 2u, GOV2_BN_CPU | GOV2_BN_N1,              4u,  0u,                    500u, 0u }, /* GK2_LTRI  */
	{ 4u, GOV2_BN_CPU | GOV2_BN_N1 | GOV2_BN_GPU, 48u, 0u,                   650u, 0u }, /* GK2_PTL   */
	{ 4u, GOV2_BN_CPU | GOV2_BN_N1,             96u,  0u,                    700u, 0u }, /* GK2_TL    */
	{ 4u, GOV2_BN_CPU | GOV2_BN_N1,             80u,  0u,                    800u, 0u }, /* GK2_AI    */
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

/* Intra-frame remaining-budget evaluation at checkpoints CP_TICK..CP_LGT (0..4).
 * Only mutates transient intra_lv[] on zero-flicker downstream knobs (LTRI, PTL,
 * WLDN). Never touches base_lv[] and never touches GK2_DEC (blood decals). */
uint8_t gov2_intra_eval(gov2_state_t *g, uint32_t cp, uint32_t elapsed_us,
                        uint32_t rem_n1_us, int32_t lead_us, uint32_t tgt_us,
                        uint16_t allow_mask)
{
	uint32_t proj;

	g->tail_us[cp] = g->tail_us[cp] ? ((g->tail_us[cp] * 3u + rem_n1_us) >> 2) : rem_n1_us;
	proj = elapsed_us + rem_n1_us;
	if (proj > tgt_us || lead_us < 0) {
		if (g->ltri_ok && (allow_mask & (1u << GK2_LTRI)) &&
		    g->intra_lv[GK2_LTRI] < g->knobs[GK2_LTRI].max_step) {
			g->intra_lv[GK2_LTRI]++;
			g->trim_mask |= GOV2_TRIM_LTRI;
		}
		if (cp <= GOV2_CP_OBJ && proj > tgt_us + 800u &&
		    (allow_mask & (1u << GK2_PTL)) &&
		    g->intra_lv[GK2_PTL] < g->knobs[GK2_PTL].max_step) {
			g->intra_lv[GK2_PTL]++;
			g->trim_mask |= GOV2_TRIM_PTL;
		}
		if (cp <= GOV2_CP_BSP1 && proj > tgt_us + 1600u &&
		    (allow_mask & (1u << GK2_WLDN)) &&
		    g->intra_lv[GK2_WLDN] < g->knobs[GK2_WLDN].max_step) {
			g->intra_lv[GK2_WLDN] = 1u;
			g->trim_mask |= GOV2_TRIM_WLDN;
		}
	}
	return g->trim_mask;
}

/* Inter-frame steady-state controller (#1387/#1456):
 *   1. 3-frame rolling median on (cpu_us, gpu_eff_us, lead_us) rejects single-frame spikes.
 *   2. Bottleneck priority: N+1 starve (lead < 0) > GPU > CPU > headroom.
 *   3. Hard-deadline asymmetric deadband [-900, 0] us + Q8 PI with anti-windup and
 *      ceiling-rounded integrator (zero small-overshoot truncation stall at 58-59 FPS).
 *   4. Marginal-utility shed (step_save_us / vis_cost_q4) arms per-knob restore cooldown
 *      (3.0 s base, doubling up to 24 s on repeat bounce) & highest-impact restore requires
 *      cooldown == 0 plus unbroken net headroom >= step_save_us + hysteresis margin across
 *      consecutive windows (1.0 s fast, 2.0 s smooth for GK2_DEC / GK2_TFILT).
 * Returns +1 on shed, -1 on restore, 0 on hold/deadband. */
int gov2_step_inter(gov2_state_t *g, uint32_t cpu_us, uint32_t gpu_us,
                    int32_t lead_us, uint32_t tgt_us, uint16_t allow_mask,
                    uint8_t intra_trimmed)
{
	uint32_t idx = g->r_idx % 3u;
	uint32_t mc, mg, i;
	int32_t ml, err, p_term, i_step, u, next_i;
	uint8_t bn = GOV2_BN_NONE;
	uint16_t smooth_dwell = (tgt_us <= 20000u) ? GOV2_DWELL_SMOOTH_60HZ : GOV2_DWELL_SMOOTH_30HZ;
	uint16_t fast_dwell   = (tgt_us <= 20000u) ? GOV2_DWELL_FAST_60HZ   : GOV2_DWELL_FAST_30HZ;
	uint16_t base_cd      = (tgt_us <= 20000u) ? GOV2_COOLDOWN_60HZ     : GOV2_COOLDOWN_30HZ;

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

	for (i = 0u; i < GOV2_KNOB_N; i++) {
		if (g->cooldown_fr[i] != 0u)
			g->cooldown_fr[i]--;
		if (g->bounce_arm_fr[i] != 0u) {
			g->bounce_arm_fr[i]--;
			if (g->bounce_arm_fr[i] == 0u && g->bounce_cnt[i] != 0u) {
				g->bounce_cnt[i]--;
				if (g->bounce_cnt[i] != 0u && g->base_lv[i] == 0u)
					g->bounce_arm_fr[i] = base_cd;
			}
		}
	}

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
		uint32_t hr = ((uint32_t)(-err) * 85u) / 100u;
		for (i = 0u; i < GOV2_KNOB_N; i++) {
			uint32_t need_hr = (uint32_t)g->knobs[i].step_save_us + GOV2_REST_HYST_US +
			                   ((uint32_t)g->bounce_cnt[i] * GOV2_BOUNCE_HYST_US);
			if (g->base_lv[i] != 0u && hr >= need_hr) {
				if (g->dwell_fr[i] < 0xFFFFu)
					g->dwell_fr[i]++;
			} else {
				g->dwell_fr[i] = 0u;
			}
		}
	} else {
		for (i = 0u; i < GOV2_KNOB_N; i++)
			g->dwell_fr[i] = 0u;
	}

	if (err > GOV2_DEADBAND_SHED_US) {
		uint32_t ae = (uint32_t)(err - GOV2_DEADBAND_SHED_US);
		p_term = (int32_t)((64u * ae) >> 8);
		i_step = (int32_t)((24u * ae + 255u) >> 8);
		g->pi_i = g->pi_i < 0 ? 0 : g->pi_i;
	} else if (err < -GOV2_DEADBAND_REST_US && !intra_trimmed) {
		uint32_t ae = (uint32_t)(-(err + GOV2_DEADBAND_REST_US));
		p_term = -(int32_t)((48u * ae) >> 8);
		i_step = -(int32_t)((24u * ae + 255u) >> 8);
		g->pi_i = g->pi_i > 0 ? 0 : g->pi_i;
	} else {
		g->pi_i = (g->pi_i * 240) >> 8;
		return 0;
	}

	next_i = g->pi_i + i_step;
	next_i = next_i > 4096 ? 4096 : (next_i < -4096 ? -4096 : next_i);
	u = p_term + next_i;

	if (u >= 1024) {
		int best = -1;
		uint32_t best_sc = 0u;
		for (i = 0u; i < GOV2_KNOB_N; i++) {
			const gov2_knob_t *k = &g->knobs[i];
			uint32_t sc;
			if (!(allow_mask & (1u << i)) || !(k->bn_mask & bn)) continue;
			if (g->base_lv[i] >= k->max_step || !k->step_save_us) continue;
			sc = ((uint32_t)k->step_save_us << 8) / (uint32_t)k->vis_cost_q4;
			if (sc > best_sc) { best_sc = sc; best = (int)i; }
		}
		if (best >= 0) {
			g->base_lv[best]++;
			g->dwell_fr[best] = 0u;
			if (g->bounce_arm_fr[best] != 0u) {
				if (g->bounce_cnt[best] < GOV2_BOUNCE_MAX)
					g->bounce_cnt[best]++;
				g->bounce_arm_fr[best] = 0u;
			}
			g->cooldown_fr[best] = (uint16_t)(base_cd << g->bounce_cnt[best]);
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
			uint16_t need = (k->flags & GOV2_KF_SMOOTH_DWELL) ? smooth_dwell : fast_dwell;
			uint32_t need_hr = (uint32_t)k->step_save_us + GOV2_REST_HYST_US +
			                   ((uint32_t)g->bounce_cnt[i] * GOV2_BOUNCE_HYST_US);
			if (!(allow_mask & (1u << i)) || !g->base_lv[i]) continue;
			if (g->cooldown_fr[i] != 0u || g->dwell_fr[i] < need || hr < need_hr) continue;
			if ((uint32_t)k->vis_cost_q4 > best_cost) {
				best_cost = k->vis_cost_q4;
				best = (int)i;
			}
		}
		if (best >= 0) {
			g->base_lv[best]--;
			g->dwell_fr[best] = 0u;
			g->bounce_arm_fr[best] = base_cd;
			g->pi_i = 0;
			g->last_knob = (uint8_t)best;
			return -1;
		}
		return 0; /* anti-windup: held by cooldown/dwell/headroom or at 0 */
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
