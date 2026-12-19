/* SPDX-License-Identifier: MIT
 * obj_light_probe.h - #1101 Top-2 render saving: q_object_lighting_get (0x0005AE10) miss-rate probe.
 *
 * TELEM-only header (0 B release/playtest). Pure integer arithmetic (no float).
 * Direct-mapped 64-entry table keyed by (object handle, position bucket, frame).
 */
#ifdef TELEM
#ifndef H7_OBJ_LIGHT_PROBE_H
#define H7_OBJ_LIGHT_PROBE_H

#define H7_OLP_SLOTS 64u

struct h7_olp_slot {
    unsigned int valid;
    unsigned int handle;
    unsigned int pos_bucket;
    unsigned int frame;
};

struct h7_obj_light_probe {
    unsigned int calls;
    unsigned int hits;
    unsigned int misses;
    struct h7_olp_slot slots[H7_OLP_SLOTS];
};

static inline void h7_olp_reset(struct h7_obj_light_probe *p)
{
    unsigned int i;
    if (!p)
        return;
    p->calls = 0u;
    p->hits = 0u;
    p->misses = 0u;
    for (i = 0u; i < H7_OLP_SLOTS; i++) {
        p->slots[i].valid = 0u;
        p->slots[i].handle = 0u;
        p->slots[i].pos_bucket = 0u;
        p->slots[i].frame = 0u;
    }
}

/* Record one q_object_lighting_get lookup. Returns 1u on hit, 0u on miss/null. */
static inline unsigned int h7_olp_record(struct h7_obj_light_probe *p,
                                         unsigned int handle,
                                         unsigned int pos_bucket,
                                         unsigned int frame)
{
    struct h7_olp_slot *sl;
    if (!p)
        return 0u;
    p->calls++;
    sl = &p->slots[(handle ^ (handle >> 6)) & (H7_OLP_SLOTS - 1u)];
    if (sl->valid && sl->handle == handle &&
        sl->pos_bucket == pos_bucket && sl->frame == frame) {
        p->hits++;
        return 1u;
    }
    p->misses++;
    sl->valid = 1u;
    sl->handle = handle;
    sl->pos_bucket = pos_bucket;
    sl->frame = frame;
    return 0u;
}

/* Hit rate in integer basis points (0..10000 = 0.00%..100.00%); 0 when calls == 0. */
static inline unsigned int h7_olp_hit_rate_bps(const struct h7_obj_light_probe *p)
{
    if (!p || p->calls == 0u)
        return 0u;
    return (unsigned int)(((unsigned long long)p->hits * 10000ULL) / (unsigned long long)p->calls);
}

#endif /* H7_OBJ_LIGHT_PROBE_H */
#endif /* TELEM */
