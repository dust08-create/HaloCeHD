/* tick.c - governor TICK WORK ("dynamic tick ... visible and close objects tick higher").
 * Included from occ.c after interp.c (uses ip_tag / ip_nodes).
 *
 * HW (b30 beach, 1.4 GHz): object_update's node-matrix call (0x8DDF0 @0x8FC07: animation + node hierarchy
 * -> world node matrices at object + word[+0x1A2], bounds +0x50 / +0x5C) runs ~340 times a tick = 1.2 ms per tick;
 * 255 of those are SCENERY (7657 calls/s, 11.5 ms/s) recomputing the same matrices every tick.
 *
 * NODE-MATRIX SKIP (exact, nmx_on): 0x8DDF0's inputs for an object WITHOUT an animation graph (object +0x7C == -1)
 * and without overlay functions (object tag +0x44 == -1) are only: flags +4, position +0xC, forward / up +0x24..+0x3B,
 * scale +0x60, the animation / transition words +0x7C..+0x87, parent +0xCC / node byte +0xD0 (+ the parent's node
 * matrix when attached) and constant tag data (model default pose). If those are bit-identical to the last computed
 * tick AND the node matrices + bounds still hold what that computation wrote (checksum: nothing else touched
 * them), the call would write the same bits -> skipped. nmx_on: 0 = stock, 1 = VERIFY (always compute; count
 * would-skips whose fresh result differs from the stored checksum = nmx_bad: must stay 0 on HW), 2 = skip. */
#include "memory.h"
#define NMX_N   2048u
#define NMX_FP  17u
#define TICK_NMX_BYTES   (((NMX_N * (sizeof(struct nmx_e) + 4u + 1u)) + 0xFFFu) & ~0xFFFu) /* 44 KiB (45,056 B) */
#define TICK_TKD_BYTES   (NMX_N * sizeof(struct tkd_s))                                    /* 64 KiB (65,536 B) */
#define TICK_TOTAL_BYTES (TICK_NMX_BYTES + TICK_TKD_BYTES)                                 /* 108 KiB (110,592 B) */
/* 16 B entries (P3 lines are 32 B: 84 B entries + the output-matrix checksum = ~13 cache misses per check,
 * ~1 us - as much as half the computation it saved) */
struct nmx_e { u32 h, f1, f2, ck; };
static struct nmx_e *nmx_t;
static u32 *nmx_fck;                             /* NMX_N: full output checksum (verify mode) */
static u8 *nmx_nn;                               /* NMX_N: node count */
u32 nmx_on = 2u;
u32 nmx_calls, nmx_elig, nmx_skip, nmx_ver, nmx_bad, nmx_pend, nmx_extc, nmx_ext;
static u32 nmx_vf;                               /* this call: a would-skip being verified (mode 1) */
#define NMX_GR  __attribute__((target("general-regs-only")))

NMX_GR static const u8 *nmx_obj(u32 handle, u32 *hdr_out)
{
    u32 arr = *(const u32 *)0x2FC6AC, hdr, max, i;
    const u8 *h;
    if (!arr) return 0;
    hdr = *(const u32 *)(arr + 0x34); max = *(const u16 *)(arr + 0x20); i = handle & 0xFFFF;
    if (!hdr || i >= max || i >= NMX_N) return 0;
    h = (const u8 *)(hdr + i * 12);
    if (*(const u16 *)h != (u16)(handle >> 16)) return 0;
    *hdr_out = hdr;
    return *(const u8 * const *)(h + 8);
}
NMX_GR static u32 nmx_sum(const u32 *p, u32 n, u32 s)
{
    u32 i;
    for (i = 0; i < n; i++) s = ((s << 5) | (s >> 27)) ^ p[i];
    return s;
}
/* node count (model tag) - 0 = not usable */
NMX_GR static u32 nmx_nodes(const u8 *o)
{
    s32 off = *(const s16 *)(o + 0x1A2);
    u32 def, mdl, n = 1;
    if (off < 0x1A4 || off > 0x4000) return 0;
    def = ip_tag(*(const u32 *)o);
    if (!def) return 0;
    if (*(const u32 *)(def + 0x34) != 0xFFFFFFFFu && (mdl = ip_tag(*(const u32 *)(def + 0x34)))) {
        n = *(const u32 *)(mdl + 0xB8);
        if (n == 0 || n > IP_MAXNODES) return 0;
    }
    return n;
}
/* full output checksum: bounds + every node matrix */
NMX_GR static u32 nmx_full(const u8 *o, u32 n)
{
    return nmx_sum((const u32 *)(o + *(const s16 *)(o + 0x1A2)), n * 13u, nmx_sum((const u32 *)(o + 0x50), 4, 0x9E3779B9u));
}
/* cheap output tripwire: the bounds 0x8DDF0 writes (+0x50..+0x5F, one line) */
NMX_GR static inline u32 nmx_cheap(const u8 *o) { return nmx_sum((const u32 *)(o + 0x50), 4, 0x85EBCA6Bu) | 1u; }
/* the inputs (object words + the parent's node matrix) -> two 32-bit hashes; 0 = parent not resolvable */
NMX_GR static int nmx_fp(const u8 *o, u32 hdr, u32 *f1, u32 *f2)
{
    static const u8 offs[14] = {
        1, 3, 4, 5, 9, 10, 11, 12, 13, 14,
        0x60 / 4, 0x7C / 4, 0x80 / 4, 0x84 / 4
    };
    const u32 *w = (const u32 *)o;
    u32 ph, pck = 0, i, a = 0x811C9DC5u, b = 0x9E3779B9u;
    if (w[0x7C / 4] != 0xFFFFFFFFu) return 0;        /* animated: never skipped */
    ph = w[0xCC / 4];
    if (ph != 0xFFFFFFFFu) {                         /* attached: the parent's node matrix is an input too */
        const u8 *hh = (const u8 *)(hdr + (ph & 0xFFFF) * 12), *p;
        s32 off;
        if ((ph & 0xFFFF) >= NMX_N || *(const u16 *)hh != (u16)(ph >> 16)) return 0;
        p = *(const u8 * const *)(hh + 8);
        if (!p) return 0;
        off = *(const s16 *)(p + 0x1A2);
        if (off < 0x1A4 || off > 0x4000) return 0;
        pck = nmx_sum((const u32 *)(p + off + (s32)(signed char)o[0xD0] * 0x34), 13, 7u);
    }
#define NMX_MX(v) do { u32 _x = (v); a = ((a << 5) | (a >> 27)) ^ _x; b = ((b << 11) | (b >> 21)) ^ _x; } while (0)
    for (i = 0; i < 14u; i++) NMX_MX(w[offs[i]]);
    NMX_MX(ph); NMX_MX(o[0xD0]); NMX_MX(pck);
#undef NMX_MX
    *f1 = a * 0x01000193u;
    *f2 = (b * 0x85EBCA6Bu) | 1u;
    return 1;
}
/* ---- TICK DETAIL (lossy, governor lever, gov_tl_lv 0-4; gov.c decides) ----
 * Animated bipeds / vehicles that are out of view or far from the camera get their node matrices (animation pose)
 * every 2nd..4th tick instead of every tick, staggered so each tick carries the same load. Between, the stored pose
 * follows the movement: the group root's position change since the last update is added to every node position and
 * the bounds centre (rotation ignored; unseen / far only). Movement, physics, AI and the tick itself stay at 30 Hz -
 * only the pose is coarser. Classes: 0 unseen >= 40 units, 1 unseen 15-40, 2 unseen 5-15, 3 visible >= 40,
 * 4 visible 25-40, 5 full rate (within 5 units of the camera + the bounding radius: the player's own unit / vehicle).
 * tkd_full[c] = full-rate CPU cycles of the class (measured cycles x the divisor in force) -> the governor's estimate.
 *
 * (owner, stock box, b30 Pelican intro: seated marines lagged ~2 ft behind the Pelican and snapped back):
 * an attached object's +0xC is PARENT-RELATIVE (seat / carried vehicle), so the old per-object class measured a local
 * vector against the world camera (a seated marine counted as ~70 units away), its skipped ticks moved the pose by
 * its own +0xC change (0) while the vehicle moved, and the stagger (tick + own index) put parent and child on
 * different ticks. And "seen" = drawn in the last 2 frames: an object coming into view stayed reduced 1-3 ticks.
 * Now:
 *  - ATTACHMENT GROUPS: the root of the parent chain (+0xCC) and every descendant (+0xC8 child, +0xC4 sibling: a
 *    vehicle, its seated bipeds, a carried vehicle, held weapons) share ONE class = the highest member class (any
 *    member at full rate -> all at full rate), one phase (tick + root index) and one movement delta (the root's
 *    world +0xC). A member under a non-animated / non-biped-vehicle ancestor is never reduced (that ancestor's pose
 *    is fresh every tick). Members are measured at their world bounds centre +0x50 / radius +0x5C (the root at +0xC).
 *  - CAMERA-FOLLOWING VISIBILITY: "visible" = inside a cone around each local observer camera's forward (0x271550 +
 *    i * 0x29C) of the drawn view's diagonal half-angle (vfov = 2 atan(0.6375 tan(fov/2)) at 16:9: 1.30 tan(fov/2))
 *    + 15 deg + twice the camera's recent per-tick turn (held, halving per tick), apex moved back by the bounding
 *    radius and twice the camera's recent per-tick travel; or drawn in the last 2 frames (as before). Evaluated at the
 *    tick itself, so a group entering the view (or its margin) is full rate on that same tick.
 * The class of a group is computed once per tick (cached at the root's tkd_st entry). */
u32 gov_tl_lv;
const u8 tkd_div[5][5] = { {1,1,1,1,1}, {2,1,1,1,1}, {3,2,1,1,1}, {4,3,2,2,1}, {4,4,3,2,2} };
u32 tkd_full[6], tkd_skips, tkd_moves;
struct tkd_s { u32 h, rh; float p[3]; u32 gt, gh; u8 n, gc, pad[2]; };   /* rh/p: group root + its position at the last
                                                                           * update; gt/gh/gc: group class cache (root) */
static struct tkd_s *tkd_st;
static u32 tkd_cur = 5u;                          /* this call's class (post) */
static const u8 *tkd_rt;                          /* this call's group root (post) */
static u32 tkd_rth;
static mem_handle_t tick_h_tbl;                   /* #1380 Wave B1: unified MEM_LIFE_MAP STEPPED tick_tables (0 -> 44 -> 108 KiB) */
static void *tick_tbl_base;

MEM_CLIENT_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_MAP, 0u, TICK_TOTAL_BYTES, TICK_TOTAL_BYTES,
                 4096u, MEM_PRIO_DEFAULT, 0u, PQ_TICK);

static void tick_tables_rebind(void *base, uint32_t granted, void *ctx)
{
    u32 k;
    (void)ctx;
    if (!base || granted < TICK_NMX_BYTES) {
        tick_tbl_base = 0;
        nmx_t = 0; nmx_fck = 0; nmx_nn = 0; tkd_st = 0;
        return;
    }
    if (base != tick_tbl_base) {
        nmx_t = (struct nmx_e *)base;
        nmx_fck = (u32 *)(nmx_t + NMX_N);
        nmx_nn = (u8 *)(nmx_fck + NMX_N);
        for (k = 0; k < NMX_N; k++) nmx_t[k].h = 0u;
    }
    if (granted >= TICK_TOTAL_BYTES) {
        struct tkd_s *nt = (struct tkd_s *)((u8 *)base + TICK_NMX_BYTES);
        if (nt != tkd_st) {
            tkd_st = nt;
            for (k = 0; k < NMX_N; k++) { tkd_st[k].h = 0u; tkd_st[k].gh = 0u; }
        }
    } else {
        tkd_st = 0;
    }
    tick_tbl_base = base;
}

static void tick_tables_release(void)
{
    if (tick_h_tbl.id) mem_release(&tick_h_tbl);
    tick_tbl_base = 0;
    nmx_t = 0; nmx_fck = 0; nmx_nn = 0; tkd_st = 0;
}

static int tick_tables_ensure(u32 want_tkd)
{
    u32 want_b = want_tkd ? TICK_TOTAL_BYTES : TICK_NMX_BYTES;
    if (*(volatile const u16 *)STK_MAP_TYPE == 2u) {
        if (tick_h_tbl.id) tick_tables_release();
        return 0;
    }
    if (!tick_h_tbl.id) {
        static const mem_client_desc_t d = {
            .contract = { .req = { 0xC119u, 64u, 0u, TICK_TOTAL_BYTES, TICK_TOTAL_BYTES,
                (u16)MEM_PRIO_DEFAULT, (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU,
                (u8)MEM_OOM_DEGRADE, 0u }, .step_bytes = 4096u,
                .profile = (u8)MEM_PROFILE_STEPPED, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0u },
            .fixed_hdr_bytes = 0u, .elem_bytes = 4096u, .grow_quantum = 4096u,
            .disk_max_bytes = 0u, .on_rebind = tick_tables_rebind, .ctx = 0,
            .client_id = 0xC119u, .pf_stage = PQ_TICK, .domain = GOV_DOM_CPU_CACHE, .base_prio = MEM_PRIO_DEFAULT
        };
        if (mem_bind_client(&tick_h_tbl, &d) > (u32)MEM_ST_DEGRADED) return 0;
    } else if (mem_pending_shrink(&tick_h_tbl)) {
        (void)mem_ack_shrink(&tick_h_tbl, MEM_REPORT_NONE);
        tick_tables_rebind((void *)(uintptr_t)tick_h_tbl.base_addr, tick_h_tbl.granted_bytes, 0);
    } else if ((want_tkd && !tkd_st) || (!want_tkd && !nmx_t)) {
        (void)mem_need(&tick_h_tbl, want_b >> 12);
    }
    return want_tkd ? (tkd_st != 0) : (nmx_t != 0);
}

static int tkd_alloc(void)
{
    return tkd_st ? 1 : tick_tables_ensure(1u);
}
static inline u32 tkd_tick(void) { u32 g = *(const u32 *)0x2F8CA0; return g ? *(const u32 *)(g + 0xC) : 0u; }
static const u8 *tkg_obj(u32 h, u32 hdr, u32 max)
{
    const u8 *hh;
    if (h == 0xFFFFFFFFu || (h & 0xFFFF) >= max || (h & 0xFFFF) >= NMX_N) return 0;
    hh = (const u8 *)(hdr + (h & 0xFFFF) * 12);
    if (*(const u16 *)hh != (u16)(h >> 16)) return 0;
    return *(const u8 * const *)(hh + 8);
}
static inline int tkd_anim(const u8 *o) { return o[0x64] <= 1u && *(const u32 *)(o + 0x7C) != 0xFFFFFFFFu; }
/* group root of object handle h (o): *rh = root handle; *ok = 0 if an ancestor is not an animated biped / vehicle */
static const u8 *tkg_root(u32 h, const u8 *o, u32 hdr, u32 max, u32 *rh, u32 *ok)
{
    u32 lvl, ph;
    const u8 *p;
    *ok = 1;
    for (lvl = 0; lvl < 8u; lvl++) {
        ph = *(const u32 *)(o + 0xCC);
        if (ph == 0xFFFFFFFFu || !(p = tkg_obj(ph, hdr, max))) break;
        h = ph; o = p;
        if (!tkd_anim(o)) *ok = 0;
    }
    *rh = h;
    return o;
}
/* per-tick camera cones (observers 0..n-1, n = local players) */
#define TKG_TMAX 11.43f                            /* tan 85 deg: widest cone */
struct tkg_cam { float p[3], f[3], t2, rs, sh; u32 cone; };
static struct tkg_cam tkg_c[IP_NOBS];
static float tkg_lf[IP_NOBS][3], tkg_lp[IP_NOBS][3], tkg_th[IP_NOBS], tkg_mv[IP_NOBS];
static u32 tkg_have, tkg_ctick = 0xFFFFFFFFu, tkg_ncam;
static float tkg_tan(float x)                     /* x in [0, 1.5] */
{
    float x2 = x * x;
    float sn = x * (1.0f - x2 / 6.0f * (1.0f - x2 / 20.0f * (1.0f - x2 / 42.0f * (1.0f - x2 / 72.0f))));
    float cs = 1.0f - x2 / 2.0f * (1.0f - x2 / 12.0f * (1.0f - x2 / 30.0f * (1.0f - x2 / 56.0f * (1.0f - x2 / 90.0f))));
    return cs > 0.0001f ? sn / cs : 10000.0f;
}
static float tkg_tadd(float a, float b)           /* tan(A + B), capped at 85 deg */
{
    float d = 1.0f - a * b;
    if (!(d > 0.0875f)) return TKG_TMAX;
    a = (a + b) / d;
    return a < TKG_TMAX ? a : TKG_TMAX;
}
static void tkg_cams(u32 tick)
{
    u32 i, n = 1;
    if (tick == tkg_ctick) return;
    tkg_ctick = tick;
    { u32 pg = *(const u32 *)0x2FAD20; if (pg) { n = *(const u16 *)(pg + 0x24); if (n < 1u) n = 1; if (n > IP_NOBS) n = IP_NOBS; } }
    tkg_ncam = n;
    for (i = 0; i < n; i++) {
        const float *ob = IP_OBS + i * IP_OBS_SZ;
        struct tkg_cam *c = &tkg_c[i];
        float f0 = ob[8], f1 = ob[9], f2 = ob[10], ff = f0 * f0 + f1 * f1 + f2 * f2, fov = ob[14], t, th, mv;
        c->p[0] = ob[0]; c->p[1] = ob[1]; c->p[2] = ob[2];
        c->cone = ff > 0.5f && ff < 2.0f;          /* (NaN / unset: no cone, drawn-only as before) */
        if (!c->cone) { tkg_have &= ~(1u << i); continue; }
        { float r = ip_rsq(ff); f0 *= r; f1 *= r; f2 *= r; }
        c->f[0] = f0; c->f[1] = f1; c->f[2] = f2;
        th = 0.0f; mv = 0.0f;
        if (tkg_have & (1u << i)) {               /* turn / travel since the last tick */
            float d = f0 * tkg_lf[i][0] + f1 * tkg_lf[i][1] + f2 * tkg_lf[i][2];
            float x = f1 * tkg_lf[i][2] - f2 * tkg_lf[i][1], y = f2 * tkg_lf[i][0] - f0 * tkg_lf[i][2], z = f0 * tkg_lf[i][1] - f1 * tkg_lf[i][0];
            float cr = x * x + y * y + z * z, dx = c->p[0] - tkg_lp[i][0], dy = c->p[1] - tkg_lp[i][1], dz = c->p[2] - tkg_lp[i][2];
            float dd = dx * dx + dy * dy + dz * dz;
            th = d > 0.7f ? (cr > 1e-12f ? cr * ip_rsq(cr) : 0.0f) / d : 1.0f;   /* tan of the turn, >= 45 deg -> 1 */
            if (th > 1.0f) th = 1.0f;
            mv = dd > 1e-12f ? dd * ip_rsq(dd) : 0.0f;
            if (!(mv < 4.0f)) mv = 4.0f;           /* (a cut: > 4 units: the cone is at its widest anyway) */
        }
        tkg_th[i] = th > tkg_th[i] * 0.5f ? th : tkg_th[i] * 0.5f;
        tkg_mv[i] = mv > tkg_mv[i] * 0.5f ? mv : tkg_mv[i] * 0.5f;
        tkg_lf[i][0] = f0; tkg_lf[i][1] = f1; tkg_lf[i][2] = f2;
        tkg_lp[i][0] = c->p[0]; tkg_lp[i][1] = c->p[1]; tkg_lp[i][2] = c->p[2];
        tkg_have |= 1u << i;
        if (!(fov > 0.01f && fov < 3.2f)) fov = 1.2217f;
        fov *= 0.5f; if (fov > 1.5f) fov = 1.5f;
        t = 1.30f * tkg_tan(fov);                  /* drawn diagonal half-angle (16:9) */
        t = tkg_tadd(t, 0.2679f);                  /* + 15 deg */
        th = tkg_th[i];
        t = tkg_tadd(t, th < 0.9f ? 2.0f * th / (1.0f - th * th) : TKG_TMAX);   /* + 2 x the recent turn */
        c->t2 = t * t;
        c->rs = 1.0f / t; c->rs = (1.0f + c->t2) > 0.0f ? (1.0f + c->t2) * ip_rsq(1.0f + c->t2) * c->rs : 1.0f;  /* 1 / sin */
        c->sh = 2.0f * tkg_mv[i];
    }
}
static inline int tkg_drawn(const u8 *o)
{
    u32 h = ((u32)o * 0x9E3779B1u) >> (32 - IP_SEEN_BITS);
    return ip_seen[2 * h] == (u32)o && ip_frame - ip_seen[2 * h + 1] <= 2u;
}
/* class of one member at world position q, bounding radius r */
static u32 tkg_mclass(const u8 *o, const float *q, float r)
{
    u32 i, best = 0, drawn = (u32)tkg_drawn(o), c;
    if (!(r >= 0.0f)) r = 0.0f;                    /* (NaN) */
    if (r > 64.0f) r = 64.0f;
    for (i = 0; i < tkg_ncam; i++) {
        const struct tkg_cam *k = &tkg_c[i];
        float d0 = q[0] - k->p[0], d1 = q[1] - k->p[1], d2 = q[2] - k->p[2], dd = d0 * d0 + d1 * d1 + d2 * d2, r5 = r + 5.0f;
        u32 vis = drawn;
        if (!(dd >= r5 * r5)) return 5u;           /* (NaN too) */
        if (!vis && k->cone) {                     /* sphere vs cone: the centre in the cone with its apex moved back */
            float s = r * k->rs + k->sh, z, pp;
            d0 += k->f[0] * s; d1 += k->f[1] * s; d2 += k->f[2] * s;
            z = d0 * k->f[0] + d1 * k->f[1] + d2 * k->f[2];
            pp = d0 * d0 + d1 * d1 + d2 * d2 - z * z;
            vis = z > 0.0f && pp <= k->t2 * z * z;
        }
        { float a = r + 40.0f, b = r + (vis ? 25.0f : 15.0f);
          c = vis ? (dd >= a * a ? 3u : dd >= b * b ? 4u : 5u) : (dd >= a * a ? 0u : dd >= b * b ? 1u : 2u); }
        if (c > best) { best = c; if (best >= 5u) return 5u; }
    }
    return best;
}
/* class of the attachment group of root rt (handle rh): highest member class, once per tick */
static u32 tkg_gclass(const u8 *rt, u32 rh, u32 hdr, u32 max)
{
    u32 tick = tkd_tick(), c, h, st[8], dep = 0, n = 0;
    struct tkd_s *e = &tkd_st[rh & (NMX_N - 1u)];
    const u8 *o;
    if (e->gh == rh && e->gt == tick) return e->gc;
    tkg_cams(tick);
    c = tkg_mclass(rt, (const float *)(rt + 0xC), ((const float *)rt)[0x5C / 4]);
    h = *(const u32 *)(rt + 0xC8);
    while (c < 5u) {
        if (h == 0xFFFFFFFFu) { if (!dep) break; h = st[--dep]; continue; }
        if (++n > 64u) break;
        if (!(o = tkg_obj(h, hdr, max))) { h = 0xFFFFFFFFu; continue; }   /* (stale link: end of this list) */
        { u32 m = tkg_mclass(o, (const float *)(o + 0x50), ((const float *)o)[0x5C / 4]); if (m > c) c = m; }
        h = *(const u32 *)(o + 0xC4);
        if (*(const u32 *)(o + 0xC8) != 0xFFFFFFFFu && dep < 8u) { st[dep++] = h; h = *(const u32 *)(o + 0xC8); }
    }
    e->gh = rh; e->gt = tick; e->gc = (u8)c;
    return c;
}
/* visibility / distance class of handle h's group; *rh / *rt = group root (no visibility data yet -> 5) */
static u32 tkd_vclass(u32 h, const u8 *o, u32 hdr, u32 max, u32 *rh, const u8 **rt, u32 *ok)
{
    *rt = tkg_root(h, o, hdr, max, rh, ok);
    if (!ip_seen || !tkd_alloc()) return 5u;
    return tkg_gclass(*rt, *rh, hdr, max);
}
/* 1 = this tick's pose update skipped (the stored pose was moved along with the group root) */
static u32 tkd_pre(u32 handle, const u8 *o, u32 hdr)
{
    u32 i = handle & (NMX_N - 1u), c, dv, k, tick, rh, ok;
    struct tkd_s *t;
    const u8 *rt;
    float *m, d[3];
    tkd_cur = 5u; tkd_rt = 0;
    if (!tkd_anim(o) || !tkd_alloc()) return 0;    /* bipeds / vehicles with animation */
    c = tkd_vclass(handle, o, hdr, *(const u16 *)(*(const u32 *)0x2FC6AC + 0x20), &rh, &rt, &ok);
    if (!ok) c = 5u;
    tkd_cur = c; tkd_rt = rt; tkd_rth = rh;
    if (c >= 5u || !gov_tl_lv) { tkd_st[i].rh = 0xFFFFFFFFu; return 0; }   /* (full rate: the stored reference goes stale -> recompute on re-entry) */
    dv = tkd_div[gov_tl_lv > 4u ? 4u : gov_tl_lv][c];
    t = &tkd_st[i];
    if (dv <= 1u || t->h != handle || !t->n || t->rh != rh) return 0;   /* (re-attached: new reference -> compute) */
    tick = tkd_tick();
    if ((tick + (rh & (NMX_N - 1u))) % dv == 0u) return 0;   /* the group's update tick */
    d[0] = ((const float *)rt)[3] - t->p[0]; d[1] = ((const float *)rt)[4] - t->p[1]; d[2] = ((const float *)rt)[5] - t->p[2];
    if (d[0] != 0.0f || d[1] != 0.0f || d[2] != 0.0f) {
        m = (float *)(o + *(const s16 *)(o + 0x1A2));
        for (k = 0; k < t->n; k++, m += 13) { m[10] += d[0]; m[11] += d[1]; m[12] += d[2]; }
        m = (float *)(o + 0x50); m[0] += d[0]; m[1] += d[1]; m[2] += d[2];
        t->p[0] = ((const float *)rt)[3]; t->p[1] = ((const float *)rt)[4]; t->p[2] = ((const float *)rt)[5];
        tkd_moves++;
    }
    tkd_skips++;
    return 1;
}
static void tkd_post(u32 handle, const u8 *o, u32 cyc)
{
    u32 i = handle & (NMX_N - 1u), c = tkd_cur, n;
    struct tkd_s *t;
    const u8 *rt = tkd_rt;
    tkd_cur = 5u; tkd_rt = 0;
    if (!tkd_st || c >= 5u || !rt) return;
    tkd_full[c] += cyc * tkd_div[gov_tl_lv > 4u ? 4u : gov_tl_lv][c];
    t = &tkd_st[i];
    if (t->h != handle) { n = nmx_nodes(o); t->n = (u8)(n > 255u ? 0u : n); t->h = handle; }
    t->rh = tkd_rth;
    t->p[0] = ((const float *)rt)[3]; t->p[1] = ((const float *)rt)[4]; t->p[2] = ((const float *)rt)[5];
}

/* (nmx_pre / nmx_post use SSE floats for the tick-detail distance: fine at object_update's CALL 0x8DDF0 - x87 empty,
 * xmm0-7 caller-saved (0x8DDF0 itself clobbers them via the SSE matrix multiply 0xB5B40)) */
/* before 0x8DDF0(handle): 1 = skip the call. Fast path (entry valid for this handle): the input hash + the bounds
 * tripwire, every line prefetched up front; the tag lookups only when an object (re)registers. */
static u32 nmx_sk_h;                 /* the handle whose node matrices were just exact-skipped (attachments study) */
u32 nmx_pre(u32 handle)
{
    S291_SCOPE(S9_NMPRE);                           /* #291 S0 */
    u32 hdr, def, f1, f2, n;
    const u8 *o;
    struct nmx_e *e;
#ifdef DETCTR
    u32 s291_mod_was = 0;
#endif
    nmx_vf = 0; nmx_pend = 0; tkd_cur = 5u; nmx_sk_h = 0;
    o = nmx_obj(handle, &hdr);
    if (!o) return 0;
#ifdef DETCTR
    if (s291_on) {
        if (*(const u32 *)(o + 0x7C) == 0xFFFFFFFFu) s291_x[S9X_NOGRAPH]++;
        s291_mod_was = s291_mod[handle & 2047u]; s291_mod[handle & 2047u] = 1;
    }   /* #291 S0: assume it runs; the skip below clears it */
#endif
    if (o[0x64] <= 1u && tkd_pre(handle, o, hdr)) return 1;   /* tick detail (animated bipeds / vehicles) */
    if (!nmx_on || tkd_cur < 5u || *(const u32 *)(o + 0x7C) != 0xFFFFFFFFu) return 0;   /* (animated: never exact-skipped) */
    nmx_calls++;
    if (!nmx_t && !tick_tables_ensure(0u)) { return 0; }
    e = &nmx_t[handle & (NMX_N - 1u)];
    __builtin_prefetch(e);
    __builtin_prefetch(o); __builtin_prefetch(o + 0x20); __builtin_prefetch(o + 0x40);
    __builtin_prefetch(o + 0x60); __builtin_prefetch(o + 0x80); __builtin_prefetch(o + 0xC0);
    if (!nmx_fp(o, hdr, &f1, &f2)) { e->h = 0; return 0; }
    if (e->h == handle && e->f1 == f1 && e->f2 == f2) {
        nmx_elig++;
        if (nmx_cheap(o) != e->ck) nmx_extc++;      /* someone else wrote the outputs: recompute */
        else if (nmx_on >= 2u) {
            nmx_skip++; nmx_sk_h = handle;
#ifdef DETCTR
            if (s291_on) { s291_x[S9X_NMSKIP]++; s291_mod[handle & 2047u] = s291_mod_was; }
#endif
            return 1;
        }
        else {
            nmx_vf = 1; nmx_ver++;
            if (nmx_full(o, nmx_nn[handle & (NMX_N - 1u)]) != nmx_fck[handle & (NMX_N - 1u)]) nmx_ext++;   /* (a write the tripwire missed) */
        }
        nmx_pend = 1;
        return 0;
    }
    e->h = 0;                                       /* (re)register: valid again after post */
    def = ip_tag(*(const u32 *)o);
    if (!def || *(const u32 *)(def + 0x44) != 0xFFFFFFFFu) return 0;   /* overlay functions: never skipped */
    if (!(n = nmx_nodes(o))) return 0;
    nmx_nn[handle & (NMX_N - 1u)] = (u8)n;
    nmx_elig++;
    e->f1 = f1; e->f2 = f2;
    nmx_pend = 1;
    return 0;
}
/* after 0x8DDF0(handle) ran */
void nmx_post(u32 handle, u32 cyc)
{
    S291_SCOPE(S9_NMPOST);                          /* #291 S0 */
    u32 hdr, ck, k = handle & (NMX_N - 1u);
    const u8 *o;
#ifdef DETCTR
    if (s291_on) { s291_n[S9_NMC]++; s291_c[S9_NMC] += cyc; }   /* the real computation of 0x8DDF0 (nmx_wrap's own region clock) */
#endif
    if (tkd_cur < 5u) { o = nmx_obj(handle, &hdr); if (o) tkd_post(handle, o, cyc); else tkd_cur = 5u; return; }
    if (!nmx_pend || !nmx_t) return;
    nmx_pend = 0;
    o = nmx_obj(handle, &hdr);
    if (!o) return;
    ck = nmx_full(o, nmx_nn[k]);                    /* (only after real computations: not on the skip path) */
    if (nmx_vf && ck != nmx_fck[k]) nmx_bad++;
    nmx_fck[k] = ck;
    nmx_t[k].ck = nmx_cheap(o); nmx_t[k].h = handle;
    nmx_vf = 0;
}

/* ---- AI PERCEPTION DETAIL (lossy, governor lever gov_ai_lv 0-4; HW b30 beach: AI 1.97 ms per tick, 28 actors x
 * 70 us, HALF of it the per-actor perception 0x156770 (35 us: line-of-sight rays through the collision BSP)) ----
 * The actor update 0x14E1A0 calls perception (stdcall actor handle) @0x14E1D7 -> aip_wrap. An actor whose unit (actor
 * +0x18) is in a tick-detail class runs it every 2nd..4th tick (same classes / divisors as TICK DETAIL, staggered by
 * actor index); in between it decides on what it perceived on its last perception tick - unseen / far actors react up to
 * 1-3 ticks (33-100 ms) later. Never for actors within 5 units of the camera or drawn closer than 25. Everything else
 * of the actor (decisions, movement, firing) and the units stay at 30 Hz. aip_full[c]: full-rate perception cycles. */
u32 gov_ai_lv, aip_full[6], aip_skips;
static u32 aip_cur = 5u;
u32 aip_pre(u32 actor)
{
    u32 arr = *(const u32 *)0x2FA244, unit, hdr, i = actor & 0xFFFF, dv, tick, c, rh, ok;
    const u8 *a, *o, *rt;
    aip_cur = 5u;
    if (!arr || !ip_seen) return 0;
    a = (const u8 *)(*(const u32 *)(arr + 0x34) + i * 0x724u);
    unit = *(const u32 *)(a + 0x18);
    if (unit == 0xFFFFFFFFu || !(o = nmx_obj(unit, &hdr))) return 0;
    c = tkd_vclass(unit, o, hdr, *(const u16 *)(*(const u32 *)0x2FC6AC + 0x20), &rh, &rt, &ok);   /* (its group) */
    aip_cur = c;
    if (c >= 5u || !gov_ai_lv) return 0;
    dv = tkd_div[gov_ai_lv > 4u ? 4u : gov_ai_lv][c];
    if (dv <= 1u) return 0;
    tick = *(const u32 *)(*(const u32 *)0x2F8CA0 + 0xC);
    if ((tick + i) % dv == 0u) return 0;
    aip_skips++; aip_cur = 5u;
    return 1;
}
void aip_post(u32 cyc)
{
    u32 c = aip_cur;
    aip_cur = 5u;
    if (c < 5u) aip_full[c] += cyc * tkd_div[gov_ai_lv > 4u ? 4u : gov_ai_lv][c];
}

/* ---- TICK DETAIL, part 2: OBJECT ATTACHMENTS (governor ; HW b30: 2.2% of the CPU work at 1.4 GHz) ----
 * object_update calls 0x8D760 (EAX object, stdcall 2 flags) @0x8FC46 for objects with attachments: every attached light
 * / effect is moved to its marker (0x565E0) and reconnected to the BSP clusters (0x92330: leaf descent). Under TICK
 * DETAIL an object in a reduced class (unseen / far, same classes and divisors; any type with attachments: held plasma
 * weapons, vehicles, projectiles) updates them on the same ticks as its pose - in between its lights stay where the last
 * update put them. att_full[c]: full-rate cycles per class (added to the tick-detail estimate). */
u32 att_full[6], att_skips, att_mov, att_static, att_ty[8];   /* att_mov: calls on moving objects (HW check of the +0x18 velocity) */
static u32 att_cur = 5u;
u32 att_pre(u32 handle)
{
    u32 hdr, c, dv, tick, rh = handle, ok;
    const u8 *o = nmx_obj(handle, &hdr), *rt;
    att_cur = 5u;
    if (handle == nmx_sk_h) att_static++;
    if (!o) return 0;
    att_ty[o[0x64] & 7u]++;
    if (!ip_seen) return 0;
    rt = o;
    c = (o[0x64] <= 6u) ? tkd_vclass(handle, o, hdr, *(const u16 *)(*(const u32 *)0x2FC6AC + 0x20), &rh, &rt, &ok) : 5u;   /* (not devices / sound; its group) */
    att_cur = c;
    if (c >= 5u || !gov_tl_lv) return 0;
    {   /* drawn objects and projectiles: only when at rest (translational velocity +0x18 / angular +0x3C, units per
         * tick, of the object or its group root): a moving drawn vehicle's lights / a projectile's contrail and light
         * would trail behind it */
        const float *v = (const float *)(o + 0x18), *w = (const float *)(o + 0x3C);
        const float *vr = (const float *)(rt + 0x18), *wr = (const float *)(rt + 0x3C);
        u32 mv = v[0] * v[0] + v[1] * v[1] + v[2] * v[2] > 0.0025f || w[0] * w[0] + w[1] * w[1] + w[2] * w[2] > 0.0004f ||
                 vr[0] * vr[0] + vr[1] * vr[1] + vr[2] * vr[2] > 0.0025f || wr[0] * wr[0] + wr[1] * wr[1] + wr[2] * wr[2] > 0.0004f;
        att_mov += mv;
        if (mv && (c >= 3u || o[0x64] == 5u)) return 0;
    }
    dv = tkd_div[gov_tl_lv > 4u ? 4u : gov_tl_lv][c];
    if (dv <= 1u) return 0;
    tick = tkd_tick();
    if ((tick + (rh & (NMX_N - 1u))) % dv == 0u) return 0;   /* the group's pose ticks */
    att_skips++; att_cur = 5u;
    return 1;
}
void att_post(u32 cyc)
{
    u32 c = att_cur;
    att_cur = 5u;
    if (c < 5u) att_full[c] += cyc * tkd_div[gov_tl_lv > 4u ? 4u : gov_tl_lv][c];
}

/* ---- governor INERT OBJECTS (exact): the objects loop's CALL object_update 0x8FB70 (ECX handle) @0x90294 -> obi_wrap.
 * Scenery / placeholders / sound scenery whose update does nothing this tick are skipped WHOLE (HW b30: ~290
 * scenery a tick, ~2 us each of type update / functions / color / overlay steps around the already-skipped node
 * matrices). Inert = every step of 0x8FB70 provably writes nothing:
 *   type chain (object +0x30 none; scenery 0x8A750 only when +0x1A4 bit 0; placeholder / sound scenery none),
 *   damage info 0x96430 (tag +0x7C) idle: +0xB6 flags & 0x3060 clear, shield +0x8C not > 0 (or flag 4), damage
 *   timers +0xB0 / +0xAC = -1, object functions 0x8B630 (tag +0x108 sources all none), periodic functions
 *   0x8BD50 (tag +0x158 count), color changes 0x8C0F0 (tag +0x24 bit 0 x +0x164), overlay 0x8C570 (tag +0x34 / +0x44),
 *   no lights (flag 0x2000), no counter flag 0x10000, no transition (+0x86), no children / parent (+0xC8 / +0xCC),
 *   and the node matrices exact-skipped (nmx_pre: inputs + outputs unchanged). obi_on 0 off / 1 count / 2 skip / 3 verify (run anyway, object bytes 0..0x1A7 must not change: obi_bad). */
u32 obi_on = 2u, obi_cand, obi_skip, obi_rej[12], obi_ver, obi_bad, obi_bad_off, obi_bad_ty;
static u32 obi_vb[0x1A8 / 4], obi_vn;
static const u32 *obi_vo;   /* obi_rej: why scenery-class objects were not candidates (study) */
#define OBI_REJ(k) do { obi_rej[k]++; return 0; } while (0)
u32 obi_pre(u32 handle)
{
    u32 hdr, ty, f;
    const u8 *o, *t;
    if (!obi_on) return 0;
    o = nmx_obj(handle, &hdr);
    if (!o) return 0;
    ty = o[0x64];
    if (ty != 6u && ty != 10u && ty != 11u) return 0;
    f = *(const u32 *)(o + 4);
    if (f & 0x2000u) OBI_REJ(0);
    if (f & 0x10000u) OBI_REJ(1);
    if (*(const u16 *)(o + 0x86)) OBI_REJ(2);
    if (*(const u32 *)(o + 0xC8) != 0xFFFFFFFFu || *(const u32 *)(o + 0xCC) != 0xFFFFFFFFu) OBI_REJ(3);
    if (ty == 6u && (o[0x1A4] & 1u)) OBI_REJ(4);
    t = (const u8 *)ip_tag(*(const u32 *)o);
    if (!t) OBI_REJ(5);
    if (*(const u32 *)(t + 0x7C) != 0xFFFFFFFFu) {   /* damage info: 0x96430 (shields / damage timers) must be a no-op */
        u32 fl = *(const u16 *)(o + 0xB6), sh = *(const u32 *)(o + 0x8C);   /* shield: x87 'not > 0' incl. NaN */
        if ((fl & 0x3060u) || !(sh == 0u || sh > 0x7F800000u || (fl & 4u))) OBI_REJ(6);
        if (*(const u32 *)(o + 0xB0) != 0xFFFFFFFFu || *(const u32 *)(o + 0xAC) != 0xFFFFFFFFu) OBI_REJ(6);
    }
    if (*(const u32 *)(t + 0x108) | *(const u32 *)(t + 0x10C)) OBI_REJ(7);
    if (*(const int *)(t + 0x158) > 0) OBI_REJ(8);
    if ((t[0x24] & 1u) && *(const int *)(t + 0x164) > 0) OBI_REJ(9);
    if (*(const u32 *)(t + 0x34) != 0xFFFFFFFFu && *(const u32 *)(t + 0x44) != 0xFFFFFFFFu) OBI_REJ(10);
    obi_cand++;
    if (obi_on < 2u) return 0;
    if (!nmx_pre(handle)) OBI_REJ(11);
    if (obi_on == 3u) {                       /* VERIFY: run the update anyway, compare the object before / after */
        u32 n = 0x1A8u / 4u, k;
        obi_vo = (const u32 *)o; obi_vn = n;
        for (k = 0; k < n; k++) obi_vb[k] = obi_vo[k];
        obi_ver++;
        return 2;
    }
    obi_skip++;
    return 1;
}
void obi_post(void)
{
    u32 k;
    for (k = 0; k < obi_vn; k++) if (obi_vb[k] != obi_vo[k]) { obi_bad++; obi_bad_off = k * 4u; obi_bad_ty = ((const u8 *)obi_vo)[0x64]; break; }
    obi_vn = 0;
}
