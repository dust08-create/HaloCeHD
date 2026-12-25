/* SPDX-License-Identifier: MIT
 * gov_lookahead.h - #1260: intra-frame budget-aware governor lookahead core.
 * Included by src/gov.c and tools/hosttest/gov_lookahead_test.go. */
#ifndef H7_GOV_LOOKAHEAD_H
#define H7_GOV_LOOKAHEAD_H

#define GOV_LA_CP_N 2u

struct gov_la_state {
    u32 tail_us[GOV_LA_CP_N]; /* 7/8 EWMA of remaining render CPU after checkpoint cp */
    u32 cp_us[GOV_LA_CP_N];   /* elapsed render CPU at checkpoint cp on current frame */
    u8  trim;                 /* monotonic per-frame trim mask (bit 0 = post-OBJ, bit 1 = post-BSP1) */
    u8  rsv[3];
};

static inline u8 gov_la_eval(struct gov_la_state *s, u32 cp, u32 el_us, u32 tgt_us)
{
    s->cp_us[cp] = el_us;
    if (el_us + s->tail_us[cp] > tgt_us)
        s->trim |= (u8)(1u << cp);
    return s->trim;
}

static inline void gov_la_close(struct gov_la_state *s, u32 tot_us)
{
    u32 i;
    for (i = 0u; i < GOV_LA_CP_N; i++) {
        u32 d = tot_us - s->cp_us[i];
        u32 rem = d & (u32)(-(s32)(tot_us > s->cp_us[i]));
        s->tail_us[i] = (s->tail_us[i] * 7u + rem) >> 3;
    }
    s->trim = 0u;
}

#endif /* H7_GOV_LOOKAHEAD_H */
