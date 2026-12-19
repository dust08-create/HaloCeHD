/* refl_elastic.h - Elastic 1/8x..1/2x R5G6B5 + GEAA planar reflection ladder (#1004 PR 1/2a).
 * Pure inline math: zero MMIO, zero Halo hooks, 0 B release/playtest impact until wired.
 * Format: 16-bit R5G6B5 (2 B/px, dithered, constant alpha 0), NV2A 64-byte aligned pitch. */
#ifndef H7_REFL_ELASTIC_H
#define H7_REFL_ELASTIC_H

#define REFL_ELASTIC_RUNGS      4u
#define REFL_ELASTIC_PITCH_ALN  64u
#define REFL_ELASTIC_BPP        2u  /* R5G6B5 */

#define REFL_RUNG_1_8  0u
#define REFL_RUNG_1_4  1u
#define REFL_RUNG_1_3  2u
#define REFL_RUNG_1_2  3u
#define REFL_RUNG_NONE 0xFFu

#define REFL_UP_HOLD_FRAMES  90u
#define REFL_UP_MARGIN_PCT   10u

struct refl_elastic_rung {
    u32 w;
    u32 h;
    u32 pitch_bytes; /* aligned up to 64 B for NV2A */
    u32 bytes;       /* pitch_bytes * h */
};

struct refl_elastic_state {
    u32 cur_rung;
    u32 up_hold_frames;
};

static inline u32 refl_elastic_align_pitch(u32 w)
{
    u32 raw = w * REFL_ELASTIC_BPP;
    return (raw + (REFL_ELASTIC_PITCH_ALN - 1u)) & ~(REFL_ELASTIC_PITCH_ALN - 1u);
}

static inline struct refl_elastic_rung refl_elastic_rung_info(u32 rung_idx, u32 is_720p)
{
    static const u32 w720[REFL_ELASTIC_RUNGS] = { 160u, 320u, 426u, 640u };
    static const u32 h720[REFL_ELASTIC_RUNGS] = {  90u, 180u, 240u, 360u };
    static const u32 w480[REFL_ELASTIC_RUNGS] = {  80u, 160u, 213u, 320u };
    static const u32 h480[REFL_ELASTIC_RUNGS] = {  60u, 120u, 160u, 240u };
    struct refl_elastic_rung r;
    if (rung_idx >= REFL_ELASTIC_RUNGS)
        rung_idx = REFL_ELASTIC_RUNGS - 1u;
    r.w = is_720p ? w720[rung_idx] : w480[rung_idx];
    r.h = is_720p ? h720[rung_idx] : h480[rung_idx];
    r.pitch_bytes = refl_elastic_align_pitch(r.w);
    r.bytes = r.pitch_bytes * r.h;
    return r;
}

/* Pick highest rung <= governor pressure cap that fits inside free_bytes.
 * Returns REFL_RUNG_NONE when even the 1/8x rung does not fit (fail-closed OOM). */
static inline u32 refl_elastic_pick_rung(u32 free_bytes, u32 gov_pressure_pct, u32 is_720p)
{
    u32 cap;
    u32 idx;
    if (gov_pressure_pct >= 85u)
        cap = REFL_RUNG_1_8;
    else if (gov_pressure_pct >= 70u)
        cap = REFL_RUNG_1_4;
    else if (gov_pressure_pct >= 50u)
        cap = REFL_RUNG_1_3;
    else
        cap = REFL_RUNG_1_2;

    for (idx = cap + 1u; idx-- > 0u; ) {
        if (refl_elastic_rung_info(idx, is_720p).bytes <= free_bytes)
            return idx;
    }
    return REFL_RUNG_NONE;
}

/* Step elastic rung state with immediate downshift and 90-frame / 10-pt upshift hysteresis. */
static inline u32 refl_elastic_step_rung(struct refl_elastic_state *st, u32 free_bytes, u32 gov_pressure_pct, u32 is_720p)
{
    u32 target = refl_elastic_pick_rung(free_bytes, gov_pressure_pct, is_720p);
    if (target == REFL_RUNG_NONE || st->cur_rung == REFL_RUNG_NONE || target < st->cur_rung) {
        st->cur_rung = target;
        st->up_hold_frames = 0u;
        return st->cur_rung;
    }
    if (target > st->cur_rung) {
        u32 margin_pct = (gov_pressure_pct <= 100u - REFL_UP_MARGIN_PCT) ? (gov_pressure_pct + REFL_UP_MARGIN_PCT) : 100u;
        u32 margin_target = refl_elastic_pick_rung(free_bytes, margin_pct, is_720p);
        if (margin_target != REFL_RUNG_NONE && margin_target > st->cur_rung) {
            st->up_hold_frames++;
            if (st->up_hold_frames >= REFL_UP_HOLD_FRAMES) {
                st->cur_rung = margin_target;
                st->up_hold_frames = 0u;
            }
            return st->cur_rung;
        }
    }
    st->up_hold_frames = 0u;
    return st->cur_rung;
}

/* Enable GEAA on the reflection pass iff main GEAA is ON and rung <= 1/2x. */
static inline u32 refl_elastic_want_geaa(u32 main_geaa_on, u32 rung_idx)
{
    return (main_geaa_on != 0u && rung_idx <= REFL_RUNG_1_2) ? 1u : 0u;
}

#endif /* H7_REFL_ELASTIC_H */
