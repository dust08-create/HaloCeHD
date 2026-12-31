#include "gpu_preempt.h"
#include "memory.h"

/* GP_PACK_BEGIN */
#ifndef GP_SLOT_TYPES_DEFINED
#define GP_SLOT_TYPES_DEFINED
struct gp_slot {
    u32 va, lin, rs_bits, ps_texmodes, strm0_off, poff_scale, poff_bias, meta;
};
struct gp_raw_slot {
    u32 rs_zen, rs_zwrite, rs_ablend, rs_atest, rs_fog, rs_sen, rs_poff_en, ps_has;
    u32 rs_ff, rs_cwrite, rs_zfunc, rs_cull;
    u32 vs_start, strm0_stride, strm0_off;
    u32 ps_texmodes, rs_poff_scale, rs_poff_bias;
    u32 frame16, gen8, used, fidx, tag;
};
#endif

static u32 gp_nv_col_fmt(u32 d3d_fmt)
{
    switch (d3d_fmt & 0xFFu) {
    case 0x06u: case 0x07u: case 0x12u: case 0x1Du: case 0x1Eu: return 0x08u; /* GS_LIN_A8R8G8B8=0x12 */
    case 0x05u: case 0x11u: return 0x03u; /* R5G6B5 */
    case 0x04u: case 0x10u: return 0x02u; /* X1R5G5B5 */
    default: return 0u;
    }
}

static u32 gp_nv_z_fmt(u32 d3d_fmt, float *zscale)
{
    switch (d3d_fmt & 0xFFu) {
    case 0x2Au: case 0x2Bu: case 0x2Eu: if (zscale) *zscale = 16777215.0f; return 0x20u; /* GS_LIN_D24S8=0x2E */
    case 0x2Cu: case 0x30u: if (zscale) *zscale = 65535.0f; return 0x10u; /* LIN_D16 */
    default: return 0u;
    }
}

static u32 gp_pack_slot(struct gp_slot *dst, const struct gp_raw_slot *s)
{
    u32 cw, zf, cu, ff, sd;
    if (s->rs_ff != 0x900u && s->rs_ff != 0x901u) return 0u;
    if (s->rs_cull != 0u && s->rs_cull != 0x900u && s->rs_cull != 0x901u) return 0u;
    if (s->rs_cwrite & ~0x01010101u) return 0u;
    if ((s->rs_zfunc & ~7u) != 0x200u) return 0u;
    if (s->vs_start >= 136u) return 0u;
    if ((s->strm0_stride & 3u) || (s->strm0_stride >> 2) > 63u) return 0u;
    if (s->fidx >= GP_FSNAP_MAX) return 0u;

    ff = (s->rs_ff == 0x901u) ? 1u : 0u;
    cw = ((s->rs_cwrite & 0x00000001u) ? 1u : 0u)
       | ((s->rs_cwrite & 0x00000100u) ? 2u : 0u)
       | ((s->rs_cwrite & 0x00010000u) ? 4u : 0u)
       | ((s->rs_cwrite & 0x01000000u) ? 8u : 0u);
    zf = s->rs_zfunc & 7u;
    cu = (s->rs_cull == 0u) ? 0u : ((s->rs_cull == 0x900u) ? 1u : 2u);
    sd = s->strm0_stride >> 2;

    dst->rs_bits = ((s->rs_zen != 0u)     << 0)
                 | ((s->rs_zwrite != 0u)  << 1)
                 | ((s->rs_ablend != 0u)  << 2)
                 | ((s->rs_atest != 0u)   << 3)
                 | ((s->rs_fog != 0u)     << 4)
                 | ((s->rs_sen != 0u)     << 5)
                 | ((s->rs_poff_en != 0u) << 6)
                 | ((s->ps_has != 0u)     << 7)
                 | (ff << 8) | (cw << 9) | (zf << 13) | (cu << 16)
                 | ((s->vs_start & 0xFFu) << 18) | (sd << 26);
    dst->ps_texmodes = s->ps_texmodes;
    dst->strm0_off   = s->strm0_off & 0x0FFFFFFFu;
    dst->poff_scale  = s->rs_poff_scale;
    dst->poff_bias   = s->rs_poff_bias;
    dst->meta        = (s->frame16 & 0xFFFFu)
                     | ((s->gen8 & 0xFFu) << 16)
                     | ((s->used != 0u) ? (1u << 24) : 0u)
                     | ((s->fidx & 7u) << 25)
                     | ((s->tag & 0xFu) << 28);
    return 1u;
}

static void gp_unpack_slot(struct gp_raw_slot *d, const struct gp_slot *s)
{
    u32 b = s->rs_bits, m = s->meta, cw = (b >> 9) & 0xFu, cu = (b >> 16) & 3u;
    d->rs_zen        = (b >> 0) & 1u;
    d->rs_zwrite     = (b >> 1) & 1u;
    d->rs_ablend     = (b >> 2) & 1u;
    d->rs_atest      = (b >> 3) & 1u;
    d->rs_fog        = (b >> 4) & 1u;
    d->rs_sen        = (b >> 5) & 1u;
    d->rs_poff_en    = (b >> 6) & 1u;
    d->ps_has        = (b >> 7) & 1u;
    d->rs_ff         = 0x900u + ((b >> 8) & 1u);
    d->rs_cwrite     = ((cw & 1u) ? 0x00000001u : 0u)
                     | ((cw & 2u) ? 0x00000100u : 0u)
                     | ((cw & 4u) ? 0x00010000u : 0u)
                     | ((cw & 8u) ? 0x01000000u : 0u);
    d->rs_zfunc      = 0x200u | ((b >> 13) & 7u);
    d->rs_cull       = (cu == 0u) ? 0u : (0x8FFu + cu);
    d->vs_start      = (b >> 18) & 0xFFu;
    d->strm0_stride  = ((b >> 26) & 0x3Fu) << 2;
    d->strm0_off     = s->strm0_off;
    d->ps_texmodes   = s->ps_texmodes;
    d->rs_poff_scale = s->poff_scale;
    d->rs_poff_bias  = s->poff_bias;
    d->frame16       = m & 0xFFFFu;
    d->gen8          = (m >> 16) & 0xFFu;
    d->used          = (m >> 24) & 1u;
    d->fidx          = (m >> 25) & 7u;
    d->tag           = (m >> 28) & 0xFu;
}
/* GP_PACK_END */

struct gp_slot       *gp_slots;
struct gp_frame_snap *gp_fsnap;
static mem_handle_t  gp_mem_h;
u32                  pbj_rgn[GP_MAX_ACTIVE][3]; /* { phys|0x80000000 start, end, ret_va } */
static u32           gp_rgn_lin[GP_MAX_ACTIVE];
static u32           gp_wr, gp_fsnap_wr, gp_vs_ceil = 136u;
static u32           gp_fsnap_fno[GP_FSNAP_MAX];
u32                  gp_armed = 1u; /* 0 = no consumer needs slots this frame; skip gp_arm() */
static u32           gp_last_va, gp_last_fno, gp_c_fno, gp_c_fidx;
static u32           gp_c_rt, gp_c_z, gp_c_coff, gp_c_zoff;
static u32           gp_c_vx, gp_c_vy, gp_c_vw, gp_c_vh, gp_c_z0, gp_c_z1;

static const mem_contract_t gp_mem_contract = {
    .req = { 0xC110u, 64u, 5120u, 5120u, 5120u, 0u, (u8)MEM_LIFE_PERM, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_REFUSE, 0 },
    .step_bytes = 0u, .profile = (u8)MEM_PROFILE_FIXED, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
};

_Static_assert(sizeof(struct gp_slot) == 32u, "gp_slot must be 32 B");
_Static_assert(sizeof(struct gp_frame_snap) == 128u, "gp_frame_snap must be 128 B");
_Static_assert(GP_MAX_SLOTS * sizeof(struct gp_slot) + GP_FSNAP_MAX * sizeof(struct gp_frame_snap) == 5120u,
               "gpu_preempt pool must match 5120 B mem_contract");
_Static_assert(sizeof(pbj_rgn) + sizeof(gp_rgn_lin) + sizeof(gp_fsnap_fno) <= 256u,
               "gpu_preempt residual BSS must stay <= 256 B");

static void gp_ensure_mem(void)
{
    if (gp_slots) return;
    (void)mem_acquire(&gp_mem_contract, &gp_mem_h);
    if (!gp_mem_h.base_addr) __builtin_trap();
    gp_slots = (struct gp_slot *)(uintptr_t)gp_mem_h.base_addr;
    gp_fsnap = (struct gp_frame_snap *)(gp_slots + GP_MAX_SLOTS);
}

#ifdef TELEM
u32 gp_snap_fail[12];
static u32 gp_head_va, gp_head_fno;
#define GP_SF(k) (gp_snap_fail[(k)]++)
#else
#define GP_SF(k) ((void)0)
#endif

void gp_set_vs_ceil(u32 vs_top_slot) { gp_ensure_mem(); gp_vs_ceil = vs_top_slot; }

/* GP_GLIN_BEGIN (tools/hosttest/pbj_gpos_test.go compiles this block as is) */
u32 gp_glin(void)
{
    (void)pbj_gpos_checked();
    return pbj_plast;
}

/* #1285: branchless fail-closed & 4 GB wrap-safe slot margin check.
 * When pbj_gpos_checked()==0 (gok==0), stale pbj_plast must never authorize patching s->va. */
static inline u32 gp_margin_ok(u32 slin, u32 put_lin, u32 glin, u32 ring, u32 margin, u32 gap, u32 gok)
{
    u32 in_ring = (u32)((s32)(put_lin - slin) + (s32)margin < (s32)ring);
    u32 ahead   = (u32)((s32)(slin - glin) - (s32)gap >= (s32)margin);
    return gok & in_ring & ahead;
}
/* GP_GLIN_END */

static u32 gp_rgn_find_free(u32 glin)
{
    u32 k;
    for (k = 0u; k < GP_MAX_ACTIVE; k++) {
        if (!pbj_rgn[k][2]) return k;
        if ((s32)(glin - gp_rgn_lin[k]) >= 4) { pbj_rgn[k][2] = 0u; return k; }
    }
    return GP_MAX_ACTIVE;
}

void gp_rgn_set_head(u32 bva, u32 bend, u32 ret_va)
{
    const u32 *dev = PBJ_DEV;
    pbj_track(dev);
    pbj_rgn[GP_MAX_ACTIVE - 1u][0] = (bva & 0x0FFFFFFFu) | 0x80000000u;
    pbj_rgn[GP_MAX_ACTIVE - 1u][1] = (bend & 0x0FFFFFFFu) | 0x80000000u;
    pbj_rgn[GP_MAX_ACTIVE - 1u][2] = ret_va;
    gp_rgn_lin[GP_MAX_ACTIVE - 1u] = pbj_lin(dev, ret_va - 4u);
#ifdef TELEM
    gp_head_va = ret_va - 4u;
    gp_head_fno = occ_frame_no;
#endif
}

void gp_rgn_clear_range(u32 lo, u32 hi)
{
    u32 r;
    for (r = 0u; r < GP_MAX_ACTIVE; r++)
        if (pbj_rgn[r][2] && pbj_rgn[r][0] >= lo && pbj_rgn[r][0] < hi)
            pbj_rgn[r][2] = 0u;
}

void gp_rgn_clear_all(void)
{
    u32 r;
    for (r = 0u; r < GP_MAX_ACTIVE; r++) pbj_rgn[r][2] = 0u;
}

u32 gp_plin(void) { const u32 *dev = PBJ_DEV; pbj_track(dev); return pbj_lin(dev, dev[0]); }

void gp_reset_slots(void)
{
    u32 k;
    gp_ensure_mem();
    for (k = 0u; k < GP_MAX_SLOTS; k++) gp_slots[k].va = 0u;
    for (k = 0u; k < GP_FSNAP_MAX; k++) gp_fsnap_fno[k] = 0u;
    gp_fsnap_wr = 0u;
    gp_c_fno = 0u; gp_last_va = 0u; gp_last_fno = 0u;
}

static u32 gp_vsc_eq(const u32 *a, const u32 *b)
{
    u32 i;
    for (i = 0u; i < 16u; i++) if (a[i] != b[i]) return 0u;
    return 1u;
}

static u32 gp_fsnap_dedup(const struct gp_frame_snap *cand, u32 *out_fidx)
{
    u32 i, j;
    for (i = 0u; i < GP_FSNAP_MAX; i++) {
        const u32 *a, *b;
        if (gp_fsnap_fno[i] != occ_frame_no) continue;
        a = (const u32 *)&gp_fsnap[i]; b = (const u32 *)cand;
        for (j = 0u; j < (u32)(sizeof(*cand) / 4u); j++) if (a[j] != b[j]) break;
        if (j == (u32)(sizeof(*cand) / 4u)) { *out_fidx = i; return 1u; }
    }
    i = gp_fsnap_wr++ & (GP_FSNAP_MAX - 1u);
    gp_fsnap[i] = *cand;
    gp_fsnap_fno[i] = occ_frame_no;
    *out_fidx = i;
    return 1u;
}

static u32 gp_can_fill_at(u32 sid, u32 margin, u32 put_lin, u32 glin, u32 ring, u32 gok)
{
    const struct gp_slot *s = &gp_slots[sid];
    u32 gap;
    if (!s->va || (s->meta & GP_META_USED_BIT)) return 0u;
    if (*(volatile const u32 *)s->va != GP_NOP(s->va)) return 0u;
    gap = ((s32)(s->lin - pbj_lap) >= 0 && (s32)(glin - pbj_lap) < 0) ? pbj_wrap_gap : 0u;
    return gp_margin_ok(s->lin, put_lin, glin, ring, margin, gap, gok);
}

/* GP_ARM_GUARD_BEGIN (tools/hosttest/pbj_gpos_test.go compiles this block as is) */
/* #1381/#1382: branchless gp_arm() state & viewport-bounds guards (zero dead cov branches on Xbox). */
static inline u32 gp_arm_state_ok(u32 d8, u32 dc, s32 cur_vs, u32 vs_cached, u32 stride)
{
    return (u32)((d8 & 0x47Fu) == 0u) & (u32)((dc & 0x900u) == 0u)
         & (u32)(cur_vs >= 0) & (u32)(vs_cached != 0u) & (u32)(stride >= 12u);
}

static inline u32 gp_arm_vp_ok(u32 vx, u32 vy, u32 vw, u32 vh, u32 cw, u32 ch, u32 zw, u32 zh)
{
    return (u32)(vx + vw <= cw) & (u32)(vy + vh <= ch)
         & (u32)(vx + vw <= zw) & (u32)(vy + vh <= zh);
}
/* GP_ARM_GUARD_END */

/* GP_ZETA_GUARD_BEGIN (tools/hosttest/limit_zeta_1492_test.go compiles this block as is) */
/* #1492: DMA_ZETA limit is 128 MiB (0x08000000) on 128 MB Xbox (Halo's 720p Z buffer lives at ~0x077EC000);
 * Z surface offset + pitch*height must stay inside 128 MiB, else the restored ZETA binding makes the next
 * 0x1D94 CLEAR_SURFACE raise NV_PGRAPH_NSOURCE_LIMIT_ZETA (0x20). */
static inline u32 gp_zoff_ok(u32 zoff, u32 zpitch, u32 zh)
{
    u32 ext = zpitch * zh;
    return (u32)(zoff < 0x08000000u) & (u32)(zh <= 0xFFFFu) & (u32)(ext <= 0x08000000u - zoff);
}

/* Last-pixel clip coordinate (CLEAR_SURFACE 0x1D98/0x1D9C); vw/vh == 0 yields an empty rect instead of 0xFFFF wrap. */
static inline u32 gp_clip_last(u32 v0, u32 vlen)
{
    return (v0 + vlen - (u32)(vlen != 0u)) & 0xFFFFu;
}
/* GP_ZETA_GUARD_END */

u32 gp_arm(u32 tag)
{
    volatile u32 *dev = (volatile u32 *)PBJ_DEV;
    u32 rt = GC_D(0x40C), z = GC_D(0x410), obj = GC_D(0x470), k;
    u32 strm0_vb, fidx, va, sid;
    s32 cur_vs = GC_HALO_VS;
    struct gp_raw_slot raw;
    struct gp_slot tmp;
    union { float f; u32 u; } z0, z1;

    if (!gp_armed) return GP_SID_NONE;
    va = dev[0];
    if (gp_last_fno == occ_frame_no && va >= gp_last_va && va - gp_last_va < 256u) return GP_SID_NONE;
    if (va < dev[4] || va + 8u > dev[1] || va + 8u > dev[5]) { GP_SF(11); return GP_SID_NONE; }
    if (!rt || !z || !obj) { GP_SF(0); return GP_SID_NONE; }
    if (!(*(volatile const u32 *)(obj + 4u) & 4u)) { GP_SF(2); return GP_SID_NONE; }
    if (*(volatile const u32 *)(obj + 0x10u) > gp_vs_ceil) { GP_SF(3); return GP_SID_NONE; }

    raw.vs_start = 0u;
    {
        u32 found_vs = 0u;
        for (k = 0u; k < 3u; k++) {
            u32 slot = *(volatile const u32 *)(GC_HALO_CACHE + 4u + 8u * k);
            u8  ld   = *(volatile const u8  *)(GC_HALO_CACHE + 2u + 8u * k);
            if (ld && slot >= gp_vs_ceil) { GP_SF(4); return GP_SID_NONE; }
            if (cur_vs >= 0 && *(volatile const s16 *)(GC_HALO_CACHE + 8u * k) == (s16)cur_vs) {
                if (!ld) { GP_SF(5); return GP_SID_NONE; }
                raw.vs_start = slot;
                found_vs = 1u;
            }
        }
        strm0_vb = GC_STRM[2];
        if (!strm0_vb || !gp_arm_state_ok(GC_D(8), GC_D(0xC), cur_vs, found_vs, GC_STRM[0])) {
            GP_SF(5); return GP_SID_NONE;
        }
    }
    {
        u32 vx = GC_D(0xB00), vy = GC_D(0xB04), vw = GC_D(0xB08), vh = GC_D(0xB0C);
        u32 coff = *(volatile const u32 *)(rt + 4u) & 0x0FFFFFFFu;
        u32 zoff = *(volatile const u32 *)(z  + 4u) & 0x0FFFFFFFu;
        z0.u = GC_D(0xB10); z1.u = GC_D(0xB14);
        if (!vw || !vh) { GP_SF(9); return GP_SID_NONE; }
        if (gp_c_fno == occ_frame_no && gp_fsnap_fno[gp_c_fidx] == occ_frame_no &&
            rt == gp_c_rt && z == gp_c_z && coff == gp_c_coff && zoff == gp_c_zoff &&
            vx == gp_c_vx && vy == gp_c_vy && vw == gp_c_vw && vh == gp_c_vh &&
            z0.u == gp_c_z0 && z1.u == gp_c_z1 &&
            gp_vsc_eq(gp_fsnap[gp_c_fidx].vsc, &g_vsm[0][0])) {
            fidx = gp_c_fidx;
        } else {
            struct gp_frame_snap fs;
            union { float f; u32 u; } fu;
            float zscale = 16777215.0f;
            u32 csz = *(volatile const u32 *)(rt + 0x10u);
            u32 zsz = *(volatile const u32 *)(z  + 0x10u);
            u32 cfmt, zfmt, cpitch, zpitch, cw, ch, zw, zh;
            if (!csz || !zsz) { GP_SF(6); return GP_SID_NONE; }
            cw = (csz & 0xFFFu) + 1u; ch = ((csz >> 12) & 0xFFFu) + 1u;
            zw = (zsz & 0xFFFu) + 1u; zh = ((zsz >> 12) & 0xFFFu) + 1u;
            if (!gp_arm_vp_ok(vx, vy, vw, vh, cw, ch, zw, zh)) { GP_SF(9); return GP_SID_NONE; }
            cfmt = gp_nv_col_fmt(*(volatile const u32 *)(rt + 0x0Cu) >> 8);
            zfmt = gp_nv_z_fmt(*(volatile const u32 *)(z + 0x0Cu) >> 8, &zscale);
            if (!cfmt || !zfmt) { GP_SF(7); return GP_SID_NONE; }
            cpitch = ((csz >> 24) + 1u) * 64u;
            zpitch = ((zsz >> 24) + 1u) * 64u;
            if ((u32)(zpitch < 64u) | (u32)!gp_zoff_ok(zoff, zpitch, zh)) { GP_SF(8); return GP_SID_NONE; }
            fs.clip_h     = (vw << 16) | (vx & 0xFFFFu);
            fs.clip_v     = (vh << 16) | (vy & 0xFFFFu);
            fs.surf_fmt   = 0x100u | zfmt | cfmt;
            fs.surf_pitch = (zpitch << 16) | (cpitch & 0xFFFFu);
            fs.col_off    = coff;
            fs.z_off      = zoff;
            fu.f = (float)vx + (float)vw * 0.5f + 0.53125f; fs.vp_off[0] = fu.u;
            fu.f = (float)vy + (float)vh * 0.5f + 0.53125f; fs.vp_off[1] = fu.u;
            fu.f = z0.f * zscale;                           fs.vp_off[2] = fu.u;
            fs.vp_off[3] = 0u;
            fu.f = (float)vw * 0.5f;                        fs.vp_scale[0] = fu.u;
            fu.f = -(float)vh * 0.5f;                       fs.vp_scale[1] = fu.u;
            fu.f = (z1.f - z0.f) * zscale;                  fs.vp_scale[2] = fu.u;
            fs.vp_scale[3] = 0u;
            fu.f = z0.f * zscale; fs.clip_min = fu.u;
            fu.f = z1.f * zscale; fs.clip_max = fu.u;
            memcpy(fs.vsc, g_vsm, 64u);
            if (!gp_fsnap_dedup(&fs, &fidx)) { GP_SF(11); return GP_SID_NONE; }
            gp_c_fno = occ_frame_no; gp_c_fidx = fidx;
            gp_c_rt = rt; gp_c_z = z; gp_c_coff = coff; gp_c_zoff = zoff;
            gp_c_vx = vx; gp_c_vy = vy; gp_c_vw = vw; gp_c_vh = vh;
            gp_c_z0 = z0.u; gp_c_z1 = z1.u;
        }
    }

    raw.rs_zen        = GC_RS[TF_RS_ZEN];
    raw.rs_zwrite     = GC_RS[TF_RS_ZWRITE];
    raw.rs_zfunc      = GC_RS[TF_RS_ZFUNC];
    raw.rs_cwrite     = GC_RS[TF_RS_CWRITE];
    raw.rs_ablend     = GC_RS[TF_RS_ABLEND];
    raw.rs_atest      = GC_RS[TF_RS_ATEST];
    raw.rs_fog        = GC_RS[TF_RS_FOG];
    raw.rs_sen        = GC_RS[TF_RS_SEN];
    raw.rs_ff         = GC_RS[0x7Eu];
    raw.rs_cull       = GC_RS[TF_RS_CULL];
    raw.rs_poff_en    = GC_RS[81u];
    raw.rs_poff_scale = GC_RS[77u];
    raw.rs_poff_bias  = GC_RS[78u];
    raw.ps_has        = GC_D(0x414) != 0u;
    raw.ps_texmodes   = GC_D(0x420);
    raw.strm0_stride  = GC_STRM[0];
    raw.strm0_off     = *(volatile const u32 *)(strm0_vb + 4u) & 0x0FFFFFFFu;
    raw.frame16       = occ_frame_no & 0xFFFFu;
    raw.gen8          = gown_gen_all & 0xFFu;
    raw.used          = 0u;
    raw.tag           = tag & 0xFu;

    raw.fidx = fidx;
    if (!gp_pack_slot(&tmp, &raw)) { GP_SF(11); return GP_SID_NONE; }

    *(volatile u32 *)va = GP_NOP(va);
    dev[0] = va + 4u;
    gp_last_va = va;
    gp_last_fno = occ_frame_no;
    pbj_track((const u32 *)dev);
    tmp.va  = va;
    tmp.lin = pbj_lin((const u32 *)dev, va);

    sid = gp_wr++ & (GP_MAX_SLOTS - 1u);
    gp_slots[sid] = tmp;
    return sid;
}

u32 gp_claim_ps(u32 min_frame, u32 margin, s32 want_ps, u32 *out_sid)
{
    const u32 *dev = PBJ_DEV;
    u32 ring = dev[0x3E8u / 4u];
    u32 gok = pbj_gpos_checked() != 0u, glin = pbj_plast, put_lin = pbj_lin(dev, dev[0]), i;
    u32 best_sid = GP_SID_NONE, best_dist = 0xFFFFFFFFu;

    if (gp_rgn_find_free(glin) >= GP_MAX_ACTIVE) return 0u;
    for (i = 0u; i < GP_MAX_SLOTS; i++) {
        u32 sid = (gp_wr - 1u - i) & (GP_MAX_SLOTS - 1u);
        u32 f16 = gp_slots[sid].meta & 0xFFFFu;
        u32 fidx = (gp_slots[sid].meta >> 25) & 7u;
        u32 fno = gp_fsnap_fno[fidx];
        u32 dist;
        if (!gp_slots[sid].va) break;
        if ((s16)(f16 - (min_frame & 0xFFFFu)) < 0) break;
        if (!fno || (fno & 0xFFFFu) != f16) continue;
        if (want_ps >= 0 && gp_slot_ps_has(sid) != (u32)want_ps) continue;
        if (!gp_can_fill_at(sid, margin, put_lin, glin, ring, gok)) continue;
        dist = gp_slots[sid].lin - glin;
        if (dist < best_dist) { best_dist = dist; best_sid = sid; }
    }
    if (best_sid != GP_SID_NONE) {
        if (out_sid) *out_sid = best_sid;
        return 1u;
    }
    return 0u;
}

u32 gp_claim(u32 min_frame, u32 margin, u32 *out_sid)
{
    return gp_claim_ps(min_frame, margin, -1, out_sid);
}

__attribute__((optimize("O2"))) u32 *gp_emit_epilogue(u32 *p, u32 sid)
{
    const struct gp_slot *s = &gp_slots[sid & (GP_MAX_SLOTS - 1u)];
    const struct gp_frame_snap *fs = &gp_fsnap[(s->meta >> 25) & 7u];
    struct gp_raw_slot r;
    u32 i, vx, vw, vy, vh;

    gp_unpack_slot(&r, s);
    vx = fs->clip_h & 0xFFFFu; vw = fs->clip_h >> 16;
    vy = fs->clip_v & 0xFFFFu; vh = fs->clip_v >> 16;

    *p++ = 0x00040110u; *p++ = 0u; /* WAIT_FOR_IDLE before restoring Halo surface */
    *p++ = 0x00180200u;
    *p++ = fs->clip_h; *p++ = fs->clip_v; *p++ = fs->surf_fmt;
    *p++ = fs->surf_pitch; *p++ = fs->col_off; *p++ = fs->z_off;
    *p++ = 0x00081D98u;
    *p++ = (gp_clip_last(vx, vw) << 16) | vx;
    *p++ = (gp_clip_last(vy, vh) << 16) | vy;
    *p++ = 0x00100A20u; for (i = 0u; i < 4u; i++) *p++ = fs->vp_off[i];
    *p++ = 0x00100AF0u; for (i = 0u; i < 4u; i++) *p++ = fs->vp_scale[i];
    *p++ = 0x00080394u; *p++ = fs->clip_min; *p++ = fs->clip_max;
    *p++ = 0x00040358u; *p++ = r.rs_cwrite;
    *p++ = 0x0004030Cu; *p++ = r.rs_zen;
    *p++ = 0x0004035Cu; *p++ = r.rs_zwrite;
    /* #1484: NV097_SET_DEPTH_FUNC (0x0354) valid range is 0x0200..0x0207; emitting 0 raises PGRAPH ERROR int3 @ 0x0018a760. */
    *p++ = 0x00040354u; *p++ = gpu_zfunc_sanitize(r.rs_zfunc);
    *p++ = 0x00040304u; *p++ = r.rs_ablend;
    *p++ = 0x0004033Cu; *p++ = r.rs_atest;
    *p++ = 0x000402A8u; *p++ = r.rs_fog;
    *p++ = 0x0004032Cu; *p++ = r.rs_sen;
    *p++ = 0x000403A0u; *p++ = r.rs_ff;
    if (r.rs_cull) {
        *p++ = 0x00040308u; *p++ = 1u;
        *p++ = 0x0004039Cu; *p++ = 0x404u + (r.rs_cull != r.rs_ff);
    } else {
        *p++ = 0x00040308u; *p++ = 0u;
    }
    *p++ = 0x00040330u; *p++ = r.rs_poff_en;
    *p++ = 0x00080384u; *p++ = r.rs_poff_scale; *p++ = r.rs_poff_bias;
    if (r.ps_has) { *p++ = 0x00041E70u; *p++ = r.ps_texmodes; } /* NV097_SET_SHADER_STAGE_PROGRAM */
    *p++ = 0x00041E9Cu; *p++ = 0u; /* keep NV097_SET_TRANSFORM_PROGRAM_LOAD off top ceiling */
    *p++ = 0x00041EA0u; *p++ = r.vs_start;
    *p++ = 0x00041EA4u; *p++ = 0u;
    *p++ = 0x00400B80u; for (i = 0u; i < 16u; i++) *p++ = fs->vsc[i];
    *p++ = 0x00041760u; *p++ = (r.strm0_stride << 8) | 0x32u;
    *p++ = 0x00041720u; *p++ = r.strm0_off;
    *p++ = GP_JMP(s->va + 4u);
    return p;
}

u32 gp_commit(u32 sid, u32 bva, u32 bend, u32 confirm_min)
{
    const u32 *dev = PBJ_DEV;
    u32 ring = dev[0x3E8u / 4u];
    u32 gok = pbj_gpos_checked() != 0u, glin = pbj_plast, put_lin = pbj_lin(dev, dev[0]), k;
    struct gp_slot *s;

    if (sid >= GP_MAX_SLOTS) return 0u;
    if (!gp_can_fill_at(sid, confirm_min, put_lin, glin, ring, gok)) return 0u;
    k = gp_rgn_find_free(glin);
    if (k >= GP_MAX_ACTIVE) return 0u;

    s = &gp_slots[sid];
    pbj_rgn[k][0] = (bva  & 0x0FFFFFFFu) | 0x80000000u;
    pbj_rgn[k][1] = (bend & 0x0FFFFFFFu) | 0x80000000u;
    pbj_rgn[k][2] = s->va + 4u;
    gp_rgn_lin[k] = s->lin;
    __asm__ volatile ("sfence" ::: "memory"); /* body visible before ring JUMP word */
    *(volatile u32 *)s->va = GP_JMP(bva);
    __asm__ volatile ("sfence" ::: "memory"); /* flush WC line for patched word */
    s->meta |= GP_META_USED_BIT;
    pf_intra_mark_submit(pf_us[PQ_GPU_BUSY], pf_us[PQ_CULL_GPU]); /* #1390: live GPU busy + cull us */
    {
        u32 g2ok = pbj_gpos_checked() != 0u, g2 = pbj_plast;
        u32 gap = ((s32)(s->lin - pbj_lap) >= 0 && (s32)(g2 - pbj_lap) < 0) ? pbj_wrap_gap : 0u;
        return (g2ok & (u32)((s32)(s->lin - g2) - (s32)gap >= (s32)confirm_min)) ? 1u : 2u;
    }
}

/* GP_GMAP_BEGIN (tools/hosttest/pbj_gpos_test.go compiles this block as is) */
/* occ_pbj.c pbj_gpos_at: GET inside active body maps back to slot ring word (+ exact linear pos) */
PBJ_GR u32 hs_gmap_lin(u32 g, u32 *out_lin)
{
    u32 k;
    for (k = 0u; k < GP_MAX_ACTIVE; k++)
        if (pbj_rgn[k][2] && g >= pbj_rgn[k][0] && g < pbj_rgn[k][1]) {
            if (out_lin) *out_lin = gp_rgn_lin[k];
            return pbj_rgn[k][2] - 4u;
        }
    return 0u;
}

PBJ_GR u32 hs_gmap(u32 g)
{
    return hs_gmap_lin(g, 0);
}
/* GP_GMAP_END */

#ifdef TELEM
/* gpu_own.c CHECK frame scan: skip our reserved slot NOP/JUMP words */
GO_GR u32 hs_slotword(u32 p)
{
    u32 k;
    if (!gp_slots) return 0u;
    for (k = 0u; k < GP_MAX_SLOTS; k++)
        if (gp_slots[k].va == p &&
            (u16)((u16)occ_frame_no - (u16)(gp_slots[k].meta & 0xFFFFu)) <= 2u)
            return 1u;
    if (gp_head_va == p && gp_head_fno + 2u >= occ_frame_no) return 1u;
    return 0u;
}
#endif

