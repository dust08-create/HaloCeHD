/* SPDX-License-Identifier: MIT
 * d3d_rs_shadow.h - #1101 Top-1 render saving: 0x001820F0 SetRenderState shadow early-out helper.
 *
 * Pure freestanding C99/C11 header (0 B release/playtest until wired by later slices).
 * 160-entry cache covering Xbox D3D8 D3DRS_* state slots:
 *   - 5 x 32-bit valid bitmask words (20 B)
 *   - 160 x 32-bit cached values (640 B)
 *   - Total: 660 B (fixed, zero heap allocation)
 *
 * Semantics:
 *   - d3d_rs_should_emit(): returns 0u if valid and unchanged (skip emit),
 *     otherwise records the new value, marks valid, and returns 1u (emit).
 *   - Out-of-range state (>= D3D_RS_SHADOW_MAX) or null s always fails open (returns 1u).
 *   - d3d_rs_invalidate_all(): clears all valid bits for device reset / res-switch / flush safety.
 */
#ifndef H7_D3D_RS_SHADOW_H
#define H7_D3D_RS_SHADOW_H

#define D3D_RS_SHADOW_MAX   160u
#define D3D_RS_SHADOW_WORDS (D3D_RS_SHADOW_MAX / 32u)

struct d3d_rs_shadow {
    unsigned int valid[D3D_RS_SHADOW_WORDS];
    unsigned int value[D3D_RS_SHADOW_MAX];
};

_Static_assert(D3D_RS_SHADOW_MAX == D3D_RS_SHADOW_WORDS * 32u,
               "D3D_RS_SHADOW_MAX must be a multiple of 32");
_Static_assert(sizeof(struct d3d_rs_shadow) == 660u,
               "d3d_rs_shadow must be 660 B (20 B mask + 640 B values)");

static inline void d3d_rs_invalidate_all(struct d3d_rs_shadow *s)
{
    unsigned int i;
    if (!s)
        return;
    for (i = 0u; i < D3D_RS_SHADOW_WORDS; i++)
        s->valid[i] = 0u;
}

static inline unsigned int d3d_rs_should_emit(struct d3d_rs_shadow *s,
                                              unsigned int state,
                                              unsigned int value)
{
    unsigned int word, bit, was_valid, same;
    if (!s || state >= D3D_RS_SHADOW_MAX)
        return 1u; /* fail open */
    word = state >> 5;
    bit = 1u << (state & 31u);
    was_valid = (s->valid[word] & bit) != 0u;
    same = (s->value[state] == value);
    if (was_valid & same)
        return 0u; /* early-out skip */
    s->value[state] = value;
    s->valid[word] |= bit;
    return 1u; /* emit */
}

#endif /* H7_D3D_RS_SHADOW_H */
